"""
WeatherMesh — Confidence Scoring System

Her gözlem için 0.0-1.0 arası güven skoru üretir.
Tier sistemi + coğrafi tutarlılık + zaman serisi analizi.
"""

import sqlite3
from datetime import datetime

DB_PATH = "observations.db"

# ── Condition grupları (benzer koşullar) ──────────────────
CONDITION_GROUPS = {
    'clear':         'dry',
    'partly_cloudy': 'dry',
    'mostly_cloudy': 'cloudy',
    'overcast':      'cloudy',
    'light_rain':    'wet',
    'rain':          'wet',
    'heavy_rain':    'wet',
    'drizzle':       'wet',
    'thunderstorm':  'wet',
    'snow':          'frozen',
    'sleet':         'frozen',
    'hail':          'frozen',
    'fog':           'low_vis',
    'mist':          'low_vis',
    'haze':          'low_vis',
    'windy':         'dry',
    'hot':           'dry',
    'cold':          'dry',
}

def get_condition_group(condition):
    return CONDITION_GROUPS.get(condition, 'unknown')


def get_user_tier(lat, lon, sensor_available):
    """
    Kullanıcının geçmişine göre tier belirle.
    Tier 1: sensör var
    Tier 2: 5+ doğrulanmış geçmiş gözlem
    Tier 3: yeni / manuel
    """
    if sensor_available:
        return 1, "sensor"

    conn = sqlite3.connect(DB_PATH)
    # Aynı yakın konumdan geçmiş doğrulanmış gözlem sayısı
    # (Gerçek sistemde user_id kullanılır; şimdilik konum bazlı)
    history = conn.execute("""
        SELECT COUNT(*) FROM observations
        WHERE ABS(lat - ?) < 0.05 AND ABS(lon - ?) < 0.05
        AND anomaly = 0
    """, (lat, lon)).fetchone()[0]
    conn.close()

    if history >= 5:
        return 2, "trusted_user"
    return 3, "new_manual"


def get_geographic_consistency(lat, lon, condition, timestamp):
    """
    2 km içindeki son 1 saatin gözlemleri ile karşılaştır.
    Aynı group → tutarlı, farklı group → tutarsız.
    """
    deg_2km = 2 / 111.0
    one_hour_ago = timestamp - 3_600_000

    conn = sqlite3.connect(DB_PATH)
    nearby = conn.execute("""
        SELECT user_cond, COUNT(*) as cnt
        FROM observations
        WHERE ABS(lat - ?) < ? AND ABS(lon - ?) < ?
        AND timestamp > ?
        GROUP BY user_cond
        ORDER BY cnt DESC
    """, (lat, deg_2km, lon, deg_2km, one_hour_ago)).fetchall()
    conn.close()

    if not nearby:
        return None, "no_nearby_data"

    total = sum(r[1] for r in nearby)
    my_group = get_condition_group(condition)

    # Yakındaki dominant group
    dominant_cond = nearby[0][0]
    dominant_group = get_condition_group(dominant_cond)
    dominant_ratio = nearby[0][1] / total

    if my_group == dominant_group:
        return True, f"consistent ({dominant_ratio:.0%} nearby agree)"
    else:
        return False, f"inconsistent (dominant: {dominant_group}, mine: {my_group})"


def get_time_series_anomaly(lat, lon, condition, timestamp):
    """
    Son 3 saatte ani sıçrama var mı?
    Örn: herkes 'dry' derken biri 'wet' dedi → şüpheli
    """
    deg_5km = 5 / 111.0
    three_hours_ago = timestamp - 10_800_000

    conn = sqlite3.connect(DB_PATH)
    recent = conn.execute("""
        SELECT user_cond, timestamp FROM observations
        WHERE ABS(lat - ?) < ? AND ABS(lon - ?) < ?
        AND timestamp > ?
        ORDER BY timestamp DESC
        LIMIT 20
    """, (lat, deg_5km, lon, deg_5km, three_hours_ago)).fetchall()
    conn.close()

    if len(recent) < 3:
        return False, "insufficient_history"

    my_group = get_condition_group(condition)
    groups = [get_condition_group(r[0]) for r in recent]

    # Son 3 saatin dominant grubu
    from collections import Counter
    dominant = Counter(groups).most_common(1)[0][0]

    if my_group != dominant and groups.count(my_group) == 0:
        return True, f"sudden_change (region was '{dominant}', now '{my_group}')"

    return False, "normal"


def calculate_confidence(payload):
    """
    Ana fonksiyon. Tüm faktörleri birleştirip confidence score üretir.
    Returns: dict with score, tier, breakdown, verdict
    """
    lat = payload.get("lat", 0)
    lon = payload.get("lon", 0)
    condition = payload.get("userCondition", "")
    sensor_available = payload.get("sensorAvailable", False)
    pressure = payload.get("pressure")
    owm_pressure = payload.get("owmPressure")
    timestamp = payload.get("timestamp", 0)

    breakdown = {}

    # 1. Tier
    tier, tier_reason = get_user_tier(lat, lon, sensor_available)
    tier_weights = {1: 1.0, 2: 0.7, 3: 0.4}
    base_score = tier_weights[tier]
    breakdown["tier"] = {"value": tier, "reason": tier_reason, "weight": base_score}

    # 2. Basınç farkı (sensör varsa)
    pressure_penalty = 0
    if pressure and owm_pressure:
        diff = abs(pressure - owm_pressure)
        if diff > 20:
            pressure_penalty = -0.4
            breakdown["pressure"] = {"diff": diff, "penalty": pressure_penalty, "note": "extreme_diff"}
        elif diff > 10:
            pressure_penalty = -0.2
            breakdown["pressure"] = {"diff": diff, "penalty": pressure_penalty, "note": "high_diff"}
        else:
            pressure_penalty = 0.1
            breakdown["pressure"] = {"diff": diff, "penalty": pressure_penalty, "note": "consistent"}
    else:
        breakdown["pressure"] = {"note": "no_sensor_data"}

    # 3. Coğrafi tutarlılık
    geo_consistent, geo_reason = get_geographic_consistency(lat, lon, condition, timestamp)
    geo_score = 0
    if geo_consistent is True:
        geo_score = 0.2
    elif geo_consistent is False:
        geo_score = -0.3
    breakdown["geographic"] = {"consistent": geo_consistent, "reason": geo_reason, "score": geo_score}

    # 4. Zaman serisi
    time_anomaly, time_reason = get_time_series_anomaly(lat, lon, condition, timestamp)
    time_score = -0.2 if time_anomaly else 0.1
    breakdown["timeseries"] = {"anomaly": time_anomaly, "reason": time_reason, "score": time_score}

    # 5. Final score
    final_score = round(
        base_score + pressure_penalty + geo_score + time_score,
        2
    )
    final_score = max(0.0, min(1.0, final_score))  # clamp 0-1

    # 6. Verdict
    if final_score >= 0.65:
        verdict = "verified"
        anomaly = False
    elif final_score >= 0.35:
        verdict = "pending"
        anomaly = False
    else:
        verdict = "flagged"
        anomaly = True

    return {
        "score": final_score,
        "tier": tier,
        "tier_reason": tier_reason,
        "verdict": verdict,
        "anomaly": anomaly,
        "breakdown": breakdown,
    }
