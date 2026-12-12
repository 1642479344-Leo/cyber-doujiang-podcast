"""《赛博豆浆油条》每日晨间深度新闻播客主控流水线。"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
from pathlib import Path
from typing import Any, Dict

from src.fetcher import fetch_all_news
from src.notifier import notify_wechat
from src.publisher import load_manifest, publish_episode
from src.tts_engine import synthesize_podcast_audio
from src.writer import generate_episode_script

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SHANGHAI_TZ = datetime.timezone(datetime.timedelta(hours=8))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("cyber-doujiang")


def load_yaml(path: Path) -> Dict[str, Any]:
    import yaml  # type: ignore

    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def resolve_site_base_url(cli_override: str, podcast_cfg: Dict[str, Any]) -> str:
    """按优先级确定 GitHub Pages 根地址：CLI > 环境变量 > 配置文件 > GitHub 仓库自动推断。"""
    if cli_override:
        return cli_override.rstrip("/")
    env_url = os.getenv("SITE_BASE_URL", "").strip()
    if env_url:
        return env_url.rstrip("/")
    cfg_url = str(podcast_cfg.get("podcast", {}).get("site_base_url", "")).strip()
    if cfg_url:
        return cfg_url.rstrip("/")
    gh_repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if gh_repo and "/" in gh_repo:
        owner, repo = gh_repo.split("/", 1)
        return f"https://{owner}.github.io/{repo}"
    return ""


def get_target_date(date_arg: str) -> datetime.date:
    if date_arg:
        return datetime.date.fromisoformat(date_arg)
    return datetime.datetime.now(SHANGHAI_TZ).date()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="《赛博豆浆油条》每日晨间深度新闻播客生成与推送工具"
    )
    parser.add_argument(
        "--date",
        default="",
        help="指定生成日期 (YYYY-MM-DD)，默认取北京时间当天",
    )
    parser.add_argument(
        "--site-base-url",
        default="",
        help="覆盖 GitHub Pages 根地址，例如 https://<user>.github.io/<repo>",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅抓取 RSS 并打印统计，不调用 LLM、不合成音频、不推送微信",
    )
    parser.add_argument(
        "--skip-push",
        action="store_true",
        help="完成音频生成与 RSS/网页发布，但跳过微信推送",
    )
    parser.add_argument(
        "--push-only",
        action="store_true",
        help="仅读取 docs/episodes.json 中当日已生成的早报并执行微信推送（适合 GitHub Pages 发布后延迟推送）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    target_date = get_target_date(args.date)
    date_str = target_date.strftime("%Y-%m-%d")

    podcast_cfg = load_yaml(PROJECT_ROOT / "config" / "podcast.yaml")
    sources_cfg = load_yaml(PROJECT_ROOT / "config" / "sources.yaml")
    site_base_url = resolve_site_base_url(args.site_base_url, podcast_cfg)
    docs_dir = PROJECT_ROOT / "docs"
    podcast_title = str(podcast_cfg.get("podcast", {}).get("title", "赛博豆浆油条"))

    logger.info("=== 启动《%s》流水线 | 日期: %s ===", podcast_title, date_str)
    if site_base_url:
        logger.info("站点根地址: %s", site_base_url)

    if args.push_only:
        episodes = load_manifest(docs_dir)
        matched = next((ep for ep in episodes if ep.get("date_str") == date_str), None)
        if not matched:
            logger.error("未在 episodes.json 中找到 %s 的已发布记录，无法推送。", date_str)
            return 1
        notify_wechat(matched, podcast_title, site_base_url)
        return 0

    # 1. 抓取五大板块新闻
    news_by_category = fetch_all_news(sources_cfg)
    total_news = sum(len(items) for items in news_by_category.values())
    logger.info("共抓取去重后有效新闻 %d 条", total_news)
    if total_news == 0:
        logger.error("所有 RSS 源均未返回有效新闻，终止本次运行。")
        return 1

    if args.dry_run:
        for cat_id, items in news_by_category.items():
            print(f"\n[{cat_id}] ({len(items)} 条)")
            for item in items[:5]:
                print(f"  - [{item.source}] {item.title}")
        logger.info("--dry-run 模式完成，已跳过撰稿、TTS 与推送。")
        return 0

    # 2. AI 两阶段撰稿（中文图文卡片+全文 + 15-20 分钟双人逐字稿）
    episode_script = generate_episode_script(
        target_date=target_date,
        news_by_category=news_by_category,
        podcast_cfg=podcast_cfg,
        site_base_url=site_base_url,
    )

    # 3. Edge-TTS 双人语音合成 + FFmpeg 拼接归一化
    audio_rel_path = f"episodes/{date_str}.mp3"
    audio_abs_path = docs_dir / audio_rel_path
    duration_seconds, file_size_bytes = synthesize_podcast_audio(
        dialogue=episode_script.dialogue,
        output_mp3_path=audio_abs_path,
        podcast_cfg=podcast_cfg,
        episode_title=episode_script.episode_title,
    )

    # 4. 更新 Apple 播客 feed.xml、移动端中文图文卡片页与 30 天滚动清理
    record = publish_episode(
        docs_dir=docs_dir,
        date_str=date_str,
        episode_title=episode_script.episode_title,
        summary_one_liner=episode_script.summary_one_liner,
        wechat_markdown=episode_script.wechat_markdown,
        audio_rel_path=audio_rel_path,
        duration_seconds=duration_seconds,
        file_size_bytes=file_size_bytes,
        podcast_cfg=podcast_cfg,
        site_base_url=site_base_url,
        highlights=episode_script.highlights,
        articles=[art.to_dict() for art in episode_script.articles],
    )

    # 5. 微信推送
    if not args.skip_push:
        notify_wechat(record, podcast_title, site_base_url)
    else:
        logger.info("已按 --skip-push 参数跳过微信推送。")

    logger.info("=== 《%s》%s 运行完毕 ===", podcast_title, date_str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
