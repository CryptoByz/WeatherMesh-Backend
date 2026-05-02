from fastapi import FastAPI
from fastapi.responses import HTMLResponse
import pathlib
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
import sqlite3, os, httpx, asyncio
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from scoring import calculate_confidence
from arc_payment import send_usdc_reward, get_treasury_balance

DB_PATH = "observations.db"
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
HERMES_WEBHOOK_URL = os.getenv("HERMES_WEBHOOK_URL", "http://localhost:8644/webhooks/weathermesh")
HERMES_WEBHOOK_SECRET = os.getenv("HERMES_WEBHOOK_SECRET", "aw1FQjqvNd64kFEtY3muwCYcMPa9M6BL-LIRmS_mkOI")

# ── DB Setup ────────────────────────────────────────────────
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS observations (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            lat             REAL,
            lon             REAL,
            user_cond       TEXT,
            pressure        REAL,
            owm_pressure    REAL,
            owm_cond        TEXT,
            owm_temp        REAL,
            user_temp       REAL,
            sensor_avail    INTEGER,
            tier            INTEGER DEFAULT 3,
            tier_reason     TEXT,
            confidence      REAL DEFAULT 0.0,
            verdict         TEXT DEFAULT 'pending',
            anomaly         INTEGER DEFAULT 0,
            breakdown       TEXT,
            wallet_address  TEXT,
            tx_hash         TEXT,
            timestamp       INTEGER,
            created_at      TEXT
        )
    """)
    conn.commit()
    conn.close()

# ── Telegram ────────────────────────────────────────────────
async def send_telegram(msg: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    async with httpx.AsyncClient() as client:
        try:
            await client.post(url, json={
                "chat_id": TG_CHAT_ID,
                "text": msg,
                "parse_mode": "HTML"
            })
        except Exception as e:
            print(f"Telegram error: {e}")

async def notify_hermes(payload: dict, result: dict):
    """Hermes webhook'a gözlem gönder — analiz ve haber taraması için."""
    if not HERMES_WEBHOOK_URL:
        return
    import hmac, hashlib, json
    body = json.dumps({
        "lat": payload.get("lat"),
        "lon": payload.get("lon"),
        "userCondition": payload.get("userCondition"),
        "owmCondition": payload.get("owmCondition"),
        "owmTemp": payload.get("owmTemp"),
        "confidence": result.get("score"),
        "tier": result.get("tier"),
        "verdict": result.get("verdict"),
    })
    sig = hmac.new(
        HERMES_WEBHOOK_SECRET.encode(),
        body.encode(),
        hashlib.sha256
    ).hexdigest()
    async with httpx.AsyncClient() as client:
        try:
            await client.post(
                HERMES_WEBHOOK_URL,
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Hub-Signature-256": f"sha256={sig}",
                },
                timeout=10,
            )
        except Exception as e:
            print(f"Hermes webhook error: {e}")

async def send_daily_report():
    await asyncio.sleep(86400)
    while True:
        conn = sqlite3.connect(DB_PATH)
        since = int((datetime.now().timestamp() - 86400) * 1000)

        total    = conn.execute("SELECT COUNT(*) FROM observations WHERE timestamp > ?", (since,)).fetchone()[0]
        verified = conn.execute("SELECT COUNT(*) FROM observations WHERE verdict='verified' AND timestamp > ?", (since,)).fetchone()[0]
        pending  = conn.execute("SELECT COUNT(*) FROM observations WHERE verdict='pending' AND timestamp > ?", (since,)).fetchone()[0]
        flagged  = conn.execute("SELECT COUNT(*) FROM observations WHERE anomaly=1 AND timestamp > ?", (since,)).fetchone()[0]

        tier_counts = conn.execute("""
            SELECT tier, COUNT(*) FROM observations
            WHERE timestamp > ? GROUP BY tier ORDER BY tier
        """, (since,)).fetchall()

        avg_conf = conn.execute(
            "SELECT AVG(confidence) FROM observations WHERE timestamp > ?", (since,)
        ).fetchone()[0] or 0

        top_cond = conn.execute("""
            SELECT user_cond, COUNT(*) as c FROM observations
            WHERE timestamp > ? GROUP BY user_cond ORDER BY c DESC LIMIT 3
        """, (since,)).fetchall()
        conn.close()

        tier_text = "\n".join([f"  Tier {r[0]}: {r[1]} gözlem" for r in tier_counts]) or "  Veri yok"
        cond_text = "\n".join([f"  {r[0]}: {r[1]}" for r in top_cond]) or "  Veri yok"

        msg = (
            f"🌤 <b>WeatherMesh Günlük Rapor</b>\n"
            f"📅 {datetime.now().strftime('%d.%m.%Y')}\n\n"
            f"📊 Toplam: <b>{total}</b> | ✅ Verified: <b>{verified}</b>\n"
            f"⏳ Pending: <b>{pending}</b> | ⚑ Flagged: <b>{flagged}</b>\n"
            f"🎯 Ort. Güven Skoru: <b>{avg_conf:.2f}</b>\n\n"
            f"📈 Tier Dağılımı:\n{tier_text}\n\n"
            f"🏆 En çok bildirilen:\n{cond_text}"
        )
        await send_telegram(msg)
        await asyncio.sleep(86400)

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    asyncio.create_task(send_daily_report())
    yield

# ── App ─────────────────────────────────────────────────────
app = FastAPI(title="WeatherMesh API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

class ObservationIn(BaseModel):
    lat: float
    lon: float
    userCondition: str
    pressure: Optional[float] = None
    owmPressure: Optional[float] = None
    owmCondition: Optional[str] = None
    owmTemp: Optional[float] = None
    userTemp: Optional[float] = None
    sensorAvailable: Optional[bool] = None
    walletAddress: Optional[str] = None
    timestamp: int

# ── Endpoints ────────────────────────────────────────────────
@app.get("/dashboard", response_class=HTMLResponse)
def dashboard():
    html_path = pathlib.Path(__file__).parent / "dashboard.html"
    return html_path.read_text(encoding="utf-8")

@app.get("/health")
def health():
    conn = sqlite3.connect(DB_PATH)
    total    = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    verified = conn.execute("SELECT COUNT(*) FROM observations WHERE verdict='verified'").fetchone()[0]
    flagged  = conn.execute("SELECT COUNT(*) FROM observations WHERE anomaly=1").fetchone()[0]
    conn.close()
    return {
        "status": "ok",
        "total_observations": total,
        "verified": verified,
        "flagged": flagged,
        "version": "2.0.0"
    }

@app.post("/observation")
async def post_observation(obs: ObservationIn):
    import json
    payload = obs.model_dump()

    # Confidence scoring
    result = calculate_confidence(payload)

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.execute("""
        INSERT INTO observations
        (lat, lon, user_cond, pressure, owm_pressure, owm_cond, owm_temp, user_temp,
         sensor_avail, tier, tier_reason, confidence, verdict, anomaly, breakdown,
         wallet_address, timestamp, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        obs.lat, obs.lon, obs.userCondition,
        obs.pressure, obs.owmPressure, obs.owmCondition, obs.owmTemp, obs.userTemp,
        1 if obs.sensorAvailable else 0,
        result["tier"], result["tier_reason"],
        result["score"], result["verdict"],
        1 if result["anomaly"] else 0,
        json.dumps(result["breakdown"]),
        obs.walletAddress,
        obs.timestamp, datetime.now(timezone.utc).isoformat()
    ))
    obs_id = cursor.lastrowid
    conn.commit()
    conn.close()

    # Arc USDC ödeme — sadece verified ve wallet adresi varsa
    payment_result = None
    if result["verdict"] == "verified" and obs.walletAddress:
        payment_result = await send_usdc_reward(obs.walletAddress, obs_id)
        if payment_result["success"]:
            conn2 = sqlite3.connect(DB_PATH)
            conn2.execute("UPDATE observations SET tx_hash=? WHERE id=?",
                         (payment_result["tx_hash"], obs_id))
            conn2.commit()
            conn2.close()

    # Hermes webhook — her gözlem için analiz
    asyncio.create_task(notify_hermes(payload, result))

    # Telegram: sadece flagged olunca anlık bildir
    if result["anomaly"]:
        msg = (
            f"⚑ <b>Anomali Tespit</b> — Confidence: <b>{result['score']}</b>\n"
            f"📍 {obs.lat:.4f}°N {obs.lon:.4f}°E\n"
            f"🌡 {obs.userCondition} | OWM: {obs.owmCondition}\n"
            f"📊 Tier: {result['tier']} ({result['tier_reason']})\n"
            f"🔍 Geo: {result['breakdown'].get('geographic', {}).get('reason', '-')}\n"
            f"⏱ Zaman: {result['breakdown'].get('timeseries', {}).get('reason', '-')}"
        )
        asyncio.create_task(send_telegram(msg))

    verdict_messages = {
        "verified": "Gözlem doğrulandı ✓",
        "pending":  "Gözlem alındı, daha fazla veri bekleniyor ⏳",
        "flagged":  "Gözlem incelemeye alındı ⚑",
    }

    response = {
        "id": obs_id,
        "status": result["verdict"],
        "anomaly": result["anomaly"],
        "confidence": result["score"],
        "tier": result["tier"],
        "message": verdict_messages.get(result["verdict"], "Gözlem kaydedildi"),
        "payment": None,
    }

    if payment_result and payment_result.get("success"):
        response["payment"] = {
            "amount": payment_result["amount"],
            "tx_hash": payment_result["tx_hash"],
            "explorer_url": payment_result["explorer_url"],
        }

    return response

@app.get("/observations")
def get_observations(lat: float, lon: float, radius: float = 10):
    deg = radius / 111.0
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT id, lat, lon, user_cond, pressure, timestamp, verdict, confidence, tier
        FROM observations
        WHERE ABS(lat - ?) < ? AND ABS(lon - ?) < ?
        ORDER BY timestamp DESC
        LIMIT 50
    """, (lat, deg, lon, deg)).fetchall()
    conn.close()

    observations = [{
        "id": str(r[0]),
        "lat": r[1], "lon": r[2],
        "userCondition": r[3],
        "pressure": r[4],
        "timestamp": r[5],
        "verified": r[6] == "verified",
        "confidence": r[7],
        "tier": r[8],
    } for r in rows]

    return {"count": len(observations), "observations": observations}

@app.get("/stats")
def get_stats():
    """Demo için istatistik endpoint'i"""
    conn = sqlite3.connect(DB_PATH)
    total    = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    verified = conn.execute("SELECT COUNT(*) FROM observations WHERE verdict='verified'").fetchone()[0]
    pending  = conn.execute("SELECT COUNT(*) FROM observations WHERE verdict='pending'").fetchone()[0]
    flagged  = conn.execute("SELECT COUNT(*) FROM observations WHERE anomaly=1").fetchone()[0]
    avg_conf = conn.execute("SELECT AVG(confidence) FROM observations").fetchone()[0] or 0
    tier_dist = conn.execute("SELECT tier, COUNT(*) FROM observations GROUP BY tier").fetchall()
    conn.close()

    return {
        "total": total,
        "verified": verified,
        "pending": pending,
        "flagged": flagged,
        "avg_confidence": round(avg_conf, 3),
        "tier_distribution": {f"tier_{r[0]}": r[1] for r in tier_dist},
    }
