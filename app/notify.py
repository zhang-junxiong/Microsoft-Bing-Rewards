from __future__ import annotations

import requests

from .logger import Logger


def send_webhook(logger: Logger, url: str, title: str, message: str) -> bool:
    """Send a generic JSON payload; works with Discord/Slack-style webhooks."""
    if not url:
        return False
    payload = {
        "content": f"**{title}**\n{message}",
        "text": f"{title}\n{message}",
    }
    try:
        response = requests.post(url, json=payload, timeout=15)
        response.raise_for_status()
        logger.info("Webhook 通知已发送")
        return True
    except Exception as exc:
        logger.warn(f"Webhook 通知失败：{exc}")
        return False
