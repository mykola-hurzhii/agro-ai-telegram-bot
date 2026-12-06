from datetime import datetime
import json
import re
import time
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

KYIV_TZ = ZoneInfo("Europe/Kyiv")

# Межі України для точного фільтрування населених пунктів
UKRAINE_BBOX = "22.0,44.2,40.3,52.4"

# Кеш прогнозів у пам'яті: {(lat_2dec, lon_2dec, label): (timestamp, report_template)}
_WEATHER_CACHE = {}
CACHE_TTL_SECONDS = 1800  # 30 хвилин


def _shorten_region_name(state, county=""):
    """Скорочує назву області та району для охайного відображення на кнопках Telegram."""
    short_state = state.replace("область", "обл.").strip()
    short_county = county.replace("район", "р-н").strip()
    if short_state and short_county and short_county.lower() != short_state.lower():
        return f"{short_state}, {short_county}"
    return short_state or short_county


def _place_type_prefix(osm_value):
    """Повертає короткий префікс типу населеного пункту (смт / с. / м.)."""
    mapping = {
        "city": "м.",
        "town": "смт",
        "village": "с.",
        "hamlet": "с.",
    }
    return mapping.get(str(osm_value).lower(), "")


def _format_button_label(name, region_hint, place_prefix=""):
    """Формує короткий підпис кнопки без обрізання слів посередині."""
    title = f"{place_prefix} {name}".strip() if place_prefix else name
    if not region_hint:
        return f"📍 {title}"
    full = f"📍 {title} ({region_hint})"
    if len(full) <= 58:
        return full
    short_region = region_hint.split(",")[0].strip()
    return f"📍 {title} ({short_region})"


def _is_duplicate_location(existing_list, lat, lon, threshold_deg=0.05):
    """Відсіює лише дублікати однієї й тієї самої точки (в радіусі ~4-5 км)."""
    for item in existing_list:
        if abs(item["lat"] - lat) < threshold_deg and abs(item["lon"] - lon) < threshold_deg:
            return True
    return False


def _parse_direct_coordinates(text):
    """Перевіряє, чи ввів користувач координати напряму (наприклад: 49.789, 33.719)."""
    match = re.match(
        r"^\s*([+-]?\d{1,2}\.\d+)\s*[,;\s]\s*([+-]?\d{1,3}\.\d+)\s*$",
        text.strip(),
    )
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if -90 <= lat <= 90 and -180 <= lon <= 180:
        label = f"Координати поля ({round(lat, 4)}, {round(lon, 4)})"
        return [{
            "lat": lat,
            "lon": lon,
            "name": label,
            "btn_label": f"📍 {label}",
        }]
    return None


def _geocode_photon_candidates(clean_query):
    """Шукає всі відповідні населені пункти в Україні через Photon (OpenStreetMap)."""
    params = urllib.parse.urlencode({
        "q": clean_query,
        "bbox": UKRAINE_BBOX,
        "limit": 15,
    })
    url = f"https://photon.komoot.io/api/?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AgroPostachPlus-Weather/2.4"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    candidates = []
    allowed_places = {"city", "town", "village", "hamlet", "suburb", "locality"}

    for feat in data.get("features", []):
        props = feat.get("properties", {})
        coords = feat.get("geometry", {}).get("coordinates", [])
        if len(coords) < 2:
            continue

        country_code = str(props.get("countrycode", "")).upper()
        if country_code and country_code != "UA":
            continue

        osm_key = props.get("osm_key", "")
        osm_value = props.get("osm_value", "")
        if osm_key and osm_key != "place" and osm_value not in allowed_places:
            continue

        lat = float(coords[1])
        lon = float(coords[0])
        if _is_duplicate_location(candidates, lat, lon):
            continue

        name = props.get("name") or clean_query
        state = props.get("state", "")
        county = props.get("county", "")
        prefix = _place_type_prefix(osm_value)

        details = [p for p in (county, state) if p and p.lower() != name.lower()]
        title_with_prefix = f"{prefix} {name}".strip() if prefix else name
        full_label = f"{title_with_prefix}, {', '.join(details[:2])}" if details else title_with_prefix

        region_hint = _shorten_region_name(state, county)
        btn_text = _format_button_label(name, region_hint, prefix)

        candidates.append({
            "lat": lat,
            "lon": lon,
            "name": full_label,
            "btn_label": btn_text,
        })
        if len(candidates) >= 6:
            break

    return candidates


def _geocode_open_meteo_candidates(clean_query):
    """Шукає населені пункти через Open-Meteo Geocoding API по Україні."""
    params = urllib.parse.urlencode({
        "name": clean_query,
        "count": 10,
        "language": "uk",
        "format": "json",
        "countryCode": "UA",
    })
    url = f"https://geocoding-api.open-meteo.com/v1/search?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AgroPostachPlus-CRM/2.4"},
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    candidates = []
    for item in data.get("results", []):
        lat = float(item["latitude"])
        lon = float(item["longitude"])
        if _is_duplicate_location(candidates, lat, lon):
            continue

        name = item.get("name", clean_query)
        admin1 = item.get("admin1", "")
        admin2 = item.get("admin2", "")

        details = [p for p in (admin2, admin1) if p and p.lower() != name.lower()]
        full_label = f"{name}, {', '.join(details[:2])}" if details else name

        region_hint = _shorten_region_name(admin1, admin2)
        btn_text = _format_button_label(name, region_hint)

        candidates.append({
            "lat": lat,
            "lon": lon,
            "name": full_label,
            "btn_label": btn_text,
        })
        if len(candidates) >= 6:
            break

    return candidates


def _geocode_nominatim_candidates(clean_query):
    """Резервний геокодер OpenStreetMap Nominatim з фільтром countrycodes=ua."""
    params = urllib.parse.urlencode({
        "q": clean_query,
        "countrycodes": "ua",
        "format": "json",
        "limit": 5,
        "accept-language": "uk",
    })
    url = f"https://nominatim.openstreetmap.org/search?{params}"
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AgroPostachPlusBot/2.4 (contact@agropostach.ua)"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        results = json.loads(resp.read().decode("utf-8"))

    candidates = []
    for item in results:
        lat = float(item["lat"])
        lon = float(item["lon"])
        if _is_duplicate_location(candidates, lat, lon):
            continue

        display_parts = [p.strip() for p in item.get("display_name", "").split(",")]
        name = display_parts[0] if display_parts else clean_query
        short_label = ", ".join(display_parts[:3]) if len(display_parts) >= 2 else name
        region_hint = display_parts[2].replace("область", "обл.").strip() if len(display_parts) >= 3 else ""
        btn_text = _format_button_label(name, region_hint)

        candidates.append({
            "lat": lat,
            "lon": lon,
            "name": short_label,
            "btn_label": btn_text,
        })

    return candidates


def geocode_settlement(city_query):
    """Повертає список населених пунктів України для вибору області/району або прямого прогнозу."""
    clean_query = city_query.strip()
    if len(clean_query) < 2:
        return []

    direct_coords = _parse_direct_coordinates(clean_query)
    if direct_coords:
        return direct_coords

    normalized_query = re.sub(
        r"^(?:с\.|смт\.?|м\.|село|місто)\s+",
        "",
        clean_query,
        flags=re.IGNORECASE,
    ).strip()

    merged = []
    for geocoder_fn in (
        _geocode_photon_candidates,
        _geocode_open_meteo_candidates,
        _geocode_nominatim_candidates,
    ):
        try:
            found = geocoder_fn(normalized_query)
            for item in found:
                if not _is_duplicate_location(merged, item["lat"], item["lon"]):
                    merged.append(item)
                    if len(merged) >= 6:
                        return merged
        except Exception as e:
            print(f"[Geocoding fallback {geocoder_fn.__name__}]: {e}")
            continue

    return merged


def _evaluate_spraying_conditions(temp, hum, wind, rain_prob):
    """Перевіряє агрономічні допуски для внесення ЗЗР по листу."""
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


def _is_frozen_soil_fertilizing_ok(temp, wind, rain_prob):
    """Перевіряє умови для зимового/ранньовесняного підживлення озимих по мерзлоталому ґрунту."""
    return (-5.0 <= temp <= 2.0) and (wind <= 5.0) and (rain_prob <= 30)


def _format_weather_report(lat, lon, location_label, hourly_slots, source_name):
    """Формує структурований агро-метеозвіт із урахуванням сезону та 12-годинної динаміки."""
    good_spraying_hours = []
    frozen_soil_hours = []
    current_status = None

    for i, slot in enumerate(hourly_slots[:24]):
        next_3h_rain = max(s["rain"] for s in hourly_slots[i : min(i + 3, len(hourly_slots))])
        is_suitable, reasons = _evaluate_spraying_conditions(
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
            good_spraying_hours.append(f"{slot['time']} ({slot['temp']}°C, вітер {slot['wind']} м/с)")
        elif _is_frozen_soil_fertilizing_ok(slot["temp"], slot["wind"], next_3h_rain):
            frozen_soil_hours.append(f"{slot['time']} ({slot['temp']}°C, вітер {slot['wind']} м/с)")

    lines = [
        "🌦 *Агро-метеоаналіз поля*",
        f"📍 *Локація:* {location_label} (`{round(float(lat), 4)}, {round(float(lon), 4)}`)",
        f"📡 *Джерело:* {source_name} (час Київ)",
        "",
    ]

    if current_status:
        verdict_icon = (
            "✅ МОЖНА ОБПРИСКУВАТИ"
            if current_status["suitable"]
            else "⛔ ОБПРИСКУВАННЯ ЗЗР НЕ РЕКОМЕНДОВАНО"
        )
        start_hour = int(current_status["time"].split(":")[0])
        end_time_str = f"{(start_hour + 1) % 24:02d}:00"
        lines.extend([
            f"*Зараз {{NOW_TIME}} (прогноз на {current_status['time']}–{end_time_str}):* {verdict_icon}",
            f"• Температура: `{current_status['temp']} °C` | Вологість: `{current_status['hum']}%`",
            f"• Вітер (10 м): `{current_status['wind']} м/с` | Опади: `{current_status['rain']}%`",
        ])
        if not current_status["suitable"]:
            lines.append(f"• *Причина обмеження:* {', '.join(current_status['reasons'])}.")

    lines.append("")
    if good_spraying_hours:
        preview = "\n".join(f"  🟢 {h}" for h in good_spraying_hours[:6])
        more_note = (
            f"\n  _...та ще {len(good_spraying_hours) - 6} сприятливих год. протягом доби_"
            if len(good_spraying_hours) > 6
            else ""
        )
        lines.append(f"*Сприятливі вікна для ЗЗР (на 24 год):*\n{preview}{more_note}")
    else:
        lines.append("*Вікна для внесення ЗЗР по листу:*\n  ⚠️ Сприятливих вікон (+8…+25°C, штиль) найближчу добу немає.")

        if frozen_soil_hours:
            f_preview = "\n".join(f"  ❄️ {h}" for h in frozen_soil_hours[:4])
            lines.append(
                "\n*Підживлення озимих по мерзлоталому ґрунту (-5…+2°C):*\n"
                f"{f_preview}\n"
                "  💡 _Умови підходять для внесення аміачної селітри._"
            )

        dynamics = []
        for idx in range(0, min(13, len(hourly_slots)), 3):
            s = hourly_slots[idx]
            dynamics.append(f"  • `{s['time']}`: `{s['temp']}°C`, вітер `{s['wind']} м/с`, опади `{s['rain']}%`")
        if dynamics:
            lines.append("\n*Динаміка погоди на найближчі 12 годин:*\n" + "\n".join(dynamics))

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
        headers={"User-Agent": "AgroPostachPlus-CRM/2.4 (https://mykolahurzhii.pythonanywhere.com)"},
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
            "User-Agent": "AgroPostachPlusBot/2.4 github.com/mykolahurzhii/agro-ai-telegram-bot",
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
