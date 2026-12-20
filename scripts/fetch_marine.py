#!/usr/bin/env python3
"""
fetch_marine.py — raccoglie le condizioni del mare a Mazzacane / Scalamasciu
(Corsano, LE) da Open-Meteo e aggiorna data/history.json senza duplicati.

Esecuzione tipica (GitHub Actions, 3 volte al giorno):
    python scripts/fetch_marine.py

Output: data/history.json — array di oggetti, una voce per giorno,
con i valori massimi/giornalieri ricavati dalla previsione oraria del modello.
"""

from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# ---------------------------------------------------------------------------
# CONFIG — punto scelto sulla mappa (in acqua, davanti a Saline Mazzacane
# e Funnuvojere, ~300-400 m dalla costa).
# Nota: il modello risponde dalla cella di griglia più vicina (~39.875 N,
# 18.458 E, alcuni km al largo). È normale: la griglia marina è larga
# qualche chilometro, quindi i valori sono una stima del mare aperto.
# ---------------------------------------------------------------------------
LAT = 39.889038
LON = 18.398978
TIMEZONE = "Europe/Rome"
FORECAST_DAYS = 7

MARINE_API = "https://marine-api.open-meteo.com/v1/marine"
WEATHER_API = "https://api.open-meteo.com/v1/forecast"

MARINE_HOURLY = ",".join([
    "wave_height", "wave_direction", "wave_period",
    "wind_wave_height", "wind_wave_direction", "wind_wave_period",
    "swell_wave_height", "swell_wave_direction", "swell_wave_period",
    "sea_surface_temperature",
])
WEATHER_HOURLY = "temperature_2m,wind_speed_10m,wind_direction_10m,wind_gusts_10m,cloud_cover"

ROOT = Path(__file__).resolve().parent.parent
HISTORY_PATH = ROOT / "data" / "history.json"


def fetch(url: str, params: dict) -> dict:
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": "mare-mazzacane/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def pick(series: list, idx: int):
    """Valore numerico o None."""
    if not series or idx >= len(series):
        return None
    v = series[idx]
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def daily_extremes(times: list, series: list) -> dict:
    """Massimo per data (YYYY-MM-DD) di una serie oraria."""
    out: dict[str, float] = {}
    if not series:
        return out
    for i, t in enumerate(times):
        v = pick(series, i)
        if v is None:
            continue
        day = t[:10]
        if day not in out or v > out[day]:
            out[day] = v
    return out


def main() -> int:
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")

    marine = fetch(MARINE_API, {
        "latitude": LAT, "longitude": LON, "timezone": TIMEZONE,
        "forecast_days": FORECAST_DAYS, "hourly": MARINE_HOURLY,
    })
    weather = fetch(WEATHER_API, {
        "latitude": LAT, "longitude": LON, "timezone": TIMEZONE,
        "forecast_days": FORECAST_DAYS, "wind_speed_unit": "kn",
        "hourly": WEATHER_HOURLY,
        "daily": "sunrise,sunset",
    })

    mh = marine.get("hourly", {})
    wh = weather.get("hourly", {})
    mtimes = mh.get("time", [])
    wtimes = wh.get("time", [])

    wave_max = daily_extremes(mtimes, mh.get("wave_height"))
    wave_dir_at_max = {}
    if mh.get("wave_height") and mh.get("wave_direction"):
        for i, t in enumerate(mtimes):
            h = pick(mh["wave_height"], i)
            if h is None:
                continue
            day = t[:10]
            if day not in wave_dir_at_max or h > wave_dir_at_max[day][0]:
                wave_dir_at_max[day] = (h, pick(mh["wave_direction"], i))

    swell_max = daily_extremes(mtimes, mh.get("swell_wave_height"))
    period_max = daily_extremes(mtimes, mh.get("wave_period"))
    sst = daily_extremes(mtimes, mh.get("sea_surface_temperature"))
    wind_max = daily_extremes(wtimes, wh.get("wind_speed_10m"))
    gust_max = daily_extremes(wtimes, wh.get("wind_gusts_10m"))

    sr = (weather.get("daily") or {}).get("sunrise") or []
    ss = (weather.get("daily") or {}).get("sunset") or []
    sunrise = sr[0] if sr else None
    sunset = ss[0] if ss else None

    snapshots = []
    for day in sorted(wave_max.keys()):
        d = wave_dir_at_max.get(day, (None, None))
        snapshots.append({
            "date": day,
            "fetched_at": now.isoformat(timespec="seconds"),
            "source": "open-meteo-model",
            "lat": LAT,
            "lon": LON,
            "wave_height_m_max": round(wave_max[day], 2),
            "wave_direction_deg_at_max": round(d[1], 0) if d[1] is not None else None,
            "wave_period_s_max": round(period_max[day], 1) if day in period_max else None,
            "swell_height_m_max": round(swell_max[day], 2) if day in swell_max else None,
            "sea_surface_temperature_c": round(sst[day], 1) if day in sst else None,
            "wind_speed_kn_max": round(wind_max[day], 0) if day in wind_max else None,
            "wind_gust_kn_max": round(gust_max[day], 0) if day in gust_max else None,
        })

    if not snapshots:
        print("Nessun dato valido ricevuto da Open-Meteo; nessuna modifica.", file=sys.stderr)
        return 1

    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    if HISTORY_PATH.exists():
        try:
            history = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
            if not isinstance(history, list):
                history = []
        except json.JSONDecodeError:
            history = []
    else:
        history = []

    # merge per data: aggiorna le giornate già presenti (le previsioni si affinano),
    # aggiunge le nuove, non tocca le giornate passate non più coperte dalla previsione.
    by_date = {e.get("date"): e for e in history if isinstance(e, dict) and e.get("date")}
    added = 0
    for snap in snapshots:
        if snap["date"] not in by_date:
            added += 1
        by_date[snap["date"]] = snap

    merged = [by_date[k] for k in sorted(by_date.keys())]
    HISTORY_PATH.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")
    print(f"Storico aggiornato: {len(merged)} giornate totali (+{added} nuove). "
          f"Ultima: {merged[-1]['date']} — onde max {merged[-1]['wave_height_m_max']} m. "
          f"Alba {sunrise} / tramonto {sunset}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
