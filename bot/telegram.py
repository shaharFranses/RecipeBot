"""Send Telegram messages and register the Telegram webhook (Bot API)."""
from __future__ import annotations

import hashlib
import os

import httpx


def _api(method: str) -> str:
    return f"https://api.telegram.org/bot{os.environ['TELEGRAM_TOKEN']}/{method}"


def enabled() -> bool:
    return bool(os.environ.get("TELEGRAM_TOKEN"))


def secret() -> str:
    """Telegram sends this back in a header on every webhook call, so we know it's really Telegram."""
    return hashlib.sha256(("recipebot:" + os.environ["TELEGRAM_TOKEN"]).encode()).hexdigest()[:48]


def send_text(chat_id: str, text: str) -> None:
    r = httpx.post(
        _api("sendMessage"),
        # WhatsApp uses *bold*; in plain Telegram text the stars would just show, so drop them.
        json={"chat_id": chat_id, "text": text.replace("*", "")[:4096]},
        timeout=20,
    )
    r.raise_for_status()


def register_webhook(base_url: str) -> None:
    r = httpx.post(
        _api("setWebhook"),
        json={"url": base_url.rstrip("/") + "/telegram", "secret_token": secret(), "allowed_updates": ["message"]},
        timeout=20,
    )
    r.raise_for_status()
