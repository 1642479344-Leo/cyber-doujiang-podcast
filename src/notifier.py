"""微信图文早报推送模块（主通道 PushPlus，备选通道 Server酱）。"""

from __future__ import annotations

import logging
import os
from typing import Dict

from src.publisher import format_duration_zh

logger = logging.getLogger(__name__)


def build_wechat_message(
    episode_record: Dict[str, object],
    podcast_title: str,
    site_base_url: str,
) -> Dict[str, str]:
    """拼装适合微信 PushPlus / Server酱 阅读的标题与 Markdown 正文。"""
    date_str = str(episode_record.get("date_str", ""))
    ep_title = str(episode_record.get("title", f"{podcast_title} | {date_str}"))
    summary = str(episode_record.get("summary_one_liner", ""))
    body_md = str(episode_record.get("wechat_markdown", ""))
    html_rel = str(episode_record.get("html_rel_path", ""))
    duration_sec = int(episode_record.get("duration_seconds", 0))
    duration_zh = format_duration_zh(duration_sec)

    base = site_base_url.rstrip("/")
    page_url = f"{base}/{html_rel}" if (base and html_rel) else ""
    home_url = f"{base}/" if base else ""

    header_lines = [
        f"> **{summary}**",
        "",
        f"🎧 **今日播客已就绪**（时长约 {duration_zh}），已自动同步至 Apple 播客，上车即可收听。",
    ]
    if page_url:
        header_lines.append(f"🔗 [点击在线收听 & 网页版完整早报]({page_url})")
    if home_url:
        header_lines.append(f"📚 [查看《{podcast_title}》历史归档]({home_url})")
    header_lines.extend(["", "---", "", body_md])

    return {
        "title": f"☀️ {ep_title}",
        "content": "\n".join(header_lines),
    }


def send_pushplus(token: str, title: str, content: str, timeout: int = 20) -> bool:
    """通过 PushPlus 向微信推送 Markdown 图文早报。"""
    import requests  # type: ignore

    url = "https://www.pushplus.plus/send"
    payload = {
        "token": token,
        "title": title,
        "content": content,
        "template": "markdown",
    }
    resp = requests.post(url, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") == 200:
        logger.info("PushPlus 微信推送成功: %s", title)
        return True
    logger.error("PushPlus 推送返回异常: %s", data)
    return False


def send_serverchan(sendkey: str, title: str, content: str, timeout: int = 20) -> bool:
    """通过 Server酱 (SCT) 向微信推送 Markdown 图文早报。"""
    import requests  # type: ignore

    url = f"https://sctapi.ftqq.com/{sendkey}.send"
    payload = {
        "title": title,
        "desp": content,
    }
    resp = requests.post(url, data=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("code") == 0:
        logger.info("Server酱 微信推送成功: %s", title)
        return True
    logger.error("Server酱 推送返回异常: %s", data)
    return False


def notify_wechat(
    episode_record: Dict[str, object],
    podcast_title: str,
    site_base_url: str,
) -> bool:
    """按环境变量自动选择 PushPlus 或 Server酱 推送微信早报。"""
    pushplus_token = os.getenv("PUSHPLUS_TOKEN", "").strip()
    serverchan_key = os.getenv("SERVERCHAN_KEY", "").strip()

    if not pushplus_token and not serverchan_key:
        logger.warning(
            "未配置 PUSHPLUS_TOKEN 或 SERVERCHAN_KEY，跳过微信推送。"
        )
        return False

    msg = build_wechat_message(episode_record, podcast_title, site_base_url)
    sent_any = False

    if pushplus_token:
        try:
            sent_any = send_pushplus(pushplus_token, msg["title"], msg["content"]) or sent_any
        except Exception as exc:  # noqa: BLE001
            logger.error("PushPlus 推送异常: %s", exc)

    if serverchan_key:
        try:
            sent_any = send_serverchan(serverchan_key, msg["title"], msg["content"]) or sent_any
        except Exception as exc:  # noqa: BLE001
            logger.error("Server酱 推送异常: %s", exc)

    return sent_any
