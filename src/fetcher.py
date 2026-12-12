"""RSS 新闻抓取、配图提取、正文补抓、时间窗过滤与跨源去重模块。"""

from __future__ import annotations

import calendar
import concurrent.futures
import datetime
import difflib
import html
import logging
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


@dataclass
class NewsItem:
    category_id: str
    category_name: str
    source: str
    title: str
    summary: str
    url: str
    published_iso: str
    image_url: str = ""
    article_text: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def clean_html(raw_text: str, max_len: int = 360) -> str:
    """去除 HTML 标签、实体与多余空白，返回干净的摘要文本。"""
    if not raw_text:
        return ""
    text = raw_text
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(separator=" ")
    except ImportError:
        text = re.sub(
            r"<(script|style|noscript)[^>]*>.*?</\1>",
            " ",
            text,
            flags=re.IGNORECASE | re.DOTALL,
        )
        text = re.sub(r"<[^>]+>", " ", text)

    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rstrip() + "…"
    return text


def extract_image_from_html(raw_html: str, base_url: str = "") -> str:
    """从 RSS 摘要或 HTML 片段中提取第一张有效新闻配图 URL。"""
    if not raw_html:
        return ""
    candidates = re.findall(
        r'<img[^>]+(?:src|data-src)=["\']([^"\']+)["\']',
        raw_html,
        flags=re.IGNORECASE,
    )
    for src in candidates:
        url = html.unescape(src).strip()
        if not url or url.startswith("data:"):
            continue
        lower = url.lower()
        # 过滤掉 1x1 追踪像素、小图标和广告统计图
        if any(
            skip in lower
            for skip in ("pixel", "tracker", "beacon", "doubleclick", "favicon", "emoji", "avatar")
        ):
            continue
        if base_url and not url.startswith(("http://", "https://")):
            url = urljoin(base_url, url)
        if url.startswith(("http://", "https://")):
            return url
    return ""


def _extract_image_from_entry(entry: Any, raw_html: str, link: str) -> str:
    """按优先级从 feedparser 条目中提取配图 URL。"""
    for field in ("media_content", "media_thumbnail"):
        media_list = entry.get(field) or []
        for media in media_list:
            if isinstance(media, dict):
                url = str(media.get("url") or "").strip()
                if url.startswith(("http://", "https://")):
                    return url

    for enc in entry.get("enclosures") or []:
        if isinstance(enc, dict):
            mime = str(enc.get("type") or "").lower()
            href = str(enc.get("href") or enc.get("url") or "").strip()
            if href.startswith(("http://", "https://")) and (
                mime.startswith("image/")
                or href.lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
            ):
                return href

    return extract_image_from_html(raw_html, base_url=link)


def normalize_title(title: str) -> str:
    """标准化标题以便跨源去重比较。"""
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", "", title.lower())
    return cleaned


def is_similar_title(title_a: str, title_b: str, threshold: float = 0.65) -> bool:
    """判断两条新闻标题是否高度相似（用于跨源去重）。"""
    norm_a = normalize_title(title_a)
    norm_b = normalize_title(title_b)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    if len(norm_a) >= 8 and len(norm_b) >= 8 and (norm_a in norm_b or norm_b in norm_a):
        return True
    ratio = difflib.SequenceMatcher(None, norm_a, norm_b).ratio()
    return ratio >= threshold


def deduplicate_items(
    items: List[NewsItem], threshold: float = 0.65
) -> List[NewsItem]:
    """按发布时间保序去重，移除标题高度重复的新闻条目。"""
    unique: List[NewsItem] = []
    for item in items:
        if any(is_similar_title(item.title, kept.title, threshold) for kept in unique):
            continue
        unique.append(item)
    return unique


def _parse_entry_time(entry: Any) -> Optional[datetime.datetime]:
    """解析 feedparser 条目时间为 UTC aware datetime。"""
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        struct_time = entry.get(attr)
        if struct_time:
            try:
                ts = calendar.timegm(struct_time)
                return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    return None


def _fetch_single_feed(
    category_id: str,
    category_name: str,
    feed_cfg: Dict[str, Any],
    cutoff_utc: datetime.datetime,
    timeout_seconds: int,
) -> List[Tuple[datetime.datetime, NewsItem]]:
    """抓取单个 RSS 源并返回时间窗内的条目。"""
    import feedparser  # type: ignore
    import requests  # type: ignore

    feed_name = feed_cfg["name"]
    feed_url = feed_cfg["url"]
    results: List[Tuple[datetime.datetime, NewsItem]] = []

    try:
        resp = requests.get(
            feed_url,
            headers={"User-Agent": USER_AGENT},
            timeout=timeout_seconds,
        )
        resp.raise_for_status()
        parsed = feedparser.parse(resp.content)
    except Exception as exc:  # noqa: BLE001
        logger.warning("抓取 RSS 失败 [%s](%s): %s", feed_name, feed_url, exc)
        return results

    now_utc = datetime.datetime.now(datetime.timezone.utc)
    for entry in parsed.entries[:25]:
        title = clean_html(entry.get("title", ""), max_len=160)
        link = (entry.get("link") or "").strip()
        if not title or not link:
            continue

        pub_dt = _parse_entry_time(entry)
        if pub_dt is not None and pub_dt < cutoff_utc:
            continue
        effective_dt = pub_dt or now_utc

        raw_summary = entry.get("summary") or entry.get("description") or ""
        raw_content = ""
        if entry.get("content"):
            raw_content = entry["content"][0].get("value", "")
        combined_raw = raw_content or raw_summary
        summary = clean_html(raw_summary or raw_content, max_len=360)
        image_url = _extract_image_from_entry(entry, combined_raw, link)
        # 如果 RSS 自带全文 content，直接先保留一份
        initial_article = clean_html(raw_content, max_len=2400) if len(raw_content) > 400 else ""

        results.append(
            (
                effective_dt,
                NewsItem(
                    category_id=category_id,
                    category_name=category_name,
                    source=feed_name,
                    title=title,
                    summary=summary,
                    url=link,
                    published_iso=effective_dt.isoformat(),
                    image_url=image_url,
                    article_text=initial_article,
                ),
            )
        )

    logger.info("RSS [%s] 获取 %d 条近期新闻", feed_name, len(results))
    return results


def _enrich_single_article(item: NewsItem, timeout_seconds: int = 10) -> None:
    """抓取原网页，补全 og:image 配图与干净正文文本（用于 AI 生成详细中文全文）。"""
    import requests  # type: ignore
    from bs4 import BeautifulSoup  # type: ignore

    if not item.url or not item.url.startswith(("http://", "https://")):
        return

    try:
        resp = requests.get(
            item.url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"},
            timeout=timeout_seconds,
            allow_redirects=True,
        )
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "").lower()
        if "html" not in content_type and "xml" not in content_type:
            return
        resp.encoding = resp.apparent_encoding or resp.encoding
        soup = BeautifulSoup(resp.text, "html.parser")
    except Exception as exc:  # noqa: BLE001
        logger.debug("补抓原文失败 [%s]: %s", item.title[:24], exc)
        return

    # 1. 补全 og:image / twitter:image 配图
    if not item.image_url:
        for meta_prop in (
            ("property", "og:image"),
            ("name", "twitter:image"),
            ("property", "og:image:url"),
        ):
            tag = soup.find("meta", attrs={meta_prop[0]: meta_prop[1]})
            if tag and tag.get("content"):
                candidate = urljoin(item.url, str(tag["content"]).strip())
                if candidate.startswith(("http://", "https://")):
                    item.image_url = candidate
                    break

    # 2. 提取正文段落
    if len(item.article_text) < 350:
        for bad in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form"]):
            bad.decompose()
        container = soup.find("article") or soup.find("main") or soup.body
        if container:
            paragraphs = []
            for p in container.find_all("p"):
                txt = re.sub(r"\s+", " ", p.get_text(" ", strip=True)).strip()
                if len(txt) >= 25:
                    paragraphs.append(txt)
            joined = "\n".join(paragraphs)
            if len(joined) > len(item.article_text):
                item.article_text = joined[:2600]


def enrich_selected_articles(
    items: List[NewsItem], timeout_seconds: int = 10, max_workers: int = 8
) -> None:
    """并发为入选的新闻补抓配图和原文正文。"""
    if not items:
        return
    logger.info("正在为 %d 条精选新闻补抓原文正文与配图...", len(items))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = [
            executor.submit(_enrich_single_article, item, timeout_seconds)
            for item in items
        ]
        for fut in futures:
            try:
                fut.result()
            except Exception:  # noqa: BLE001
                continue
    with_img = sum(1 for it in items if it.image_url)
    with_body = sum(1 for it in items if len(it.article_text) >= 200)
    logger.info("补抓完成：%d/%d 条含配图，%d/%d 条含详细正文", with_img, len(items), with_body, len(items))


def fetch_all_news(sources_config: Dict[str, Any]) -> Dict[str, List[NewsItem]]:
    """并发抓取全部板块的 RSS 新闻，完成时间过滤、排序、去重与配额截断。"""
    fetch_cfg = sources_config.get("fetch", {})
    lookback_hours = int(fetch_cfg.get("lookback_hours", 30))
    timeout_seconds = int(fetch_cfg.get("timeout_seconds", 15))
    max_workers = int(fetch_cfg.get("max_workers", 8))
    dedup_threshold = float(fetch_cfg.get("dedup_similarity_threshold", 0.65))

    cutoff_utc = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(
        hours=lookback_hours
    )

    categories = sources_config.get("categories", [])
    bucket: Dict[str, List[Tuple[datetime.datetime, NewsItem]]] = {
        cat["id"]: [] for cat in categories
    }
    max_items_map: Dict[str, int] = {
        cat["id"]: int(cat.get("max_items", 8)) for cat in categories
    }

    tasks = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        for cat in categories:
            for feed_cfg in cat.get("feeds", []):
                future = executor.submit(
                    _fetch_single_feed,
                    cat["id"],
                    cat["name"],
                    feed_cfg,
                    cutoff_utc,
                    timeout_seconds,
                )
                tasks.append((cat["id"], future))

        for cat_id, future in tasks:
            try:
                bucket[cat_id].extend(future.result())
            except Exception as exc:  # noqa: BLE001
                logger.warning("板块 %s 抓取异常: %s", cat_id, exc)

    seen_global: List[NewsItem] = []
    final_by_category: Dict[str, List[NewsItem]] = {}

    for cat in categories:
        cat_id = cat["id"]
        dated_items = bucket[cat_id]
        dated_items.sort(key=lambda pair: pair[0], reverse=True)
        ordered_items = [pair[1] for pair in dated_items]
        deduped = deduplicate_items(ordered_items, threshold=dedup_threshold)

        source_counts: Dict[str, int] = {}
        selected: List[NewsItem] = []
        limit = max_items_map[cat_id]
        for item in deduped:
            if any(
                is_similar_title(item.title, g.title, dedup_threshold)
                for g in seen_global
            ):
                continue
            if source_counts.get(item.source, 0) >= 4:
                continue
            selected.append(item)
            seen_global.append(item)
            source_counts[item.source] = source_counts.get(item.source, 0) + 1
            if len(selected) >= limit:
                break

        final_by_category[cat_id] = selected
        logger.info("板块 [%s] 精选 %d 条新闻", cat["name"], len(selected))

    return final_by_category
