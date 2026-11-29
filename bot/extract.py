"""Turn a reel (caption + video) into a structured Hebrew recipe with Gemini."""
from __future__ import annotations

import logging
import os
import re
import time

from google import genai
from google.genai import types
from pydantic import BaseModel

from reel import Reel

log = logging.getLogger("recipebot")

# Google retires model names often. Unless GEMINI_MODEL is set, use the newest
# "flash" models this API key can use, so the bot doesn't break when one is retired.
FALLBACK_MODELS = ["gemini-3.8-flash"]
_SKIP = ("preview", "exp", "tts", "image", "live", "audio", "thinking", "embedding", "8b")
_models_cache: list[str] | None = None


class GeminiBusy(Exception):
    """Gemini stayed overloaded (503/429) on every model we tried."""


def _version(name: str) -> tuple:
    m = re.search(r"gemini-(\d+(?:\.\d+)?)", name)
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def pick_models(client: genai.Client) -> list[str]:
    """Models to try, best first: newest plain flash models, then "lite" ones as backup."""
    global _models_cache
    if os.environ.get("GEMINI_MODEL"):
        return [os.environ["GEMINI_MODEL"]]
    if _models_cache:
        return _models_cache
    names: list[str] = []
    try:
        for m in client.models.list():
            name = (m.name or "").removeprefix("models/")
            actions = getattr(m, "supported_actions", None) or []
            if "flash" in name and not any(x in name for x in _SKIP) and (not actions or "generateContent" in actions):
                names.append(name)
    except Exception:
        log.exception("could not list Gemini models")
    names.sort(key=lambda n: ("lite" in n, tuple(-x for x in _version(n)), len(n)))
    _models_cache = names[:4] or FALLBACK_MODELS
    log.info("Gemini models to try: %s", _models_cache)
    return _models_cache


def _status(e: Exception) -> int:
    return getattr(e, "code", None) or getattr(e, "status_code", None) or 0


class Ingredient(BaseModel):
    item: str
    amount: str  # e.g. "2 כוסות", "לפי הטעם"


class Recipe(BaseModel):
    is_recipe: bool  # False when the reel has no recipe in it
    title: str
    description: str
    servings: str
    total_time: str
    ingredients: list[Ingredient]
    steps: list[str]
    tags: list[str]


PROMPT = """אתה עוזר שמחלץ מתכונים מסרטוני אינסטגרם.
קיבלת את הכיתוב של הפוסט ואת הסרטון עצמו (אם יש).
חלץ את המתכון המלא: שם, תיאור קצר, מספר מנות, זמן כולל, רשימת מצרכים עם כמויות, ושלבי הכנה מסודרים.
- כתוב הכל בעברית, גם אם המקור באנגלית או בשפה אחרת.
- השתמש גם במה שנאמר ומוצג בסרטון, לא רק בכיתוב.
- אם פרט לא ידוע, השאר מחרוזת ריקה. אל תמציא כמויות.
- tags: 2-5 תגיות קצרות (למשל: קינוח, טבעוני, ארוחת ערב, אפייה).
- אם אין בסרטון מתכון בכלל, החזר is_recipe=false.

כיתוב הפוסט:
---
{caption}
---
"""


def _client() -> genai.Client:
    return genai.Client(api_key=os.environ["GEMINI_API_KEY"])


def _upload_video(client: genai.Client, path) -> types.File:
    f = client.files.upload(file=str(path))
    while f.state and f.state.name == "PROCESSING":
        time.sleep(2)
        f = client.files.get(name=f.name)
    if f.state and f.state.name == "FAILED":
        raise RuntimeError("Gemini could not process the video")
    return f


def _generate(client: genai.Client, contents: list, config):
    """Try each model a few times; Gemini often answers 503 "high demand" for a short while."""
    last: Exception | None = None
    for model in pick_models(client):
        for attempt, wait in enumerate((0, 4, 12)):
            time.sleep(wait)
            try:
                return client.models.generate_content(model=model, contents=contents, config=config)
            except Exception as e:
                code = _status(e)
                last = e
                if code in (429, 500, 503):
                    log.warning("Gemini %s busy (%s), attempt %d", model, code, attempt + 1)
                    continue
                if code == 404:
                    log.warning("Gemini model %s not available, trying next", model)
                    break
                raise
    if last is not None and _status(last) in (429, 500, 503):
        raise GeminiBusy(str(last)) from last
    raise last or RuntimeError("no Gemini model available")


def extract_recipe(reel: Reel) -> Recipe:
    client = _client()
    contents: list = []
    uploaded = None
    if reel.video_path:
        uploaded = _upload_video(client, reel.video_path)
        contents.append(uploaded)
    contents.append(PROMPT.format(caption=reel.caption or "(אין כיתוב)"))
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=Recipe,
        temperature=0.2,
    )
    try:
        resp = _generate(client, contents, config)
    finally:
        if uploaded:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:
                pass
    return Recipe.model_validate_json(resp.text)
