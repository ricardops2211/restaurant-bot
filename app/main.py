import os, logging, json, time
from fastapi import FastAPI, Request, Response, HTTPException, Query
from fastapi.responses import PlainTextResponse
from datetime import datetime
from typing import Dict, Tuple, Optional, List
from dateutil import parser as dateparser
import httpx

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("bot")

WHATSAPP_TOKEN = os.environ["WHATSAPP_TOKEN"]
PHONE_NUMBER_ID = os.environ["WHATSAPP_PHONE_NUMBER_ID"]
VERIFY_TOKEN = os.environ.get("VERIFY_TOKEN", "devverify")
GRAPH_VERSION = os.environ.get("META_GRAPH_VERSION", "v19.0")
CACHE_TTL_SECONDS = int(os.environ.get("CACHE_TTL_SECONDS", "120"))
DATA_INDEX_URL = os.environ["DATA_INDEX_URL"]   # https://<user>.github.io/restaurant-updater/index.json
ADMIN_TOKEN = os.environ["ADMIN_TOKEN"]

INDEX_CACHE: Tuple[float, Dict] = (0.0, {})
DATA_CACHE: Dict[str, Tuple[float, Dict]] = {}

app = FastAPI()

def now_utc() -> datetime:
    return datetime.utcnow()

async def http_get_json(url: str) -> dict:
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()

def cache_get_index() -> Optional[Dict]:
    ts, data = INDEX_CACHE
    if time.time() - ts < CACHE_TTL_SECONDS and data:
        return data
    return None

def cache_put_index(data: Dict):
    global INDEX_CACHE
    INDEX_CACHE = (time.time(), data)

def cache_get(key: str) -> Optional[Dict]:
    if key in DATA_CACHE:
        ts, data = DATA_CACHE[key]
        if time.time() - ts < CACHE_TTL_SECONDS:
            return data
    return None

def cache_put(key: str, data: Dict):
    DATA_CACHE[key] = (time.time(), data)

async def load_index() -> Dict:
    cached = cache_get_index()
    if cached:
        return cached
    data = await http_get_json(DATA_INDEX_URL)
    cache_put_index(data)
    return data

async def slug_for_wa(wa_id: str) -> Optional[str]:
    index = await load_index()
    return index.get("routing", {}).get(str(wa_id))

async def load_dataset(slug: str, kind: str) -> Dict:
    index = await load_index()
    meta = index.get("slugs", {}).get(slug, {})
    url = meta.get(f"{kind}_url")
    if not url:
        raise FileNotFoundError(f"no {kind}_url para slug={slug} en index.json")
    if not url.startswith("http"):
        base = DATA_INDEX_URL.rsplit("/",1)[0]
        url = base + "/" + url.lstrip("./")
    key = f"{slug}:{kind}"
    cached = cache_get(key)
    if cached:
        return cached
    data = await http_get_json(url)
    cache_put(key, data)
    return data

def norm(s: str) -> str:
    return (s or "").strip().lower()

def match_faq(faqs: List[Dict], message: str) -> Optional[str]:
    msg = norm(message)
    best = None
    for row in faqs:
        kws = [norm(x) for x in str(row.get("keywords","")).split(",") if x]
        if any(k in msg for k in kws):
            score = max((len(k) for k in kws if k in msg), default=0)
            if not best or score > best[0]:
                best = (score, str(row.get("answer","")))
    return best[1] if best else None

def active_promos(promos: List[Dict], dt: datetime) -> List[Dict]:
    out = []
    for row in promos:
        try:
            sd = row.get("start_date"); ed = row.get("end_date")
            start_dt = dateparser.parse(str(sd)) if sd else None
            end_dt = dateparser.parse(str(ed)) if ed else None
        except Exception:
            start_dt = end_dt = None
        ok = True
        if start_dt and dt < start_dt: ok = False
        if end_dt and dt > end_dt: ok = False
        if ok:
            out.append(row)
    return out

async def send_text(to_wa: str, text: str):
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {WHATSAPP_TOKEN}"}
    payload = {"messaging_product":"whatsapp","to":to_wa,"type":"text","text":{"body":text}}
    async with httpx.AsyncClient(timeout=20) as client:
        rr = await client.post(url, headers=headers, json=payload)
        if rr.status_code >= 300:
            log.error("WA send error %s: %s", rr.status_code, rr.text)

@app.get("/healthz", response_class=PlainTextResponse)
async def healthz():
    return "ok"

@app.get("/webhook")
async def verify(mode: str = None, token: str = None, challenge: str = None,
                 hub_mode: str = None, hub_verify_token: str = None, hub_challenge: str = None):
    vmode = hub_mode or mode
    vtoken = hub_verify_token or token
    vchallenge = hub_challenge or challenge
    if vmode == "subscribe" and vtoken == VERIFY_TOKEN:
        return PlainTextResponse(vchallenge or "")
    raise HTTPException(status_code=403, detail="verify_failed")

@app.post("/webhook")
async def webhook(request: Request):
    data = await request.json()
    try:
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                messages = value.get("messages", [])
                for msg in messages:
                    wa_id = msg.get("from")
                    text = msg.get("text", {}).get("body", "")
                    if not wa_id or not text:
                        continue
                    slug = await slug_for_wa(wa_id)
                    if not slug:
                        await send_text(wa_id, "Aún no tengo mapeado tu número a un restaurante. 📁")
                        continue
                    faqs = (await load_dataset(slug, "faqs")).get("rows", [])
                    promos = (await load_dataset(slug, "promos")).get("rows", [])

                    msg_norm = norm(text)
                    actives = active_promos(promos, now_utc())

                    # 1) promos por keywords
                    answered = False
                    for p in actives:
                        kws = [norm(x) for x in p.get("trigger_keywords","").split(",") if x]
                        if any(k in msg_norm for k in kws):
                            await send_text(wa_id, f"🎉 *{p.get('name','')}*\n{p.get('message','')}")
                            answered = True
                            break
                    if answered:
                        continue

                    # 2) faqs
                    ans = match_faq(faqs, text)
                    if ans:
                        await send_text(wa_id, ans)
                    else:
                        promo_lines = [f"• {p.get('name','')}" for p in actives[:4]]
                        promo_text = "\n".join(promo_lines) if promo_lines else "Sin promos activas por ahora."
                        await send_text(wa_id,
                            "¡Hola! Soy tu asistente del restaurante 🍽️\n\n"
                            "Puedo ayudarte con:\n"
                            "• Carta / precios\n"
                            "• Horarios / reservas\n"
                            "• Delivery / ubicación\n\n"
                            f"Promos activas:\n{promo_text}\n\n"
                            "Escríbeme: *carta*, *horario*, *reserva*, *delivery*, *promoción*, etc."
                        )
    except Exception as e:
        log.error("Webhook error: %s | %s", e, json.dumps(data)[:800])
    return Response(status_code=200)

@app.post("/admin/refresh-all")
async def refresh_all(admin_token: str = Query(...)):
    if admin_token != ADMIN_TOKEN:
        raise HTTPException(401, "bad token")
    global INDEX_CACHE
    INDEX_CACHE = (0.0, {})
    DATA_CACHE.clear()
    return {"ok": True, "message": "Cache cleared"}
