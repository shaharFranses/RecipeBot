import hashlib, hmac, json, os, sys
os.environ.update(WHATSAPP_APP_SECRET="s3cret", WHATSAPP_VERIFY_TOKEN="vt", ALLOWED_NUMBERS="972500000000", SITE_URL="https://x.github.io/RecipeBot")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "bot"))
from fastapi.testclient import TestClient
import server, storage, whatsapp
from extract import Recipe, Ingredient
from reel import Reel

sent = []
whatsapp.send_text = lambda to, t: sent.append((to, t))
server.whatsapp.send_text = whatsapp.send_text
server.storage.find_by_url = lambda u: None
saved = []
server.storage.save_recipe = lambda r, reel, added_by="": (saved.append((r, reel)) or {"id": "abc"})
fetches = []
def fake_fetch(u, download_video=True):
    fetches.append(download_video)
    return Reel(url=u, caption="cap", author="a", thumbnail=None, video_path=None)
server.fetch_reel = fake_fetch
server.extract_recipe = lambda reel: Recipe(is_recipe=True, title="עוגת שוקולד", description="", servings="8", total_time="45 דקות",
    ingredients=[Ingredient(item="קמח", amount="2 כוסות")], steps=["לערבב", "לאפות"], tags=["קינוח"])

c = TestClient(server.app)
assert c.get("/webhook", params={"hub.mode":"subscribe","hub.verify_token":"vt","hub.challenge":"42"}).text == "42"
assert c.get("/webhook", params={"hub.mode":"subscribe","hub.verify_token":"bad","hub.challenge":"42"}).status_code == 403

def post(sender, text, mid):
    body = json.dumps({"entry":[{"changes":[{"value":{"messages":[{"id":mid,"from":sender,"type":"text","text":{"body":text}}]}}]}]}).encode()
    sig = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    return c.post("/webhook", content=body, headers={"X-Hub-Signature-256": sig, "Content-Type":"application/json"})

assert c.post("/webhook", content=b"{}", headers={"X-Hub-Signature-256":"sha256=00"}).status_code == 401
assert post("972500000000", "תראי https://www.instagram.com/reels/DT0MRTbiHyV/?igsh=x", "m1").status_code == 200
post("972500000000", "dup https://www.instagram.com/reels/DT0MRTbiHyV/", "m1")   # duplicate id ignored
post("111", "https://www.instagram.com/reel/zzz/", "m2")                         # unknown number ignored
post("972500000000", "שלום", "m3")
print("saved url:", saved[0][1].url)
for to, t in sent: print("---", to); print(t)
assert len(saved) == 1 and saved[0][1].url == "https://www.instagram.com/reel/DT0MRTbiHyV"
assert fetches == [False, True], fetches  # short caption -> caption first, then video
print("OK")

# --- Telegram ---
os.environ["TELEGRAM_TOKEN"] = "123:abc"
import telegram
tg_sent = []
telegram.send_text = lambda chat, t: tg_sent.append((chat, t))
server.telegram.send_text = telegram.send_text
hdr = {"X-Telegram-Bot-Api-Secret-Token": telegram.secret()}
def tg(user, text, mid):
    return c.post("/telegram", json={"message": {"message_id": mid, "from": {"id": user}, "chat": {"id": user}, "text": text}}, headers=hdr)

assert c.post("/telegram", json={}, headers={"X-Telegram-Bot-Api-Secret-Token": "nope"}).status_code == 401
server.ALLOWED_TELEGRAM.clear()
tg(555, "hi", 1)
assert "555" in tg_sent[-1][1]                     # not configured: tells the user their id
server.ALLOWED_TELEGRAM.add("555")
tg(777, "https://www.instagram.com/reel/XYZ/", 2)
assert tg_sent[-1][0] == "777" and "777" in tg_sent[-1][1]   # stranger: told it's private
n = len(saved)
tg(555, "https://www.instagram.com/reel/NEWREEL1/", 3)
tg(555, "https://www.instagram.com/reel/NEWREEL1/", 3)     # duplicate update ignored
assert len(saved) == n + 1 and saved[-1][1].url == "https://www.instagram.com/reel/NEWREEL1"
assert tg_sent[-1][0] == "555" and "עוגת שוקולד" in tg_sent[-1][1]
print("TELEGRAM OK")
