from datetime import datetime
import json
import urllib.parse
import urllib.request

# Еталонні демо-координати (с. Ромодан / Миргородський р-н, Полтавська обл.)
DEFAULT_DEMO_COORDS = {
    "lat": 49.8583,
    "lon": 33.4286,
    "name": "Полтавська обл. (Миргородський р-н, демо-поле)",
}


def fetch_spraying_forecast(lat, lon, location_label="Обране поле"):
    """Отримує погодинний прогноз із Open-Meteo API та розраховує агрономічні вікна обприскування."""
    params = urllib.parse.urlencode({
        "latitude": round(float(lat), 4),
        "longitude": round(float(lon), 4),
        "hourly": "temperature_2m,relative_humidity_2m,precipitation_probability,wind_speed_10m",
        "wind_speed_unit": "ms",
        "timezone": "Europe/Kyiv",
        "forecast_days": 2,
    })
    url = f"https://api.open-meteo.com/v1/forecast?{params}"

    req = urllib.request.Request(url, headers={"User-Agent": "AgroPostachPlus-Weather/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    temps = hourly.get("temperature_2m", [])
    humids = hourly.get("relative_humidity_2m", [])
    precip_probs = hourly.get("precipitation_probability", [])
    winds = hourly.get("wind_speed_10m", [])

    now_iso = datetime.now().strftime("%Y-%m-%dT%H:00")
    start_idx = 0
    for i, t in enumerate(times):
        if t >= now_iso:
            start_idx = i
            break

    # Аналізуємо найближчі 24 години
    window_slice = range(start_idx, min(start_idx + 24, len(times)))
    good_hours = []
    current_status = None

    for idx in window_slice:
        t_str = times[idx].split("T")[1]
        temp = temps[idx]
        hum = humids[idx]
        rain_prob = precip_probs[idx]
        wind = winds[idx]

        # Перевіряємо ризик змивання дощем у найближчі 3 години
        next_3h_rain = max(precip_probs[idx : min(idx + 3, len(precip_probs))])

        # Агрономічні допуски для внесення ЗЗР:
        # 1) вітер <= 4.5 м/с (без зносу краплі)
        # 2) температура від +8 до +25 °C (без термічного шоку та випаровування)
        # 3) вологість >= 45%
        # 4) ймовірність дощу найближчі 3 год <= 25%
        reasons = []
        if wind > 4.5:
            reasons.append(f"сильний вітер ({wind} м/с)")
        if temp < 8.0:
            reasons.append(f"низька температура ({temp}°C)")
        elif temp > 25.0:
            reasons.append(f"спека ({temp}°C)")
        if hum < 45:
            reasons.append(f"сухе повітря ({hum}%)")
        if next_3h_rain > 25:
            reasons.append(f"ризик опадів ({next_3h_rain}%)")

        is_suitable = len(reasons) == 0
        if idx == start_idx:
            current_status = {
                "time": t_str,
                "temp": temp,
                "hum": hum,
                "wind": wind,
                "rain": rain_prob,
                "suitable": is_suitable,
                "reasons": reasons,
            }

        if is_suitable:
            good_hours.append(f"{t_str} ({temp}°C, вітер {wind} м/с)")

    lines = [
        f"🌦 *Агро-метеоаналіз «Вікно обприскування»*",
        f"📍 *Локація:* {location_label} (`{round(float(lat), 4)}, {round(float(lon), 4)}`)",
        "",
    ]

    if current_status:
        verdict_icon = "✅ МОЖНА ПРАЦЮВАТИ" if current_status["suitable"] else "⛔ ОБПРИСКУВАННЯ НЕ РЕКОМЕНДОВАНО"
        lines.extend([
            f"*Поточна година ({current_status['time']}):* {verdict_icon}",
            f"• Температура: `{current_status['temp']} °C` | Вологість: `{current_status['hum']}%`",
            f"• Вітер (10 м): `{current_status['wind']} м/с` | Ймовірність опадів: `{current_status['rain']}%`",
        ])
        if not current_status["suitable"]:
            lines.append(f"• *Причина обмеження:* {', '.join(current_status['reasons'])}.")

    lines.append("")
    if good_hours:
        preview = "\n".join(f"  🟢 {h}" for h in good_hours[:6])
        more_note = f"\n  _...та ще {len(good_hours) - 6} сприятливих год. протягом доби_" if len(good_hours) > 6 else ""
        lines.append(f"*Найближчі сприятливі вікна (на 24 год):*\n{preview}{more_note}")
    else:
        lines.append(
            "*Прогноз на 24 години:*\n"
            "  ⚠️ Сприятливих вікон для внесення ЗЗР не виявлено (холодно, вітряно або висока ймовірність опадів). "
            "Рекомендуємо перенести обробку."
        )

    return "\n".join(lines)
