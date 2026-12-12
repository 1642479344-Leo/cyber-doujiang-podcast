"""AI 深度撰稿引擎：两阶段生成图文早报 Markdown 与 15-20 分钟双人对话播客逐字稿。"""

from __future__ import annotations

import datetime
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src.fetcher import NewsItem

logger = logging.getLogger(__name__)

WEEKDAY_ZH = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]


@dataclass
class DialogueLine:
    speaker: str  # "host_a" or "host_b"
    section: str
    text: str


@dataclass
class EpisodeScript:
    date_str: str
    episode_title: str
    summary_one_liner: str
    wechat_markdown: str
    deep_dive_topics: List[str]
    dialogue: List[DialogueLine]

    @property
    def total_chars(self) -> int:
        return sum(len(line.text) for line in self.dialogue)


def build_opening_greeting(target_date: datetime.date, template: str) -> str:
    """按定制模板生成当日固定开场白。"""
    return template.format(
        month=target_date.month,
        day=target_date.day,
        weekday=WEEKDAY_ZH[target_date.weekday()],
    )


def sanitize_for_tts(text: str) -> str:
    """清洗不适合语音朗读的 Markdown 符号、URL 与多余标点。"""
    cleaned = text or ""
    # 移除 markdown 链接 [文本](url) -> 文本
    cleaned = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", cleaned)
    # 移除裸 URL
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    # 移除 markdown 粗体/斜体/代码/标题符号
    cleaned = re.sub(r"[`*_#>~]", "", cleaned)
    # 合并多余空白
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def extract_json_payload(raw_text: str) -> Any:
    """从 LLM 输出中稳健提取 JSON 对象或数组（兼容 markdown 代码块包裹）。"""
    text = (raw_text or "").strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if fenced:
        text = fenced.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 尝试定位最外层 {} 或 []
    obj_start = text.find("{")
    arr_start = text.find("[")
    candidates = [idx for idx in (obj_start, arr_start) if idx != -1]
    if not candidates:
        raise ValueError("LLM 输出中未找到合法 JSON 结构")

    start = min(candidates)
    end_char = "}" if text[start] == "{" else "]"
    end = text.rfind(end_char)
    if end == -1 or end <= start:
        raise ValueError("LLM 输出 JSON 截断或不完整")

    snippet = text[start : end + 1]
    # 清理常见的尾随逗号
    snippet = re.sub(r",\s*([}\]])", r"\1", snippet)
    return json.loads(snippet)


class LLMClient:
    """统一封装 Gemini 与 DeepSeek / OpenAI-compatible 大模型调用。"""

    def __init__(self) -> None:
        forced_provider = os.getenv("LLM_PROVIDER", "").strip().lower()
        deepseek_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        openai_key = os.getenv("OPENAI_API_KEY", "").strip()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()

        if forced_provider == "deepseek" or (not forced_provider and deepseek_key):
            self.provider = "openai_compatible"
            self.api_key = deepseek_key or openai_key
            self.base_url = (
                os.getenv("OPENAI_BASE_URL", "").strip() or "https://api.deepseek.com"
            )
            self.model = os.getenv("LLM_MODEL", "").strip() or "deepseek-chat"
        elif forced_provider == "openai" or (not forced_provider and openai_key):
            self.provider = "openai_compatible"
            self.api_key = openai_key
            self.base_url = (
                os.getenv("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1"
            )
            self.model = os.getenv("LLM_MODEL", "").strip() or "gpt-4o-mini"
        elif forced_provider == "gemini" or gemini_key:
            self.provider = "gemini"
            self.api_key = gemini_key
            self.base_url = ""
            self.model = os.getenv("LLM_MODEL", "").strip() or "gemini-3.5-flash-lite"
        else:
            raise RuntimeError(
                "未检测到可用 LLM API Key，请配置 GEMINI_API_KEY、DEEPSEEK_API_KEY 或 OPENAI_API_KEY。"
            )

        logger.info("已初始化 LLM 客户端: provider=%s, model=%s", self.provider, self.model)

    def complete(self, system_prompt: str, user_prompt: str, max_tokens: int = 8192) -> str:
        if self.provider == "gemini":
            from google import genai  # type: ignore
            from google.genai import types  # type: ignore

            client = genai.Client(api_key=self.api_key)
            response = client.models.generate_content(
                model=self.model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=0.6,
                    max_output_tokens=max_tokens,
                ),
            )
            return response.text or ""

        from openai import OpenAI  # type: ignore

        client = OpenAI(api_key=self.api_key, base_url=self.base_url)
        response = client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.6,
            max_tokens=max_tokens,
        )
        return response.choices[0].message.content or ""


def _format_news_context(news_by_category: Dict[str, List[NewsItem]]) -> str:
    """将抓取的原始新闻整理为结构化提示词素材。"""
    blocks: List[str] = []
    for cat_id, items in news_by_category.items():
        if not items:
            continue
        cat_name = items[0].category_name
        lines = [f"### 板块：{cat_name} ({cat_id})"]
        for idx, item in enumerate(items, start=1):
            lines.append(
                f"{idx}. [{item.source}] {item.title}\n"
                f"   摘要: {item.summary or '无'}\n"
                f"   链接: {item.url}"
            )
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def enforce_opening_greeting(
    dialogue: List[DialogueLine], opening_greeting: str
) -> List[DialogueLine]:
    """确保播客第一句严格使用定制的固定开场问候，不重复也不被模型篡改。"""
    cleaned_greeting = sanitize_for_tts(opening_greeting)
    result: List[DialogueLine] = [
        DialogueLine(speaker="host_a", section="开场问候", text=cleaned_greeting)
    ]
    for idx, line in enumerate(dialogue):
        if idx == 0 and ("早安，阿乐" in line.text or "赛博豆浆" in line.text):
            continue
        if line.text:
            result.append(line)
    return result


def generate_episode_script(
    target_date: datetime.date,
    news_by_category: Dict[str, List[NewsItem]],
    podcast_cfg: Dict[str, Any],
    llm_client: Optional[LLMClient] = None,
) -> EpisodeScript:
    """两阶段生成当日完整图文早报与 15-20 分钟双人播客逐字稿。"""
    client = llm_client or LLMClient()
    date_str = target_date.strftime("%Y-%m-%d")
    date_zh = f"{target_date.month}月{target_date.day}日"

    script_cfg = podcast_cfg.get("script", {})
    opening_template = script_cfg.get(
        "opening_greeting_template",
        "早安，阿乐，今天是{month}月{day}号{weekday}，接下来为你播报今天的赛博豆浆新闻。",
    )
    opening_greeting = build_opening_greeting(target_date, opening_template)
    target_min = int(script_cfg.get("target_chars_min", 3800))
    target_max = int(script_cfg.get("target_chars_max", 4500))
    deep_dive_count = int(script_cfg.get("deep_dive_count", 3))

    hosts_cfg = podcast_cfg.get("hosts", {})
    host_a = hosts_cfg.get("host_a", {"name": "豆浆", "role": "主理人"})
    host_b = hosts_cfg.get("host_b", {"name": "油条", "role": "深度评论搭档"})

    news_context = _format_news_context(news_by_category)
    if not news_context.strip():
        raise RuntimeError("今日未抓取到任何有效新闻，中止生成。")

    # ---------- 阶段一：选题策划与图文早报生成 ----------
    stage1_system = (
        "你是播客《赛博豆浆油条》的首席晨间新闻主编。你擅长从全球中英文资讯中提炼高价值信息，"
        "用中文撰写逻辑清晰、信息密度高、适合手机快速阅读的图文早报，并挑出最值得深度拆解的重磅热点。"
        "你必须严格输出合法 JSON，不要输出任何额外解释。"
    )
    stage1_user = f"""今天是 {date_str}（{date_zh}）。以下是过去 24–30 小时抓取的五大板块原始新闻素材：

{news_context}

请你完成以下任务，并以严格 JSON 格式返回：
1. `episode_title`：本期播客标题，格式为 `赛博豆浆油条 | {date_zh}：<20字以内今日核心看点>`。
2. `summary_one_liner`：一句 50 字以内的核心导语，用于微信推送卡片和播客列表预览。
3. `deep_dive_topics`：从素材中挑选最值得深度拆解的 {deep_dive_count} 个重点话题（数组，每项包含 `title`、`background`、`analysis_angles` 三个字段）。
4. `wechat_markdown`：完整的中文图文早报 Markdown，结构清晰，适合在微信和 Apple 播客简介中阅读：
   - 开头用简短的「今日三大核心看点」项目符号列表；
   - 按五大板块分组（🤖 科技与 AI、💼 财经与商业、🌍 国际时政、🇨🇳 国内热点、💡 行业深度与洞察），每板块精选 3–5 条高价值新闻，每条给出 1–2 句精炼中文解读，并在末尾附上 `[原文](URL)`；
   - 最后附「🔍 今日深度拆解预告」，简要列出上述 {deep_dive_count} 个深度话题的思考方向。

请严格返回如下 JSON 结构：
{{
  "episode_title": "...",
  "summary_one_liner": "...",
  "deep_dive_topics": [
    {{"title": "...", "background": "...", "analysis_angles": "..."}}
  ],
  "wechat_markdown": "..."
}}
"""
    logger.info("阶段一：正在调用 LLM 生成选题策划与图文早报...")
    stage1_raw = client.complete(stage1_system, stage1_user, max_tokens=6000)
    stage1_data = extract_json_payload(stage1_raw)

    episode_title = str(
        stage1_data.get("episode_title") or f"赛博豆浆油条 | {date_zh} 晨间早报"
    ).strip()
    summary_one_liner = str(
        stage1_data.get("summary_one_liner") or "今日五大板块要闻与深度话题拆解。"
    ).strip()
    wechat_markdown = str(stage1_data.get("wechat_markdown") or "").strip()
    deep_dive_raw = stage1_data.get("deep_dive_topics") or []
    deep_dive_titles = [
        item.get("title", str(item)) if isinstance(item, dict) else str(item)
        for item in deep_dive_raw
    ]

    # ---------- 阶段二：15–20 分钟双人对话播客逐字稿 ----------
    stage2_system = (
        f"你是播客《赛博豆浆油条》的金牌双人播客编剧。两位固定主播分别是：\n"
        f"- host_a（{host_a['name']}）：{host_a['role']}\n"
        f"- host_b（{host_b['name']}）：{host_b['role']}\n"
        "你要为听众「阿乐」在早高峰开车通勤的 15–20 分钟，创作一篇自然、生动、信息密度扎实、"
        "听起来像两位专业老友聊天的双人播客口语逐字稿。\n"
        "硬性要求：\n"
        "1. 全篇总字数必须在 3800 至 4500 个汉字之间（确保语速播放达到 15–20 分钟）。\n"
        "2. 严格口语化，禁止出现任何 Markdown 符号（如 **、#、-）、禁止出现网址链接或括号里的英文注释，英文专有名词可自然融入中文句子。\n"
        "3. 不要写舞台指示词（例如「（笑）」「[音乐渐入]」），所有文字都会直接送入语音合成朗读。\n"
        "4. 你必须严格返回 JSON 数组，不要输出任何额外解释。"
    )
    stage2_user = f"""今天是 {date_str}（{date_zh}）。

【固定第一句开场白（必须原封不动由 host_a 说出）】
{opening_greeting}

【今日图文早报内容】
{wechat_markdown}

【今日 {deep_dive_count} 个深度拆解话题】
{json.dumps(deep_dive_raw, ensure_ascii=False, indent=2)}

请据此编写完整的双人播客逐字稿，严格按照以下节奏推进（目标总字数 {target_min}–{target_max} 字）：
1. **开场问候**（约 150 字）：host_a 说完固定开场白后，host_b 轻松打招呼并快速抛出今天最值得听的 2–3 个悬念看点。
2. **科技与 AI 动态**（约 650 字）：两人交替播报并点评今天最重要的科技与 AI 进展。
3. **财经与商业**（约 550 字）：梳理宏观、股市与公司财报/战略动态，用通俗视角讲清商业逻辑。
4. **国际与国内要闻**（约 600 字）：高效覆盖国际时政与国内民生热点，客观中立、交代背景。
5. **深度热点拆解**（约 1700–2100 字，核心重头戏）：对上述 {deep_dive_count} 个重点话题逐一展开深入讨论——从事件脉络、背后各方利益与行业趋势，聊到对普通人或职场/投资的启发，两人有来有回、层层追问。
6. **晨间收尾**（约 150 字）：总结今天最值得记住的一句话，祝阿乐开车注意安全、工作顺利，自然结束节目。

请严格返回 JSON 数组，每个元素格式如下：
[
  {{"speaker": "host_a", "section": "开场问候", "text": "{opening_greeting}"}},
  {{"speaker": "host_b", "section": "开场问候", "text": "..."}}
]
"""
    logger.info("阶段二：正在调用 LLM 生成 15–20 分钟双人对话播客逐字稿...")
    stage2_raw = client.complete(stage2_system, stage2_user, max_tokens=8192)
    stage2_data = extract_json_payload(stage2_raw)
    if isinstance(stage2_data, dict):
        stage2_data = stage2_data.get("dialogue") or stage2_data.get("script") or []
    if not isinstance(stage2_data, list) or not stage2_data:
        raise ValueError("阶段二未返回有效的双人对话数组")

    parsed_lines: List[DialogueLine] = []
    for entry in stage2_data:
        if not isinstance(entry, dict):
            continue
        speaker_raw = str(entry.get("speaker", "host_a")).strip().lower()
        speaker = "host_b" if speaker_raw in ("host_b", "b", "油条") else "host_a"
        section = str(entry.get("section", "正片")).strip() or "正片"
        text = sanitize_for_tts(str(entry.get("text", "")))
        if text:
            parsed_lines.append(DialogueLine(speaker=speaker, section=section, text=text))

    final_dialogue = enforce_opening_greeting(parsed_lines, opening_greeting)
    episode = EpisodeScript(
        date_str=date_str,
        episode_title=episode_title,
        summary_one_liner=summary_one_liner,
        wechat_markdown=wechat_markdown,
        deep_dive_topics=deep_dive_titles,
        dialogue=final_dialogue,
    )
    logger.info(
        "播客逐字稿生成完成：共 %d 轮对话，总计 %d 字",
        len(episode.dialogue),
        episode.total_chars,
    )
    return episode
