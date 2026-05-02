# WeatherMesh — Backend

> Hyperlocal weather validation powered by crowdsourced data, AI anomaly detection, and Arc Network micro-payments.

## Overview

WeatherMesh validates global weather API data (OpenWeatherMap) against real local observations submitted by users. A 3-tier confidence scoring system, geographic consistency checks, and an AI agent (Hermes) work together to ensure data integrity.

## Architecture

```
[Mobile App] → POST /observation
                    ↓
            [Confidence Scoring]
            ├── Tier 1: Sensor data (barometer)
            ├── Tier 2: Trusted user (5+ verified history)
            └── Tier 3: New / manual entry
                    ↓
            [Anomaly Detection]
            ├── Pressure diff check (>15 hPa → flag)
            ├── Geographic consistency (2 km radius)
            └── Time-series analysis (sudden changes)
                    ↓
            [Hermes AI Agent]
            ├── Web search: local news & weather sources
            ├── Contextual validation (season, geography)
            └── Override scoring on edge cases
                    ↓
            [Arc Testnet]
            └── 0.001 USDC reward for verified observations
                    ↓
            [Telegram Bot]
            ├── Instant alert on anomalies
            └── Daily performance report (09:00)
```

## Endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/health` | Service status + observation counts |
| `POST` | `/observation` | Submit a new observation |
| `GET` | `/observations` | Get observations by location + radius |
| `GET` | `/stats` | Aggregated statistics |
| `GET` | `/dashboard` | Live HTML data dashboard |

## Confidence Scoring

Each observation receives a score from `0.0` to `1.0`:

| Factor | Weight |
|--------|--------|
| Tier 1 (sensor) | +1.0 base |
| Tier 2 (trusted user) | +0.7 base |
| Tier 3 (new/manual) | +0.4 base |
| Pressure consistent (<10 hPa diff) | +0.1 |
| Pressure anomaly (>20 hPa diff) | -0.4 |
| Geographic consistency | +0.2 / -0.3 |
| Time-series normal | +0.1 / -0.2 |

**Verdicts:** `verified` (≥0.65) · `pending` (0.35–0.65) · `flagged` (<0.35)

## Tech Stack

- **FastAPI** — REST API
- **SQLite** — Observation storage
- **Hermes Agent** — AI validation via webhook
- **Web3.py** — Arc Testnet USDC transfers
- **httpx** — Async Telegram notifications
- **Raspberry Pi 5** — 24/7 self-hosted deployment

## Setup

```bash
git clone https://github.com/CryptoByz/WeatherMesh-Backend.git
cd WeatherMesh-Backend

pip install -r requirements.txt

# Create .env
echo "TELEGRAM_BOT_TOKEN=your_token" > .env
echo "TELEGRAM_CHAT_ID=your_chat_id" >> .env
echo "ARC_TREASURY_PRIVATE_KEY=your_key" >> .env

python -m uvicorn main:app --host 0.0.0.0 --port 8000
```

## Deployment

Deployed on Raspberry Pi 5 as a systemd service — starts automatically on boot.

Arc Testnet config:
- Chain ID: `5042002`
- RPC: `https://rpc.testnet.arc.network`
- USDC: `0x3600000000000000000000000000000000000000`
