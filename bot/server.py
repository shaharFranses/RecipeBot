"""WhatsApp / Telegram webhooks: Michal sends a reel link, the bot saves the recipe and replies with it."""
from __future__ import annotations

import logging
import os
from collections import deque

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import PlainTextResponse

import storage
import telegram
import whatsapp
from extract import GeminiBusy, Recipe, extract_recipe
from reel import Reel, ReelError, fetch_reel, find_instagram_url

log = logging.getLogger("recipebot")
logging.basicConfig(level=logging.INFO)

app = FastAPI()

# Only these numbers may use the bot (comma-separated, international format, no +).
ALLOWED = {n.strip().lstrip("+") for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()}
CAPTION_ENOUGH = 250  # characters; a caption this long usually holds the whole recipe
# Telegram users allowed to use the bot (comma-separated numeric user ids).
# An unknown user gets a reply with their id, so it's easy to add them here.
ALLOWED_TELEGRAM = {n.strip() for n in os.environ.get("ALLOWED_TELEGRAM_IDS", "").split(",") if n.strip()}
SITE_URL = os.environ.get("SITE_URL", "").rstrip("/")

# Meta retries webhooks; remember recent message ids so a recipe isn't processed twice.
_seen: deque[str] = deque(maxlen=500)

HELP = (
    "היי! 👩‍🍳 שלחי לי קישור לרילס מאינסטגרם עם מתכון, "
    "ואני אשמור אותו בספר המתכונים."
)


def reply(sender: str, text: str) -> None:
    """Senders are WhatsApp numbers, or "tg:<chat id>" for Telegram."""
    if sender.startswith("tg:"):
        telegram.send_text(sender[3:], text)
    else:
        whatsapp.send_text(sender, text)


def recipe_link(recipe_id: str) -> str:
    return f"{SITE_URL}/#/recipe/{recipe_id}" if SITE_URL else ""


def format_recipe(recipe: Recipe, recipe_id: str) -> str:
    lines = [f"✅ נשמר: *{recipe.title}*"]
    meta = " · ".join(x for x in [recipe.servings and f"{recipe.servings} מנות", recipe.total_time] if x)
    if meta:
        lines.append(meta)
    lines.append("\n*מצרכים:*")
    lines += [f"• {i.amount} {i.item}".replace("•  ", "• ") for i in recipe.ingredients]
    lines.append("\n*אופן ההכנה:*")
    lines += [f"{n}. {s}" for n, s in enumerate(recipe.steps, 1)]
    link = recipe_link(recipe_id)
    if link:
        lines.append(f"\n📖 בספר המתכונים: {link}")
    return "\n".join(lines)


def handle_message(sender: str, text: str) -> None:
    url = find_instagram_url(text)
    if not url:
        if len(text) < 80:
            reply(sender, HELP)
            return
        # A pasted recipe text (e.g. when the reel couldn't be opened).
        reply(sender, "⏳ מסדרת את המתכון...")
        save_and_reply(sender, Reel(url=None, caption=text, author="", thumbnail=None, video_path=None))
        return

    existing = storage.find_by_url(url)
    if existing:
        reply(sender, f"המתכון הזה כבר בספר: *{existing['title']}*\n{recipe_link(existing['id'])}".strip())
        return

    reply(sender, "⏳ קיבלתי! מחלצת את המתכון, זה לוקח בערך דקה...")
    try:
        # Most cooking reels have the full recipe in the caption. Reading just the
        # caption takes seconds; only download the video when the caption is short.
        reel = fetch_reel(url, download_video=False)
        if len(reel.caption) < CAPTION_ENOUGH:
            reel = fetch_reel(url)
    except ReelError as e:
        log.warning("reel fetch failed for %s: %s", url, e)
        reply(
            sender,
            "😕 לא הצלחתי לפתוח את הרילס (אולי החשבון פרטי או שאינסטגרם חסם). "
            "אפשר להעתיק לי את טקסט המתכון ואני אשמור אותו.",
        )
        return

    save_and_reply(sender, reel)


def save_and_reply(sender: str, reel: Reel) -> None:
    recipe = extract_recipe(reel)
    if not recipe.is_recipe or not recipe.ingredients:
        reply(sender, "🤔 לא מצאתי פה מתכון.")
        return

    row = storage.save_recipe(recipe, reel, added_by=sender)
    reply(sender, format_recipe(recipe, row["id"]))


def safe_handle(sender: str, text: str) -> None:
    try:
        handle_message(sender, text)
    except GeminiBusy:
        log.warning("Gemini busy for message from %s", sender)
        try:
            reply(sender, "🤖 שירות ה-AI עמוס כרגע. נסי לשלוח את הקישור שוב בעוד כמה דקות.")
        except Exception:
            log.exception("could not send busy message")
    except Exception:
        log.exception("failed handling message from %s", sender)
        try:
            reply(sender, "❌ משהו השתבש. נסי שוב עוד מעט.")
        except Exception:
            log.exception("could not send error message")


@app.on_event("startup")
def setup_telegram() -> None:
    # Render sets RENDER_EXTERNAL_URL, so the Telegram webhook registers itself on every deploy.
    base = os.environ.get("RENDER_EXTERNAL_URL")
    if telegram.enabled() and base:
        try:
            telegram.register_webhook(base)
            log.info("Telegram webhook registered")
        except Exception:
            log.exception("could not register Telegram webhook")


@app.get("/")
def health() -> dict:
    return {"ok": True}


@app.post("/telegram")
async def telegram_incoming(request: Request, background: BackgroundTasks):
    if not telegram.enabled() or request.headers.get("X-Telegram-Bot-Api-Secret-Token") != telegram.secret():
        raise HTTPException(401)
    msg = (await request.json()).get("message") or {}
    user_id = str((msg.get("from") or {}).get("id", ""))
    chat_id = str((msg.get("chat") or {}).get("id", ""))
    text = msg.get("text") or msg.get("caption") or ""
    key = f"tg:{msg.get('message_id')}:{chat_id}"
    if not chat_id or key in _seen:
        return {"ok": True}
    _seen.append(key)
    if ALLOWED_TELEGRAM and user_id not in ALLOWED_TELEGRAM:
        log.info("ignoring Telegram user %s", user_id)
        background.add_task(telegram.send_text, chat_id, f"הבוט הזה פרטי. מספר המשתמש שלך: {user_id}")
        return {"ok": True}
    if not ALLOWED_TELEGRAM:
        # Not configured yet: tell the person their id so it can be added in Render.
        background.add_task(telegram.send_text, chat_id, f"מספר המשתמש שלך בטלגרם: {user_id}\nצריך להוסיף אותו ל-ALLOWED_TELEGRAM_IDS ב-Render.")
        return {"ok": True}
    if text.startswith("/start"):
        background.add_task(telegram.send_text, chat_id, HELP)
        return {"ok": True}
    background.add_task(safe_handle, f"tg:{chat_id}", text)
    return {"ok": True}


@app.get("/webhook")
def verify(request: Request):
    """Meta calls this once when you register the webhook URL."""
    q = request.query_params
    if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == os.environ.get("WHATSAPP_VERIFY_TOKEN"):
        return PlainTextResponse(q.get("hub.challenge", ""))
    raise HTTPException(403)


@app.post("/webhook")
async def incoming(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not whatsapp.verify_signature(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(401)
    data = await request.json()
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if msg.get("id") in _seen:
                    continue
                _seen.append(msg.get("id"))
                sender = msg.get("from", "")
                if ALLOWED and sender not in ALLOWED:
                    log.info("ignoring message from unknown number %s", sender)
                    continue
                text = (msg.get("text") or {}).get("body", "")
                # Reply right away so Meta doesn't retry; do the slow work in the background.
                background.add_task(safe_handle, sender, text)
    return {"ok": True}
