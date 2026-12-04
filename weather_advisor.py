from datetime import datetime
import json
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")

# Еталонні демо-координати (с. Ромодан / Миргородський р-н, Полтавська обл.)
DEFAULT_DEMO_COORDS = {
    "lat": 49.8583,
    "lon": 33.4286,
    "name": "Полтавська обл. (Миргородський р-н, демо-поле)",
}

# Кеш прогнозів у пам'яті: {(lat_2dec, lon_2dec, label): (timestamp, report_template)}
_WEATHER_CACHE = {}
CACHE_TTL_SECONDS = 1800  # 30 хвилин


def _evaluate_hour_conditions(temp, hum, wind, rain_prob):
    """Перевіряє агрономічні допуски для внесення ЗЗР та добрив."""
    reasons = []
    if wind > 4.5:
        reasons.append(f"сильний вітер ({wind} м/с)")
    if temp < 8.0:
        reasons.append(f"низька температура ({temp}°C)")
    elif temp > 25.0:
        reasons.append(f"спека ({temp}°C)")
    if hum < 45:
        reasons.append(f"сухе повітря ({hum}%)")
    if rain_prob > 25:
        reasons.append(f"ризик опадів ({rain_prob}%)")
    return len(reasons) == 0, reasons


def _format_weather_report(lat, lon, location_label, hourly_slots, source_name):
    """Формує єдиний структурований звіт для Telegram із погодинних слотів за київським часом."""
    good_hours = []
    current_status = None

    for i, slot in enumerate(hourly_slots[:24]):
        # Враховуємо ризик дощу у найближчі 3 години
        next_3h_rain = max(s["rain"] for s in hourly_slots[i : min(i + 3, len(hourly_slots))])
        is_suitable, reasons = _evaluate_hour_conditions(
            slot["temp"], slot["hum"], slot["wind"], next_3h_rain
        )

        if i == 0:
            current_status = {
                "time": slot["time"],
                "temp": slot["temp"],
                "hum": slot["hum"],
                "wind": slot["wind"],
                "rain": slot["rain"],
                "suitable": is_suitable,
                "reasons": reasons,
            }

        if is_suitable:
            good_hours.append(f"{slot['time']} ({slot['temp']}°C, вітер {slot['wind']} м/с)")

    lines = [
        "🌦 *Агро-метеоаналіз «Вікно обприскування»*",
        f"📍 *Локація:* {location_label} (`{round(float(lat), 4)}, {round(float(lon), 4)}`)",
        f"📡 *Джерело даних:* {source_name} (час Київ)",
        "",
    ]

    if current_status:
        verdict_icon = (
            "✅ МОЖНА ПРАЦЮВАТИ"
            if current_status["suitable"]
            else "⛔ ОБПРИСКУВАННЯ НЕ РЕКОМЕНДОВАНО"
        )
        start_hour = int(current_status["time"].split(":")[0])
        end_time_str = f"{(start_hour + 1) % 24:02d}:00"
        lines.extend([
            f"*Зараз {{NOW_TIME}} (прогноз на {current_status['time']}–{end_time_str}):* {verdict_icon}",
            f"• Температура: `{current_status['temp']} °C` | Вологість: `{current_status['hum']}%`",
            f"• Вітер (10 м): `{current_status['wind']} м/с` | Ймовірність опадів: `{current_status['rain']}%`",
        ])
        if not current_status["suitable"]:
            lines.append(f"• *Причина обмеження:* {', '.join(current_status['reasons'])}.")

    lines.append("")
    if good_hours:
        preview = "\n".join(f"  🟢 {h}" for h in good_hours[:6])
        more_note = (
            f"\n  _...та ще {len(good_hours) - 6} сприятливих год. протягом доби_"
            if len(good_hours) > 6
            else ""
        )
        lines.append(f"*Найближчі сприятливі вікна (на 24 год):*\n{preview}{more_note}")
    else:
        lines.append(
            "*Прогноз на 24 години:*\n"
            "  ⚠️ Сприятливих вікон для внесення ЗЗР не виявлено (холодно, вітряно або висока ймовірність опадів). "
            "Рекомендуємо перенести обробку."
        )

    return "\n".join(lines)


def _fetch_from_open_meteo(lat, lon):
    """Основний провайдер: Open-Meteo API."""
    params = urllib.parse.urlencode({
        "latitude": round(float(lat), 4),
        "longitude": round(float(lon), 4),
        "hourly": "temperature_2m,relative_humidity_2m,precipitation_probability,wind_speed_10m",
        "wind_speed_unit": "ms",
        "timezone": "Europe/Kyiv",
        "forecast_days": 2,
    })
    url = f"https://api.open-meteo.com/v1/forecast?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AgroPostachPlus-CRM/2.0 (https://mykolahurzhii.pythonanywhere.com)"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    humids = hourly.get("relative_humidity_2m", [])
    precip_probs = hourly.get("precipitation_probability", [])
    winds = hourly.get("wind_speed_10m", [])

    now_kyiv_iso = datetime.now(KYIV_TZ).strftime("%Y-%m-%dT%H:00")
    start_idx = 0
    for i, t in enumerate(times):
        if t >= now_kyiv_iso:
            start_idx = i
            break

    slots = []
    for idx in range(start_idx, min(start_idx + 24, len(times))):
        slots.append({
            "time": times[idx].split("T")[1],
            "temp": round(float(temps[idx]), 1),
            "hum": int(round(float(humids[idx]))),
            "wind": round(float(winds[idx]), 1),
            "rain": int(round(float(precip_probs[idx]))),
        })
    return slots, "Open-Meteo API"


def _fetch_from_met_no(lat, lon):
    """Резервний провайдер №1: MET Norway (Yr.no) Locationforecast 2.0 із конвертацією в Europe/Kyiv."""
    url = (
        f"https://api.met.no/weatherapi/locationforecast/2.0/compact"
        f"?lat={round(float(lat), 4)}&lon={round(float(lon), 4)}"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AgroPostachPlusBot/2.0 github.com/mykolahurzhii/agro-ai-telegram-bot",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    now_kyiv_hour = datetime.now(KYIV_TZ).replace(minute=0, second=0, microsecond=0)
    timeseries = data.get("properties", {}).get("timeseries", [])
    slots = []

    for entry in timeseries:
        time_iso = entry.get("time", "")
        if not time_iso:
            continue

        dt_utc = datetime.fromisoformat(time_iso.replace("Z", "+00:00"))
        dt_kyiv = dt_utc.astimezone(KYIV_TZ)

        if dt_kyiv < now_kyiv_hour:
            continue

        t_label = dt_kyiv.strftime("%H:%M")
        instant = entry.get("data", {}).get("instant", {}).get("details", {})
        next_1h = entry.get("data", {}).get("next_1_hours", {}).get("details", {})

        temp = round(float(instant.get("air_temperature", 0.0)), 1)
        hum = int(round(float(instant.get("relative_humidity", 70))))
        wind = round(float(instant.get("wind_speed", 0.0)), 1)
        precip_mm = float(next_1h.get("precipitation_amount", 0.0))
        rain_prob = 80 if precip_mm >= 0.3 else (35 if precip_mm > 0 else 5)

        slots.append({
            "time": t_label,
            "temp": temp,
            "hum": hum,
            "wind": wind,
            "rain": rain_prob,
        })

        if len(slots) >= 24:
            break

    return slots, "MET Norway (Yr.no API)"


def _fetch_from_wttr(lat, lon):
    """Резервний провайдер №2: wttr.in JSON API."""
    url = f"https://wttr.in/{round(float(lat), 4)},{round(float(lon), 4)}?format=j1"
    req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
    with urllib.request.urlopen(req, timeout=12) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    now_hour = datetime.now(KYIV_TZ).hour
    slots = []
    for day_idx, day in enumerate(data.get("weather", [])[:2]):
        for h in day.get("hourly", []):
            raw_t = str(h.get("time", "0")).zfill(4)
            hour_int = int(raw_t[:2])
            if day_idx == 0 and hour_int < now_hour:
                continue
            t_label = f"{raw_t[:2]}:{raw_t[2:]}"
            temp = round(float(h.get("tempC", 0)), 1)
            hum = int(h.get("humidity", 70))
            wind_kmh = float(h.get("windspeedKmph", 0))
            wind = round(wind_kmh / 3.6, 1)
            rain = int(h.get("chanceofrain", 0))
            slots.append({
                "time": t_label,
                "temp": temp,
                "hum": hum,
                "wind": wind,
                "rain": rain,
            })
    return slots[:24], "Wttr.in Weather API"


def fetch_spraying_forecast(lat, lon, location_label="Обране поле"):
    """Отримує погодинний прогноз із кешуванням та каскадним перемиканням провайдерів."""
    cache_key = (round(float(lat), 2), round(float(lon), 2), location_label)
    now_ts = time.time()
    now_kyiv_str = datetime.now(KYIV_TZ).strftime("%H:%M")

    if cache_key in _WEATHER_CACHE:
        cached_ts, cached_report = _WEATHER_CACHE[cache_key]
        if now_ts - cached_ts < CACHE_TTL_SECONDS:
            return cached_report.replace("{NOW_TIME}", now_kyiv_str)

    providers = [
        _fetch_from_open_meteo,
        _fetch_from_met_no,
        _fetch_from_wttr,
    ]

    last_error = None
    for provider_fn in providers:
        try:
            slots, source_name = provider_fn(lat, lon)
            if slots:
                report = _format_weather_report(lat, lon, location_label, slots, source_name)
                _WEATHER_CACHE[cache_key] = (now_ts, report)
                return report.replace("{NOW_TIME}", now_kyiv_str)
        except Exception as e:
            last_error = e
            print(f"[Weather fallback {provider_fn.__name__}]: {e}")
            continue

    raise Exception(f"Усі метеосервіси тимчасово недоступні ({last_error})")
