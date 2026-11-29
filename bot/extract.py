"""Turn a reel (caption + video) into a structured Hebrew recipe with Gemini."""
from __future__ import annotations

import logging
import os
import time

from google import genai
from google.genai import types
from pydantic import BaseModel

from reel import Reel

log = logging.getLogger("recipebot")

# The Gemini model to use. When Google retires it, set GEMINI_MODEL in Render
# (no code change needed) or update this line.
MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")


class GeminiBusy(Exception):
    """Gemini stayed overloaded (503/429) after a few tries."""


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
    """Gemini often answers 503 "high demand" for a short while, so try a few times."""
    for wait in (0, 4, 12):
        time.sleep(wait)
        try:
            return client.models.generate_content(model=MODEL, contents=contents, config=config)
        except Exception as e:
            if _status(e) not in (429, 500, 503):
                raise
            log.warning("Gemini busy (%s), retrying", _status(e))
    raise GeminiBusy("Gemini stayed busy")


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
