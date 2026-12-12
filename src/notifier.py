"""微信图文早报推送模块（支持企业微信自定义应用头像/名称、Server酱、PushPlus）。"""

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
    """拼装适合微信阅读的标题与中文图文 Markdown 正文（点击每条直达中文全文页面）。"""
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
        f"🎧 **今日双人播客已就绪**（时长约 {duration_zh}），已同步至 Apple 播客，上车直接听。",
    ]
    if page_url:
        header_lines.append(f"📰 [**点此打开中文图文早报（含配图、完整中文全文与播放器）**]({page_url})")
    if home_url:
        header_lines.append(f"📚 [查看《{podcast_title}》历史归档]({home_url})")
    header_lines.extend(["", "---", "", body_md])

    return {
        "title": f"☀️ {ep_title}",
        "content": "\n".join(header_lines),
        "page_url": page_url or home_url,
        "summary": summary,
        "duration_zh": duration_zh,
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


def send_wecom_app(
    corp_id: str,
    agent_id: str,
    secret: str,
    title: str,
    description: str,
    page_url: str,
    cover_url: str,
    to_user: str = "@all",
    timeout: int = 20,
) -> bool:
    """通过企业微信自建应用推送图文卡片（支持自定义应用名称与头像，并在个人微信置顶）。"""
    import requests  # type: ignore

    token_resp = requests.get(
        "https://qyapi.weixin.qq.com/cgi-bin/gettoken",
        params={"corpid": corp_id, "corpsecret": secret},
        timeout=timeout,
    )
    token_resp.raise_for_status()
    token_data = token_resp.json()
    access_token = token_data.get("access_token")
    if not access_token:
        logger.error("获取企业微信 access_token 失败: %s", token_data)
        return False

    send_url = f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={access_token}"
    payload = {
        "touser": to_user or "@all",
        "msgtype": "news",
        "agentid": int(agent_id),
        "news": {
            "articles": [
                {
                    "title": title,
                    "description": description,
                    "url": page_url,
                    "picurl": cover_url,
                }
            ]
        },
    }
    resp = requests.post(send_url, json=payload, timeout=timeout)
    resp.raise_for_status()
    data = resp.json()
    if data.get("errcode") == 0:
        logger.info("企业微信自建应用推送成功: %s", title)
        return True
    logger.error("企业微信推送返回异常: %s", data)
    return False


def notify_wechat(
    episode_record: Dict[str, object],
    podcast_title: str,
    site_base_url: str,
) -> bool:
    """按环境变量自动启用企业微信自建应用、Server酱或 PushPlus 推送。"""
    wecom_corp_id = os.getenv("WECOM_CORP_ID", "").strip()
    wecom_agent_id = os.getenv("WECOM_AGENT_ID", "").strip()
    wecom_secret = os.getenv("WECOM_SECRET", "").strip()
    wecom_to_user = os.getenv("WECOM_TO_USER", "").strip() or "@all"

    pushplus_token = os.getenv("PUSHPLUS_TOKEN", "").strip()
    serverchan_key = os.getenv("SERVERCHAN_KEY", "").strip()

    has_wecom = bool(wecom_corp_id and wecom_agent_id and wecom_secret)
    if not has_wecom and not pushplus_token and not serverchan_key:
        logger.warning(
            "未配置 WECOM_*、SERVERCHAN_KEY 或 PUSHPLUS_TOKEN，跳过微信推送。"
        )
        return False

    msg = build_wechat_message(episode_record, podcast_title, site_base_url)
    sent_any = False

    if has_wecom:
        base = site_base_url.rstrip("/")
        cover_url = f"{base}/cover.jpg" if base else ""
        card_desc = (
            f"{msg['summary']}\n\n"
            f"🎧 双人播客时长约 {msg['duration_zh']} · 点击查看今日中文图文早报（含配图与详细中文全文）"
        )
        try:
            sent_any = (
                send_wecom_app(
                    corp_id=wecom_corp_id,
                    agent_id=wecom_agent_id,
                    secret=wecom_secret,
                    title=msg["title"],
                    description=card_desc,
                    page_url=msg["page_url"],
                    cover_url=cover_url,
                    to_user=wecom_to_user,
                )
                or sent_any
            )
        except Exception as exc:  # noqa: BLE001
            logger.error("企业微信推送异常: %s", exc)

    if serverchan_key:
        try:
            sent_any = send_serverchan(serverchan_key, msg["title"], msg["content"]) or sent_any
        except Exception as exc:  # noqa: BLE001
            logger.error("Server酱 推送异常: %s", exc)

    if pushplus_token:
        try:
            sent_any = send_pushplus(pushplus_token, msg["title"], msg["content"]) or sent_any
        except Exception as exc:  # noqa: BLE001
            logger.error("PushPlus 推送异常: %s", exc)

    return sent_any
