"""RSS 新闻抓取、时间窗过滤、文本清洗与跨源去重模块。"""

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

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (compatible; CyberDoujiangPodcastBot/1.0; "
    "+https://github.com/daily-news-podcast)"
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
        if not raw_summary and entry.get("content"):
            raw_summary = entry["content"][0].get("value", "")
        summary = clean_html(raw_summary, max_len=320)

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
                ),
            )
        )

    logger.info("RSS [%s] 获取 %d 条近期新闻", feed_name, len(results))
    return results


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

    # 全局去重池，避免跨板块重复报道同一条大新闻
    seen_global: List[NewsItem] = []
    final_by_category: Dict[str, List[NewsItem]] = {}

    for cat in categories:
        cat_id = cat["id"]
        dated_items = bucket[cat_id]
        dated_items.sort(key=lambda pair: pair[0], reverse=True)
        ordered_items = [pair[1] for pair in dated_items]
        deduped = deduplicate_items(ordered_items, threshold=dedup_threshold)

        # 均衡每个信息源的占比（每源单板块最多取 4 条，防止单一刷屏源占满）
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
