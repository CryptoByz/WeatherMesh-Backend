from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import Optional
import sqlite3, os, httpx, asyncio
from datetime import datetime, timezone
from contextlib import asynccontextmanager

DB_PATH = "observations.db"
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# ── DB Setup ────────────────────────────────────────────────
def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS observations (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            lat         REAL,
            lon         REAL,
            user_cond   TEXT,
            pressure    REAL,
            owm_pressure REAL,
            owm_cond    TEXT,
            owm_temp    REAL,
            sensor_avail INTEGER,
            anomaly     INTEGER DEFAULT 0,
            anomaly_reason TEXT,
            timestamp   INTEGER,
            created_at  TEXT
        )
    """)
    conn.commit()
    conn.close()

# ── Anomaly Detection ───────────────────────────────────────
def detect_anomaly(payload: dict) -> tuple[bool, str]:
    """
    Basit kural tabanlı anomali tespiti.
    Gerçek sistemde Hermes agent buraya bağlanır.
    """
    reasons = []

    # 1. Basınç farkı çok büyükse
    if payload.get("pressure") and payload.get("owm_pressure"):
        diff = abs(payload["pressure"] - payload["owm_pressure"])
        if diff > 15:
            reasons.append(f"Basınç farkı yüksek: {diff:.1f} hPa")

    # 2. Sensör varken kullanıcı girişi seçilmişse — şüpheli
    # (Bu bilgi sensor_available ile gelir; ileriki versiyonda kontrol edilir)

    # 3. Aynı konumdan son 5 dk içinde 3+ submission
    conn = sqlite3.connect(DB_PATH)
    recent = conn.execute("""
        SELECT COUNT(*) FROM observations
        WHERE ABS(lat - ?) < 0.001 AND ABS(lon - ?) < 0.001
        AND timestamp > ?
    """, (payload["lat"], payload["lon"], payload["timestamp"] - 300000)).fetchone()[0]
    conn.close()
    if recent >= 3:
        reasons.append(f"Kısa sürede çok fazla gözlem: {recent} adet")

    return bool(reasons), "; ".join(reasons) if reasons else ""

# ── Telegram ────────────────────────────────────────────────
async def send_telegram(msg: str):
    if not TG_TOKEN or not TG_CHAT_ID:
        return
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    async with httpx.AsyncClient() as client:
        try:
            await client.post(url, json={"chat_id": TG_CHAT_ID, "text": msg, "parse_mode": "HTML"})
        except Exception as e:
            print(f"Telegram error: {e}")

async def send_daily_report():
    """Her gün saat 09:00'da Telegram raporu gönder."""
    while True:
        now = datetime.now(timezone.utc)
        # Basit: her 24 saatte bir gönder
        await asyncio.sleep(86400)
        conn = sqlite3.connect(DB_PATH)
        total = conn.execute("SELECT COUNT(*) FROM observations WHERE timestamp > ?",
                             (int((datetime.now().timestamp() - 86400) * 1000),)).fetchone()[0]
        anomalies = conn.execute("SELECT COUNT(*) FROM observations WHERE anomaly=1 AND timestamp > ?",
                                 (int((datetime.now().timestamp() - 86400) * 1000),)).fetchone()[0]
        top_cond = conn.execute("""
            SELECT user_cond, COUNT(*) as c FROM observations
            WHERE timestamp > ?
            GROUP BY user_cond ORDER BY c DESC LIMIT 3
        """, (int((datetime.now().timestamp() - 86400) * 1000),)).fetchall()
        conn.close()

        cond_text = "\n".join([f"  {r[0]}: {r[1]} gözlem" for r in top_cond]) or "  Veri yok"
        msg = (
            f"🌤 <b>WeatherMesh Günlük Rapor</b>\n"
            f"📅 {datetime.now().strftime('%d.%m.%Y')}\n\n"
            f"📊 Toplam gözlem: <b>{total}</b>\n"
            f"⚑ Anomali flaglenen: <b>{anomalies}</b>\n\n"
            f"🏆 En çok bildirilen durumlar:\n{cond_text}"
        )
        await send_telegram(msg)

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    asyncio.create_task(send_daily_report())
    yield

# ── App ─────────────────────────────────────────────────────
app = FastAPI(title="WeatherMesh API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Models ──────────────────────────────────────────────────
class ObservationIn(BaseModel):
    lat: float
    lon: float
    userCondition: str
    pressure: Optional[float] = None
    owmPressure: Optional[float] = None
    owmCondition: Optional[str] = None
    owmTemp: Optional[float] = None
    sensorAvailable: Optional[bool] = None
    timestamp: int

# ── Endpoints ───────────────────────────────────────────────
@app.get("/health")
def health():
    conn = sqlite3.connect(DB_PATH)
    total = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    conn.close()
    return {"status": "ok", "total_observations": total, "version": "1.0.0"}

@app.post("/observation")
async def post_observation(obs: ObservationIn):
    payload = obs.model_dump()
    anomaly, reason = detect_anomaly(payload)

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.execute("""
        INSERT INTO observations
        (lat, lon, user_cond, pressure, owm_pressure, owm_cond, owm_temp,
         sensor_avail, anomaly, anomaly_reason, timestamp, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        obs.lat, obs.lon, obs.userCondition, obs.pressure, obs.owmPressure,
        obs.owmCondition, obs.owmTemp,
        1 if obs.sensorAvailable else 0,
        1 if anomaly else 0, reason,
        obs.timestamp, datetime.now(timezone.utc).isoformat()
    ))
    obs_id = cursor.lastrowid
    conn.commit()
    conn.close()

    # Anomali varsa anında Telegram bildirimi
    if anomaly:
        msg = (
            f"⚑ <b>Anomali Tespit Edildi</b>\n"
            f"📍 {obs.lat:.4f}°N {obs.lon:.4f}°E\n"
            f"🌡 Kullanıcı: {obs.userCondition} | OWM: {obs.owmCondition}\n"
            f"📊 Basınç farkı: {abs((obs.pressure or 0) - (obs.owmPressure or 0)):.1f} hPa\n"
            f"❓ Sebep: {reason}"
        )
        asyncio.create_task(send_telegram(msg))

    return {
        "id": obs_id,
        "status": "verified" if not anomaly else "flagged",
        "anomaly": anomaly,
        "message": "Gözlem kaydedildi ✓" if not anomaly else f"Gözlem flaglendi: {reason}",
    }

@app.get("/observations")
def get_observations(lat: float, lon: float, radius: float = 10):
    # radius km → yaklaşık derece dönüşümü (1 derece ≈ 111 km)
    deg = radius / 111.0
    conn = sqlite3.connect(DB_PATH)
    rows = conn.execute("""
        SELECT id, lat, lon, user_cond, pressure, timestamp, anomaly
        FROM observations
        WHERE ABS(lat - ?) < ? AND ABS(lon - ?) < ?
        ORDER BY timestamp DESC
        LIMIT 50
    """, (lat, deg, lon, deg)).fetchall()
    conn.close()

    observations = [
        {
            "id": str(r[0]),
            "lat": r[1], "lon": r[2],
            "userCondition": r[3],
            "pressure": r[4],
            "timestamp": r[5],
            "verified": r[6] == 0,  # anomaly=0 → verified
        }
        for r in rows
    ]
    return {"count": len(observations), "observations": observations}
