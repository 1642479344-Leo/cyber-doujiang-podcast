"""Apple 播客 RSS (feed.xml)、移动端网页归档与 30 天滚动清理模块。"""

from __future__ import annotations

import datetime
import email.utils
import html
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)


def format_duration_hms(total_seconds: int) -> str:
    """将秒数格式化为 Apple 播客标准的 HH:MM:SS 字符串。"""
    secs = max(int(total_seconds), 0)
    hours, rem = divmod(secs, 3600)
    minutes, seconds = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def format_duration_zh(total_seconds: int) -> str:
    secs = max(int(total_seconds), 0)
    minutes, seconds = divmod(secs, 60)
    return f"{minutes} 分 {seconds:02d} 秒"


def markdown_to_html(md_text: str) -> str:
    """将早报 Markdown 转为简洁安全的 HTML（优先用 markdown 库，无库时优雅降级）。"""
    if not md_text:
        return ""
    try:
        import markdown as md_lib  # type: ignore

        return md_lib.markdown(
            md_text,
            extensions=["extra", "nl2br", "sane_lists"],
        )
    except ImportError:
        pass

    # 纯 Python 轻量降级渲染，确保本地无第三方依赖时单测也可运行
    lines = md_text.splitlines()
    out: List[str] = []
    in_list = False
    for raw in lines:
        line = raw.strip()
        if not line:
            if in_list:
                out.append("</ul>")
                in_list = False
            continue
        escaped = html.escape(line)
        escaped = re.sub(
            r"\[([^\]]+)\]\((https?://[^)]+)\)",
            r'<a href="\2" target="_blank" rel="noopener">\1</a>',
            escaped,
        )
        escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
        if escaped.startswith("### "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h3>{escaped[4:]}</h3>")
        elif escaped.startswith("## "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h2>{escaped[3:]}</h2>")
        elif escaped.startswith("# "):
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<h1>{escaped[2:]}</h1>")
        elif escaped.startswith("- ") or escaped.startswith("* "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{escaped[2:]}</li>")
        else:
            if in_list:
                out.append("</ul>")
                in_list = False
            out.append(f"<p>{escaped}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _xml_escape(text: str) -> str:
    return html.escape(text or "", quote=True)


def _cdata(content: str) -> str:
    safe = (content or "").replace("]]>", "]]]]><![CDATA[>")
    return f"<![CDATA[{safe}]]>"


def load_manifest(docs_dir: Path) -> List[Dict[str, Any]]:
    manifest_path = docs_dir / "episodes.json"
    if not manifest_path.exists():
        return []
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取 episodes.json 失败，将重新初始化: %s", exc)
        return []


def save_manifest(docs_dir: Path, episodes: List[Dict[str, Any]]) -> None:
    manifest_path = docs_dir / "episodes.json"
    manifest_path.write_text(
        json.dumps(episodes, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def prune_old_episodes(
    docs_dir: Path,
    episodes: List[Dict[str, Any]],
    retention_days: int = 30,
    reference_date: datetime.date | None = None,
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """清理超过 retention_days 天的旧单集记录及对应 MP3/HTML 文件。"""
    today = reference_date or datetime.date.today()
    cutoff = today - datetime.timedelta(days=retention_days)
    kept: List[Dict[str, Any]] = []
    removed_dates: List[str] = []

    for ep in episodes:
        date_str = str(ep.get("date_str", ""))
        try:
            ep_date = datetime.date.fromisoformat(date_str)
        except ValueError:
            kept.append(ep)
            continue

        if ep_date < cutoff:
            removed_dates.append(date_str)
            for rel_key in ("audio_rel_path", "html_rel_path"):
                rel = ep.get(rel_key)
                if rel:
                    target = docs_dir / rel
                    if target.exists():
                        try:
                            target.unlink()
                            logger.info("已清理过期文件: %s", target.name)
                        except OSError as exc:
                            logger.warning("删除过期文件失败 %s: %s", target, exc)
        else:
            kept.append(ep)

    kept.sort(key=lambda item: item.get("date_str", ""), reverse=True)
    return kept, removed_dates


def build_rss_xml(
    episodes: List[Dict[str, Any]],
    podcast_cfg: Dict[str, Any],
    site_base_url: str,
) -> str:
    """生成严格符合 Apple Podcasts RSS 2.0 + iTunes 规范的 feed.xml。"""
    meta = podcast_cfg.get("podcast", {})
    base = site_base_url.rstrip("/")
    title = meta.get("title", "赛博豆浆油条")
    subtitle = meta.get("subtitle", "每日晨间深度新闻播客")
    description = meta.get("description", subtitle)
    author = meta.get("author", "阿乐 & AI 晨间编辑部")
    email_addr = meta.get("email", "podcast@example.com")
    language = meta.get("language", "zh-cn")
    category = meta.get("category", "News")
    subcategory = meta.get("subcategory", "Daily News")
    explicit = "true" if meta.get("explicit", False) else "false"
    cover_filename = meta.get("cover_filename", "cover.jpg")

    feed_url = f"{base}/feed.xml" if base else "feed.xml"
    cover_url = f"{base}/{cover_filename}" if base else cover_filename
    site_link = f"{base}/" if base else "./"
    now_rfc2822 = email.utils.format_datetime(
        datetime.datetime.now(datetime.timezone.utc)
    )

    items_xml: List[str] = []
    for ep in episodes:
        ep_title = ep.get("title", "")
        ep_summary = ep.get("summary_one_liner", "")
        ep_md = ep.get("wechat_markdown", "")
        ep_html = markdown_to_html(ep_md)
        audio_rel = ep.get("audio_rel_path", "")
        html_rel = ep.get("html_rel_path", "")
        audio_url = f"{base}/{audio_rel}" if base else audio_rel
        ep_page_url = f"{base}/{html_rel}" if base else html_rel
        file_size = int(ep.get("file_size_bytes", 0))
        duration_hms = format_duration_hms(int(ep.get("duration_seconds", 0)))
        pub_rfc2822 = ep.get("pub_date_rfc2822") or now_rfc2822
        guid = f"cyber-doujiang-{ep.get('date_str', '')}"

        items_xml.append(
            f"""    <item>
      <title>{_xml_escape(ep_title)}</title>
      <link>{_xml_escape(ep_page_url)}</link>
      <guid isPermaLink="false">{_xml_escape(guid)}</guid>
      <pubDate>{_xml_escape(pub_rfc2822)}</pubDate>
      <description>{_cdata(ep_summary)}</description>
      <itunes:summary>{_xml_escape(ep_summary)}</itunes:summary>
      <content:encoded>{_cdata(ep_html)}</content:encoded>
      <enclosure url="{_xml_escape(audio_url)}" length="{file_size}" type="audio/mpeg" />
      <itunes:duration>{duration_hms}</itunes:duration>
      <itunes:explicit>{explicit}</itunes:explicit>
      <itunes:episodeType>full</itunes:episodeType>
      <itunes:image href="{_xml_escape(cover_url)}" />
    </item>"""
        )

    subcat_xml = (
        f'\n      <itunes:category text="{_xml_escape(subcategory)}" />'
        if subcategory
        else ""
    )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"
     xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"
     xmlns:content="http://purl.org/rss/1.0/modules/content/"
     xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{_xml_escape(title)}</title>
    <link>{_xml_escape(site_link)}</link>
    <atom:link href="{_xml_escape(feed_url)}" rel="self" type="application/rss+xml" />
    <language>{_xml_escape(language)}</language>
    <description>{_cdata(description)}</description>
    <lastBuildDate>{_xml_escape(now_rfc2822)}</lastBuildDate>
    <itunes:subtitle>{_xml_escape(subtitle)}</itunes:subtitle>
    <itunes:author>{_xml_escape(author)}</itunes:author>
    <itunes:summary>{_xml_escape(description)}</itunes:summary>
    <itunes:type>episodic</itunes:type>
    <itunes:explicit>{explicit}</itunes:explicit>
    <itunes:owner>
      <itunes:name>{_xml_escape(author)}</itunes:name>
      <itunes:email>{_xml_escape(email_addr)}</itunes:email>
    </itunes:owner>
    <itunes:image href="{_xml_escape(cover_url)}" />
    <image>
      <url>{_xml_escape(cover_url)}</url>
      <title>{_xml_escape(title)}</title>
      <link>{_xml_escape(site_link)}</link>
    </image>
    <itunes:category text="{_xml_escape(category)}">{subcat_xml}
    </itunes:category>
{chr(10).join(items_xml)}
  </channel>
</rss>
"""


_COMMON_CSS = """
:root {
  --bg: #0f1117;
  --card: #171a24;
  --text: #eceff4;
  --muted: #9aa4b2;
  --accent: #f59e0b;
  --border: #262b3a;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Helvetica Neue", sans-serif;
  background: var(--bg);
  color: var(--text);
  line-height: 1.7;
}
.container { max-width: 760px; margin: 0 auto; padding: 24px 16px 64px; }
a { color: #fbbf24; text-decoration: none; }
a:hover { text-decoration: underline; }
.header {
  display: flex; gap: 18px; align-items: center;
  background: var(--card); border: 1px solid var(--border);
  border-radius: 16px; padding: 18px; margin-bottom: 24px;
}
.cover { width: 96px; height: 96px; border-radius: 14px; object-fit: cover; flex-shrink: 0; }
.title { margin: 0 0 6px; font-size: 1.45rem; }
.subtitle { margin: 0 0 10px; color: var(--muted); font-size: 0.92rem; }
.rss-bar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.btn {
  display: inline-block; background: var(--accent); color: #111827;
  font-weight: 600; font-size: 0.85rem; padding: 6px 12px; border-radius: 8px;
  border: none; cursor: pointer;
}
.card {
  background: var(--card); border: 1px solid var(--border);
  border-radius: 14px; padding: 18px; margin-bottom: 16px;
}
.meta { color: var(--muted); font-size: 0.85rem; margin-bottom: 8px; }
audio { width: 100%; margin: 10px 0 4px; }
.article h1, .article h2, .article h3 { color: #fde68a; margin-top: 1.4em; }
.article ul { padding-left: 20px; }
.article li { margin-bottom: 8px; }
.back-link { display: inline-block; margin-bottom: 16px; font-size: 0.9rem; }
@media (max-width: 520px) {
  .header { flex-direction: column; align-items: flex-start; }
  .cover { width: 84px; height: 84px; }
}
"""


def _render_episode_html(ep: Dict[str, Any], podcast_cfg: Dict[str, Any]) -> str:
    meta = podcast_cfg.get("podcast", {})
    podcast_title = meta.get("title", "赛博豆浆油条")
    ep_title = ep.get("title", "")
    date_str = ep.get("date_str", "")
    duration_zh = format_duration_zh(int(ep.get("duration_seconds", 0)))
    audio_file = Path(ep.get("audio_rel_path", "")).name
    body_html = markdown_to_html(ep.get("wechat_markdown", ""))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(ep_title)} - {html.escape(podcast_title)}</title>
  <style>{_COMMON_CSS}</style>
</head>
<body>
  <div class="container">
    <a class="back-link" href="../index.html">← 返回《{html.escape(podcast_title)}》全部早报</a>
    <div class="card">
      <div class="meta">{html.escape(date_str)} · 时长 {html.escape(duration_zh)}</div>
      <h1 style="margin: 0 0 10px; font-size: 1.35rem;">{html.escape(ep_title)}</h1>
      <audio controls preload="metadata" src="{html.escape(audio_file)}"></audio>
    </div>
    <article class="card article">
      {body_html}
    </article>
  </div>
</body>
</html>
"""


def _render_index_html(
    episodes: List[Dict[str, Any]],
    podcast_cfg: Dict[str, Any],
    site_base_url: str,
) -> str:
    meta = podcast_cfg.get("podcast", {})
    title = meta.get("title", "赛博豆浆油条")
    description = meta.get("description", "")
    cover_filename = meta.get("cover_filename", "cover.jpg")
    base = site_base_url.rstrip("/")
    rss_url = f"{base}/feed.xml" if base else "feed.xml"

    cards: List[str] = []
    for idx, ep in enumerate(episodes):
        ep_title = ep.get("title", "")
        date_str = ep.get("date_str", "")
        summary = ep.get("summary_one_liner", "")
        duration_zh = format_duration_zh(int(ep.get("duration_seconds", 0)))
        audio_rel = ep.get("audio_rel_path", "")
        html_rel = ep.get("html_rel_path", "")
        badge = "🔥 最新一期 · " if idx == 0 else ""

        cards.append(
            f"""    <div class="card">
      <div class="meta">{badge}{html.escape(date_str)} · 时长 {html.escape(duration_zh)}</div>
      <h2 style="margin: 0 0 6px; font-size: 1.15rem;">
        <a href="{html.escape(html_rel)}">{html.escape(ep_title)}</a>
      </h2>
      <p style="margin: 0 0 10px; color: var(--muted); font-size: 0.92rem;">{html.escape(summary)}</p>
      <audio controls preload="none" src="{html.escape(audio_rel)}"></audio>
      <div style="margin-top: 8px; font-size: 0.88rem;">
        <a href="{html.escape(html_rel)}">阅读完整图文早报 →</a>
      </div>
    </div>"""
        )

    cards_html = "\n".join(cards) if cards else '<div class="card">暂无已发布单集，等待首次运行生成。</div>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)}</title>
  <link rel="alternate" type="application/rss+xml" title="{html.escape(title)}" href="feed.xml" />
  <style>{_COMMON_CSS}</style>
</head>
<body>
  <div class="container">
    <header class="header">
      <img class="cover" src="{html.escape(cover_filename)}" alt="{html.escape(title)}" />
      <div>
        <h1 class="title">{html.escape(title)}</h1>
        <p class="subtitle">{html.escape(description)}</p>
        <div class="rss-bar">
          <a class="btn" href="feed.xml">📡 查看 RSS 订阅源</a>
          <button class="btn" style="background:#262b3a;color:#eceff4;" onclick="copyRss()">📋 复制 Apple 播客链接</button>
        </div>
      </div>
    </header>
{cards_html}
  </div>
  <script>
    function copyRss() {{
      const url = "{html.escape(rss_url)}".startsWith("http")
        ? "{html.escape(rss_url)}"
        : new URL("feed.xml", window.location.href).href;
      navigator.clipboard.writeText(url).then(() => alert("已复制 RSS 链接，打开 iPhone 播客 App → 资料库 → 通过 URL 关注节目 即可订阅！"));
    }}
  </script>
</body>
</html>
"""


def publish_episode(
    docs_dir: Path,
    date_str: str,
    episode_title: str,
    summary_one_liner: str,
    wechat_markdown: str,
    audio_rel_path: str,
    duration_seconds: int,
    file_size_bytes: int,
    podcast_cfg: Dict[str, Any],
    site_base_url: str,
) -> Dict[str, Any]:
    """更新单集清单、清理过期音频，并生成单期 HTML、首页 HTML 与 Apple 播客 feed.xml。"""
    docs_dir.mkdir(parents=True, exist_ok=True)
    (docs_dir / "episodes").mkdir(parents=True, exist_ok=True)
    (docs_dir / ".nojekyll").write_text("", encoding="utf-8")

    html_rel_path = f"episodes/{date_str}.html"
    pub_dt = datetime.datetime.now(datetime.timezone.utc)
    new_record: Dict[str, Any] = {
        "date_str": date_str,
        "title": episode_title,
        "summary_one_liner": summary_one_liner,
        "wechat_markdown": wechat_markdown,
        "audio_rel_path": audio_rel_path,
        "html_rel_path": html_rel_path,
        "duration_seconds": int(duration_seconds),
        "file_size_bytes": int(file_size_bytes),
        "pub_date_rfc2822": email.utils.format_datetime(pub_dt),
    }

    episodes = load_manifest(docs_dir)
    # 同一天重复运行时覆盖更新当日记录
    episodes = [ep for ep in episodes if ep.get("date_str") != date_str]
    episodes.insert(0, new_record)

    retention_days = int(podcast_cfg.get("schedule", {}).get("retention_days", 30))
    ref_date = datetime.date.fromisoformat(date_str)
    episodes, removed_dates = prune_old_episodes(
        docs_dir=docs_dir,
        episodes=episodes,
        retention_days=retention_days,
        reference_date=ref_date,
    )
    if removed_dates:
        logger.info("已滚动清理 %d 期过期早报: %s", len(removed_dates), removed_dates)

    # 写出单期图文页
    ep_html_path = docs_dir / html_rel_path
    ep_html_path.write_text(
        _render_episode_html(new_record, podcast_cfg),
        encoding="utf-8",
    )

    # 写出首页、RSS 与清单
    (docs_dir / "index.html").write_text(
        _render_index_html(episodes, podcast_cfg, site_base_url),
        encoding="utf-8",
    )
    (docs_dir / "feed.xml").write_text(
        build_rss_xml(episodes, podcast_cfg, site_base_url),
        encoding="utf-8",
    )
    save_manifest(docs_dir, episodes)

    logger.info("发布完成：feed.xml、index.html 与 %s 已更新（当前共 %d 期）", html_rel_path, len(episodes))
    return new_record
