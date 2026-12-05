import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
import platform
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from bs4 import BeautifulSoup
from fpdf import FPDF
import telebot
from telebot.types import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup
from google import genai
from google.genai import types

from cv_scanner import (
    MODEL_PATH,
    edge_scanner,
    generate_demo_sample,
    get_process_ram_mb,
)
from weather_advisor import (
    fetch_spraying_forecast,
    geocode_settlement,
)

try:
    from curl_cffi import requests as cffi_requests
except ImportError:
    cffi_requests = None

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

# Зчитуємо ключі зі змінних оточення сервера
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "ВСТАВ_СЮДИ_ТОКЕН_ВІД_BOTFATHER")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "ВСТАВ_СЮДИ_КЛЮЧ_ВІД_GOOGLE_AI_STUDIO")
SCRAPER_API_KEY = os.environ.get("SCRAPER_API_KEY", "")
ADMIN_ID = int(os.environ.get("ADMIN_ID", 5281798463))

API_BASE_URL = os.environ.get("API_BASE_URL", "https://mykolahurzhii.pythonanywhere.com/api")
DJANGO_API_URL = os.environ.get("DJANGO_API_URL", f"{API_BASE_URL}/new-lead/")
DJANGO_PRODUCTS_URL = os.environ.get("DJANGO_PRODUCTS_URL", f"{API_BASE_URL}/products/")
DJANGO_SYNC_URL = os.environ.get("DJANGO_SYNC_URL", f"{API_BASE_URL}/sync-prices/")
DJANGO_BACKUP_URL = os.environ.get("DJANGO_BACKUP_URL", f"{API_BASE_URL}/backup-db/")
CRM_API_KEY = os.environ.get("CRM_API_KEY", "agro-secret-key-2026")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
KNOWLEDGE_PATH = os.path.join(BASE_DIR, "knowledge.txt")
LEADS_PATH = os.path.join(BASE_DIR, "leads.csv")
FONT_REGULAR_PATH = os.path.join(BASE_DIR, "DejaVuSans.ttf")
FONT_BOLD_PATH = os.path.join(BASE_DIR, "DejaVuSans-Bold.ttf")

with open(KNOWLEDGE_PATH, "r", encoding="utf-8") as f:
    STATIC_KNOWLEDGE_BASE = f.read()


# --- БЛОК ГЕНЕРАЦІЇ PDF КОМЕРЦІЙНОЇ ПРОПОЗИЦІЇ ---

def ensure_cyrillic_fonts():
    """Перевіряє наявність TTF-шрифтів із підтримкою кирилиці та завантажує їх за потреби."""
    fonts = [
        (
            FONT_REGULAR_PATH,
            "https://raw.githubusercontent.com/matplotlib/matplotlib/main/lib/matplotlib/mpl-data/fonts/ttf/DejaVuSans.ttf",
        ),
        (
            FONT_BOLD_PATH,
            "https://raw.githubusercontent.com/matplotlib/matplotlib/main/lib/matplotlib/mpl-data/fonts/ttf/DejaVuSans-Bold.ttf",
        ),
    ]
    for path, url in fonts:
        if not os.path.exists(path):
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as resp, open(path, "wb") as out_file:
                out_file.write(resp.read())


def generate_commercial_pdf(lead_info):
    """Формує PDF-документ із комерційною пропозицією в оперативній пам'яті."""
    ensure_cyrillic_fonts()
    parts = [p.strip() for p in lead_info.split("|")]
    client_name = parts[0] if len(parts) > 0 and parts[0] else "Шановний партнер"
    phone = parts[1] if len(parts) > 1 and parts[1] else "Не вказано"
    order_details = parts[2] if len(parts) > 2 and parts[2] else lead_info

    pdf = FPDF()
    pdf.set_margins(15, 15, 15)
    pdf.add_page()
    pdf.set_auto_page_break(auto=True, margin=15)

    pdf.add_font("DejaVu", "", FONT_REGULAR_PATH)
    pdf.add_font("DejaVu", "B", FONT_BOLD_PATH)
    font_family = "DejaVu"

    # Шапка компанії (темно-зелений фірмовий блок)
    pdf.set_fill_color(27, 67, 50)
    pdf.rect(0, 0, 210, 38, "F")

    pdf.set_text_color(255, 255, 255)
    pdf.set_font(font_family, "B", 18)
    pdf.set_xy(15, 10)
    pdf.cell(pdf.epw, 10, "АгроПостач Плюс", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_family, "", 10)
    pdf.set_xy(15, 21)
    pdf.cell(pdf.epw, 8, "B2B-постачання насіння, мінеральних добрив та ЗЗР по Україні", new_x="LMARGIN", new_y="NEXT")

    # Заголовок документа
    pdf.set_text_color(20, 20, 20)
    pdf.set_xy(15, 48)
    doc_number = datetime.now().strftime("%Y%m%d-%H%M")
    date_str = datetime.now().strftime("%d.%m.%Y")
    pdf.set_font(font_family, "B", 14)
    pdf.cell(pdf.epw, 10, f"КОМЕРЦІЙНА ПРОПОЗИЦІЯ № КП-{doc_number}", new_x="LMARGIN", new_y="NEXT")

    pdf.set_font(font_family, "", 10)
    pdf.set_text_color(90, 90, 90)
    pdf.set_x(pdf.l_margin)
    pdf.cell(pdf.epw, 6, f"Дата формування: {date_str} | Дійсна протягом 3 банківських днів", new_x="LMARGIN", new_y="NEXT")

    # Блок даних клієнта
    pdf.ln(6)
    pdf.set_fill_color(244, 247, 245)
    pdf.set_draw_color(200, 215, 205)
    pdf.set_text_color(20, 20, 20)
    pdf.set_font(font_family, "B", 11)
    pdf.set_x(pdf.l_margin)
    pdf.cell(pdf.epw, 9, f"  Отримувач: {client_name}", border="LTR", fill=True, new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(font_family, "", 10)
    pdf.set_x(pdf.l_margin)
    pdf.cell(pdf.epw, 8, f"  Контактний телефон: {phone}", border="LBR", fill=True, new_x="LMARGIN", new_y="NEXT")

    # Деталі замовлення
    pdf.ln(8)
    pdf.set_font(font_family, "B", 12)
    pdf.set_x(pdf.l_margin)
    pdf.cell(pdf.epw, 8, "Деталі вашого запиту та попередній розрахунок:", new_x="LMARGIN", new_y="NEXT")

    pdf.ln(2)
    pdf.set_font(font_family, "", 11)
    pdf.set_x(pdf.l_margin)
    pdf.multi_cell(pdf.epw, 8, f" {order_details}", border=1, new_x="LMARGIN", new_y="NEXT")

    # Актуальні позиції з бази CRM для довідки
    live_catalog = fetch_live_catalog()
    if live_catalog:
        pdf.ln(8)
        pdf.set_font(font_family, "B", 11)
        pdf.set_x(pdf.l_margin)
        pdf.cell(pdf.epw, 8, "Зафіксовані актуальні ціни на складі на момент звернення:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font(font_family, "", 9)
        for line in live_catalog.splitlines()[1:]:
            pdf.set_x(pdf.l_margin)
            pdf.multi_cell(pdf.epw, 6, line, new_x="LMARGIN", new_y="NEXT")

    # Умови оплати та доставки
    pdf.ln(8)
    pdf.set_font(font_family, "B", 11)
    pdf.set_x(pdf.l_margin)
    pdf.cell(pdf.epw, 8, "Умови співпраці та логістики:", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(font_family, "", 10)
    conditions = [
        "• Оплата: безготівковий розрахунок з ПДВ (ТОВ/ФГ), рахунок ФОП або післяплата.",
        "• Оптова знижка 5% діє автоматично при замовленні від 100 000 грн.",
        "• Доставка Новою Поштою безкоштовно від 50 000 грн; власним транспортом — від 5 т.",
        "• Персональний менеджер зв'яжеться з вами найближчим часом для виставлення рахунку.",
    ]
    for cond in conditions:
        pdf.set_x(pdf.l_margin)
        pdf.multi_cell(pdf.epw, 6, cond, new_x="LMARGIN", new_y="NEXT")

    pdf_bytes = bytes(pdf.output())
    buffer = io.BytesIO(pdf_bytes)
    buffer.name = f"KP_AgroPostach_{doc_number}.pdf"
    return buffer


# --- БЛОК УНІВЕРСАЛЬНОГО ПАРСЕРА ЦІН ДЛЯ CRM ---

def _clean_price(raw_value):
    if raw_value is None:
        return None
    text = str(raw_value).replace("\xa0", " ").replace(" ", "").replace(",", ".")
    match = re.search(r"(\d+(?:\.\d{1,2})?)", text)
    if not match:
        return None
    try:
        val = Decimal(match.group(1))
        return val if val > 0 else None
    except InvalidOperation:
        return None


class UniversalPriceScraper:
    """Багаторівневий парсер цін: HTTP/TLS -> BeautifulSoup CSS/JSON-LD/Meta -> Playwright JS."""

    def __init__(self, scraper_api_key=""):
        self.scraper_api_key = scraper_api_key
        self.headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "uk-UA,uk;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://www.google.com/",
        }

    def fetch_html(self, url, use_js=False):
        if use_js and sync_playwright is not None:
            with sync_playwright() as p:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                page = browser.new_page(extra_http_headers=self.headers)
                page.goto(url, wait_until="networkidle", timeout=30000)
                html = page.content()
                browser.close()
                return html

        if cffi_requests is not None:
            resp = cffi_requests.get(url, headers=self.headers, impersonate="chrome", timeout=20)
            if resp.status_code == 403 and self.scraper_api_key:
                proxy_url = f"http://api.scraperapi.com?api_key={self.scraper_api_key}&url={urllib.parse.quote(url)}"
                for attempt in range(2):
                    try:
                        resp = cffi_requests.get(proxy_url, timeout=60)
                        if resp.status_code == 200:
                            break
                    except Exception:
                        if attempt == 1:
                            raise
                        time.sleep(3)
            resp.raise_for_status()
            return resp.text

        req_headers = {
            **self.headers,
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        req = urllib.request.Request(url, headers=req_headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="ignore")

    def parse_html(self, html, css_selector=""):
        soup = BeautifulSoup(html, "html.parser")

        if css_selector:
            target = soup.select_one(css_selector.strip())
            if target:
                price = _clean_price(target.get_text(" ", strip=True))
                if price:
                    return price

        for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
            if not script.string:
                continue
            try:
                data = json.loads(script.string.strip())
                stack = [data]
                while stack:
                    node = stack.pop()
                    if isinstance(node, dict):
                        for key in ("price", "lowPrice"):
                            if key in node:
                                price = _clean_price(node[key])
                                if price:
                                    return price
                        stack.extend(node.values())
                    elif isinstance(node, list):
                        stack.extend(node)
            except json.JSONDecodeError:
                continue

        meta_price = (
            soup.find("meta", attrs={"property": "product:price:amount"})
            or soup.find(attrs={"itemprop": "price"})
            or soup.find(attrs={"data-price": True})
        )
        if meta_price:
            raw = (
                meta_price.get("content")
                or meta_price.get("data-price")
                or meta_price.get_text(strip=True)
            )
            price = _clean_price(raw)
            if price:
                return price

        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        visible_text = soup.get_text(" ", strip=True)
        match = re.search(r"(\d[\d\s\xa0]{1,10}(?:[.,]\d{1,2})?)\s*(?:грн|₴)", visible_text, flags=re.IGNORECASE)
        return _clean_price(match.group(1)) if match else None

    def get_price(self, url, css_selector=""):
        html = self.fetch_html(url, use_js=False)
        price = self.parse_html(html, css_selector)
        if price is None and sync_playwright is not None:
            try:
                js_html = self.fetch_html(url, use_js=True)
                price = self.parse_html(js_html, css_selector)
            except Exception as e:
                print(f"[Playwright fallback error]: {e}")
        return price


price_scraper = UniversalPriceScraper(scraper_api_key=SCRAPER_API_KEY)


def scrape_price_from_url(url, css_selector=""):
    return price_scraper.get_price(url, css_selector)


def run_price_sync():
    """Забирає посилання з Django CRM, парсить ціни та відправляє їх назад у CRM."""
    report = []
    try:
        req = urllib.request.Request(
            DJANGO_SYNC_URL,
            headers={"X-API-Key": CRM_API_KEY},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            targets = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return [f"⚠️ Не вдалося отримати список посилань із CRM: {e}"]

    if not targets:
        return ["ℹ️ У CRM поки немає товарів із заповненим посиланням для парсингу."]

    results_payload = []
    for item in targets:
        try:
            price = scrape_price_from_url(item["source_url"], item.get("css_selector", ""))
            if price:
                results_payload.append({"id": item["id"], "parsed_price": str(price)})
                report.append(f"✅ {item['name']}: *{price} грн*")
            else:
                report.append(f"⚠️ {item['name']}: ціну на сторінці не знайдено")
        except Exception as e:
            report.append(f"❌ {item['name']}: помилка ({e})")

    if results_payload:
        try:
            post_req = urllib.request.Request(
                DJANGO_SYNC_URL,
                data=json.dumps(results_payload).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-API-Key": CRM_API_KEY,
                },
                method="POST",
            )
            urllib.request.urlopen(post_req, timeout=15)
            user_chats.clear()
        except Exception as e:
            report.append(f"⚠️ Помилка збереження цін у CRM: {e}")

    return report


def background_price_worker():
    """Фоновий процес: оновлює ціни кожні 6 годин."""
    time.sleep(30)
    while True:
        print("[Парсер цін]: запуск планового оновлення...")
        logs = run_price_sync()
        for line in logs:
            print("[Парсер цін]:", line)
        time.sleep(6 * 3600)


# --- БЛОК РЕЗЕРВНОГО КОПІЮВАННЯ БАЗИ ДАНИХ CRM ---

def fetch_and_send_crm_backup(target_chat_id=ADMIN_ID):
    """Завантажує резервну копію db.sqlite3 із Django CRM та надсилає в Telegram."""
    req = urllib.request.Request(
        DJANGO_BACKUP_URL,
        headers={"X-API-Key": CRM_API_KEY},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            db_bytes = resp.read()
            leads_count = resp.headers.get("X-Leads-Count", "?")
            products_count = resp.headers.get("X-Products-Count", "?")

        now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        file_ts = datetime.now().strftime("%Y-%m-%d_%H-%M")
        filename = f"agro_crm_backup_{file_ts}.sqlite3"

        caption = (
            f"🗄 <b>Резервна копія БД AgroPostach CRM</b>\n"
            f"📅 Дата: {now_str}\n"
            f"📋 Заявок у базі: <b>{leads_count}</b>\n"
            f"📦 Товарів у каталозі: <b>{products_count}</b>"
        )

        db_stream = io.BytesIO(db_bytes)
        db_stream.name = filename
        bot.send_document(target_chat_id, db_stream, caption=caption, parse_mode="HTML")
        return True, "Бекап успішно виконано"
    except Exception as e:
        print(f"[Backup error]: {e}")
        return False, str(e)


def daily_backup_worker():
    """Фоновий процес: створює резервну копію бази CRM суворо раз на добу о 18:00 UTC (20:00 Київ)."""
    last_backup_date = None
    while True:
        now_utc = datetime.now(timezone.utc)
        today_str = now_utc.strftime("%Y-%m-%d")
        if now_utc.hour == 18 and last_backup_date != today_str:
            print("[Автобекап БД]: запуск планового вечірнього резервного копіювання...")
            ok, _ = fetch_and_send_crm_backup(ADMIN_ID)
            if ok:
                last_backup_date = today_str
        time.sleep(300)


# --- ОСНОВНА ЛОГІКА AI-КОНСУЛЬТАНТА ---

def fetch_live_products_list():
    """Повертає сирий список товарів із Django CRM."""
    try:
        req = urllib.request.Request(DJANGO_PRODUCTS_URL, method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        print(f"[Помилка завантаження товарів з CRM]: {e}")
    return []


def fetch_live_catalog():
    """Підтягує актуальні ціни та наявність із бази Django CRM у текстовому форматі."""
    products = fetch_live_products_list()
    if not products:
        return ""
    lines = ["АКТУАЛЬНИЙ ПРАЙС-ЛИСТ ІЗ БАЗИ ДАНИХ CRM (ПРІОРИТЕТНИЙ):"]
    for item in products:
        price = float(item.get("price", 0))
        price_str = f"{price:,.2f}".replace(",", " ").replace(".00", "")
        unit = item.get("unit", "од.")
        norm = item.get("norm_per_ha")
        norm_text = f", норма витрати: {norm} {unit}/га" if norm else ""
        lines.append(
            f"- {item.get('name')}: {price_str} грн за 1 {unit}{norm_text} (в наявності)"
        )
    return "\n".join(lines)


def find_crm_product_by_keyword(keyword):
    """Знаходить товар у каталозі CRM за ключовим словом для рекомендації після CV-сканування."""
    products = fetch_live_products_list()
    for item in products:
        if keyword.lower() in item.get("name", "").lower():
            price = float(item.get("price", 0))
            price_str = f"{price:,.2f}".replace(",", " ").replace(".00", "")
            unit = item.get("unit", "од.")
            return f"{item.get('name')} — *{price_str} грн/{unit}* (в наявності)"
    return None


def build_system_prompt():
    live_prices = fetch_live_catalog()
    dynamic_block = (
        f"\n\n{live_prices}\n(Якщо ціна в блоці вище відрізняється від загальної бази знань, використовуй САМЕ ціну з бази даних CRM!)"
        if live_prices
        else ""
    )

    return f"""
Ти — досвідчений менеджер-консультант аграрної компанії «АгроПостач Плюс».
Твоє завдання — консультувати фермерів та агропідприємців, допомагати з розрахунком обсягів на гектар і збирати заявки.

ПРАВИЛА РОБОТИ:
1. Відповідай виключно на основі БАЗИ ЗНАНЬ та АКТУАЛЬНОГО ПРАЙС-ЛИСТА нижче. Не вигадуй товари, ціни чи знижки, яких немає в базі. Якщо чогось немає — скажи, що уточниш у головного агронома.
2. Спілкуйся впевнено, по-діловому, з повагою до праці аграріїв, українською мовою. Не пиши занадто довгих простирадл тексту (оптимально 3–6 речень).
3. Завжди допомагай порахувати потрібну кількість посівних одиниць, тонн чи каністр під площу клієнта (у гектарах) та орієнтовну вартість.
4. М'яко веди діалог до цільової дії: запропонуй сформувати офіційну PDF-пропозицію та зафіксувати ціну. Для цього попроси ім'я та номер телефону клієнта.
5. ВАЖЛИВО (ПРАВИЛО ПОВНОЇ ЗАЯВКИ): Генеруй службовий тег [LEAD: ...] ТІЛЬКИ ТОДІ, коли в історії діалогу вже відомі ВСІ 4 параметри:
   а) конкретний товар із прайсу;
   б) площа (в га) або кількість одиниць із розрахованою тобою вартістю;
   в) ім'я клієнта;
   г) номер телефону клієнта.
   Якщо клієнт дав ім'я та телефон ДО того, як назвав товар і площу — НЕ додавай тег [LEAD: ...]! Подякуй за контакти, запам'ятай їх і попроси вказати культуру та площу, щоб сформувати PDF із розрахунком.
   Коли всі 4 параметри зібрано, у самому кінці повідомлення з нового рядка додай тег суворо у форматі:
   [LEAD: Ім'я | Телефон | Товар, кількість, площа в га та розрахована сума]
{dynamic_block}

ЗАГАЛЬНА БАЗА ЗНАНЬ КОМПАНІЇ (УМОВИ ДОСТАВКИ ТА ЗНИЖКИ):
{STATIC_KNOWLEDGE_BASE}
"""


bot = telebot.TeleBot(TELEGRAM_TOKEN)
ai_client = genai.Client(api_key=GEMINI_API_KEY)

AVAILABLE_MODELS = [
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
]
user_chats = {}
awaiting_weather_city = set()
pending_geo_choices = {}


def setup_bot_commands():
    """Реєструє постійну кнопку «Меню» з підказками команд у клієнті Telegram."""
    commands = [
        BotCommand("start", "🚀 Головне меню та AI-агроном"),
        BotCommand("demo_scan", "🔬 Демо AI-сканера хвороб та листя (ONNX)"),
        BotCommand("weather", "🌦 Агро-погода та вікно обприскування"),
        BotCommand("sys_metrics", "⚡ Метрики заліза (RAM та швидкість моделі)"),
        BotCommand("help", "ℹ️ Довідка по всіх командах і можливостях"),
        BotCommand("reset", "🔄 Очистити історію діалогу"),
    ]
    try:
        bot.set_my_commands(commands)
    except Exception as e:
        print(f"[Помилка реєстрації меню команд]: {e}")


def get_main_inline_keyboard():
    """Клавіатура швидких дій під привітанням."""
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton("🔬 Тест Edge CV сканера (PlantVillage)", callback_data="open_demo_scan"),
        InlineKeyboardButton("🌦 Агро-погода та вікно обприскування", callback_data="open_weather_menu"),
        InlineKeyboardButton("⚡ Телеметрія сервера (RAM / Latency)", callback_data="show_sys_metrics"),
        InlineKeyboardButton("📋 Актуальний прайс із Django CRM", callback_data="show_live_price"),
    )
    return kb


def get_demo_samples_keyboard():
    """Кнопки вибору контрольного зразка для тестування нейромережі."""
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton("🌿 Зразок 1: Здоровий листок кукурудзи", callback_data="demo_sample_healthy"),
        InlineKeyboardButton("🍂 Зразок 2: Кукурудза (бура іржа / хлороз)", callback_data="demo_sample_rust"),
        InlineKeyboardButton("🌾 Зразок 3: Некротичне ураження / плямистість", callback_data="demo_sample_grain"),
        InlineKeyboardButton("🏠 Головне меню", callback_data="go_main_menu"),
    )
    return kb


def get_weather_keyboard():
    """Кнопка повернення в головне меню."""
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(InlineKeyboardButton("🏠 Головне меню", callback_data="go_main_menu"))
    return kb


def get_geo_candidates_keyboard(candidates):
    """Формує кнопки вибору області/району, якщо в Україні кілька сіл з однаковою назвою."""
    kb = InlineKeyboardMarkup(row_width=1)
    for idx, item in enumerate(candidates):
        kb.add(InlineKeyboardButton(item["btn_label"], callback_data=f"geo_pick_{idx}"))
    kb.add(InlineKeyboardButton("🏠 Головне меню", callback_data="go_main_menu"))
    return kb


def get_post_cv_keyboard(search_keyword):
    """Кнопки швидкої дії після аналізу фотографії нейромережею."""
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton(
            f"🛒 Розрахувати замовлення ({search_keyword})",
            callback_data=f"order_cv_{search_keyword}",
        ),
        InlineKeyboardButton("🔬 Перевірити інший зразок", callback_data="open_demo_scan"),
        InlineKeyboardButton("🏠 Головне меню", callback_data="go_main_menu"),
    )
    return kb


def get_post_weather_keyboard():
    """Кнопки навігації після перегляду метеопрогнозу."""
    kb = InlineKeyboardMarkup(row_width=1)
    kb.add(
        InlineKeyboardButton("🔄 Перевірити інший населений пункт", callback_data="open_weather_menu"),
        InlineKeyboardButton("🏠 Головне меню", callback_data="go_main_menu"),
    )
    return kb


def format_cv_report(scan_result, header_label="🔬 Результат Edge CV аналізу (ONNX Runtime)"):
    """Форматує звіт нейромережі з прив'язкою до каталогу Django CRM."""
    crm_item = find_crm_product_by_keyword(scan_result["search_keyword"])
    crm_line = f"\n🛒 *У наявності в CRM:* {crm_item}" if crm_item else ""

    return (
        f"*{header_label}*\n\n"
        f"📌 *Виявлений стан:* {scan_result['title']}\n"
        f"🎯 *Впевненість моделі:* `{scan_result['confidence']}%`\n"
        f"🩺 *Висновок:* {scan_result['diagnosis']}\n\n"
        f"💡 *Рекомендація:* {scan_result['recommendation']}"
        f"{crm_line}\n\n"
        f"⚙️ *Edge-телеметрія:* інференс за `{scan_result['latency_ms']} мс` | RAM процесу: `{scan_result['ram_mb']} МБ`"
    )


def build_sys_metrics_text():
    """Формує технічний звіт про оптимізацію ресурсів сервера."""
    ram_mb = get_process_ram_mb()
    model_kb = round(os.path.getsize(MODEL_PATH) / 1024, 2) if os.path.exists(MODEL_PATH) else 0
    return (
        "⚡ *Системна телеметрія та Edge AI оптимізація*\n\n"
        f"• *Середовище:* Python {platform.python_version()} ({platform.system()})\n"
        f"• *Споживання RAM:* `{ram_mb} МБ` / 512 МБ (ліміт контейнера)\n"
        f"• *CV-рушій:* ONNX Runtime (CPUExecutionProvider, 1 потік)\n"
        f"• *Розмір моделі:* `{model_kb} КБ` (`agro_edge_cv_v2.onnx`)\n"
        f"• *Вхідний тензор:* RGB `224×224` → вектор 8 спектрально-текстурних ознак\n"
        f"• *Останній інференс:* `{edge_scanner.last_latency_ms} мс` (всього сканувань: `{edge_scanner.total_scans}`)"
    )


def get_user_chat(chat_id, model_name):
    if chat_id not in user_chats:
        user_chats[chat_id] = ai_client.chats.create(
            model=model_name,
            config=types.GenerateContentConfig(
                system_instruction=build_system_prompt(),
                temperature=0.3,
            ),
        )
    return user_chats[chat_id]


def send_with_fallback(chat_id, text):
    for model_name in AVAILABLE_MODELS:
        try:
            chat = get_user_chat(chat_id, model_name)
            return chat.send_message(text).text
        except Exception as e:
            print(f"[Пропускаємо {model_name}]: {e}")
            user_chats.pop(chat_id, None)
            continue
    raise Exception("Усі моделі зараз перевантажені")


def save_lead_to_csv(user_id, lead_data):
    file_exists = os.path.isfile(LEADS_PATH)
    with open(LEADS_PATH, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f, delimiter=";")
        if not file_exists:
            writer.writerow(
                ["Дата і час", "Telegram ID", "Деталі заявки (Ім'я | Телефон | Запит)"]
            )
        writer.writerow(
            [datetime.now().strftime("%Y-%m-%d %H:%M"), user_id, lead_data]
        )


def send_lead_to_crm(lead_info):
    """Відправляє заявку в Django CRM із 3 повторними спробами на випадок холодного старту сервера."""
    parts = [p.strip() for p in lead_info.split("|")]
    client_name = parts[0] if len(parts) > 0 and parts[0] else "Клієнт з Telegram"
    phone = parts[1] if len(parts) > 1 and parts[1] else "Не вказано"
    product = parts[2] if len(parts) > 2 and parts[2] else lead_info

    area_match = re.search(r"(\d+)\s*га", product, re.IGNORECASE)
    area_ha = int(area_match.group(1)) if area_match else 0

    payload = json.dumps({
        "client_name": f"{client_name} (TG)",
        "phone": phone,
        "product": product,
        "area_ha": area_ha,
    }).encode("utf-8")

    for attempt in range(3):
        try:
            req = urllib.request.Request(
                DJANGO_API_URL,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "X-API-Key": CRM_API_KEY,
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                if resp.status in (200, 201):
                    return True
        except Exception as e:
            print(f"[Спроба {attempt + 1}/3 відправки в Django CRM]: {e}")
            if attempt < 2:
                time.sleep(3)
    return False


# --- ОБРОБНИКИ КОМАНД ТА CALLBACK-КНОПОК ---

@bot.message_handler(commands=["sync"])
def manual_sync_command(message):
    if message.chat.id != ADMIN_ID:
        return
    bot.reply_to(message, "🔄 Запускаю парсинг цін із сайтів-донорів у CRM...")
    report = run_price_sync()
    bot.send_message(
        message.chat.id,
        "📊 *Звіт оновлення цін:*\n\n" + "\n".join(report),
        parse_mode="Markdown",
    )


@bot.message_handler(commands=["backup"])
def manual_backup_command(message):
    if message.chat.id != ADMIN_ID:
        return
    bot.reply_to(message, "⏳ Завантажую резервну копію бази даних із CRM...")
    ok, err = fetch_and_send_crm_backup(message.chat.id)
    if not ok:
        bot.send_message(message.chat.id, f"⚠️ Помилка створення бекапу: {err}")


@bot.message_handler(commands=["start", "reset"])
def send_welcome(message):
    user_chats.pop(message.chat.id, None)
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_message(
        message.chat.id,
        "Вітаю у *«АгроПостач Плюс»*! 🌾\n\n"
        "Я ваш AI-агроном та B2B-менеджер. Допоможу:\n"
        "• розрахувати норму насіння, добрив чи ЗЗР на вашу площу;\n"
        "• сформувати офіційну PDF-пропозицію із фіксацією ціни;\n"
        "• перевірити стан листя по фото через вбудований *Edge CV сканер*;\n"
        "• розрахувати *«Вікно обприскування»* для будь-якого міста чи села України.\n\n"
        "Оберіть дію кнопкою нижче або просто напишіть, яка культура чи площа вас цікавить:",
        parse_mode="Markdown",
        reply_markup=get_main_inline_keyboard(),
    )


@bot.message_handler(commands=["help"])
def send_help(message):
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    help_text = (
        "ℹ️ *Довідник команд «АгроПостач Плюс»*\n\n"
        "*Для фермерів та агрономів:*\n"
        "• Напишіть текстом (наприклад: _«Порахуй селітру на 80 га»_) — бот розрахує обсяг, знижку та сформує PDF-рахунок.\n"
        "• Надішліть *фотографію* листка чи зерна — нейромережа оцінить стан і підбере препарат із наявності.\n"
        "• Викличте /weather і введіть назву вашого міста чи села (або скиньте GPS зі смартфона) — прогноз вітру, вологості та вікон для обприскування.\n\n"
        "*Для рекрутерів та швидкого тестування:*\n"
        "• /demo\\_scan — запуск Edge CV сканера на реальних фото з датасету PlantVillage.\n"
        "• /sys\\_metrics — живі метрики оптимізації (RAM контейнера, час інференсу ONNX).\n"
        "• /reset — почати діалог спочатку."
    )
    bot.send_message(
        message.chat.id,
        help_text,
        parse_mode="Markdown",
        reply_markup=get_main_inline_keyboard(),
    )


@bot.message_handler(commands=["demo_scan"])
def send_demo_scan_menu(message):
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_message(
        message.chat.id,
        "🔬 *Демо-стенд Edge CV Агро-Сканера (`ONNX Runtime`)*\n\n"
        "Оберіть один із трьох контрольних зразків із наукового датасету **PlantVillage** — "
        "нейромережа виконає локальний інференс і підтягне рекомендований товар із Django CRM:",
        parse_mode="Markdown",
        reply_markup=get_demo_samples_keyboard(),
    )


@bot.message_handler(commands=["weather"])
def send_weather_prompt(message):
    awaiting_weather_city.add(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_message(
        message.chat.id,
        "🌦 *Агро-метеоаналіз «Вікно обприскування»*\n\n"
        "✍️ *Напишіть назву вашого міста, селища чи села* в Україні "
        "(можна з областю, наприклад: `Березівка` або `Березівка Полтавська`), "
        "надішліть *геопозицію* зі смартфона (📎 → *Геопозиція*) "
        "або вставте координати поля з Google Maps:",
        parse_mode="Markdown",
        reply_markup=get_weather_keyboard(),
    )


@bot.message_handler(commands=["sys_metrics"])
def send_sys_metrics(message):
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_message(
        message.chat.id,
        build_sys_metrics_text(),
        parse_mode="Markdown",
        reply_markup=get_main_inline_keyboard(),
    )


@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    bot.answer_callback_query(call.id)
    chat_id = call.message.chat.id

    if call.data == "go_main_menu":
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        send_welcome(call.message)

    elif call.data == "open_demo_scan":
        send_demo_scan_menu(call.message)

    elif call.data == "open_weather_menu":
        send_weather_prompt(call.message)

    elif call.data.startswith("geo_pick_"):
        idx_str = call.data.replace("geo_pick_", "")
        candidates = pending_geo_choices.get(chat_id, [])
        if not idx_str.isdigit() or int(idx_str) >= len(candidates):
            bot.send_message(
                chat_id,
                "⚠️ Список локацій застарів. Натисніть /weather і введіть назву ще раз.",
                reply_markup=get_weather_keyboard(),
            )
            return

        chosen = candidates[int(idx_str)]
        pending_geo_choices.pop(chat_id, None)
        awaiting_weather_city.discard(chat_id)
        bot.send_chat_action(chat_id, "typing")
        try:
            report = fetch_spraying_forecast(chosen["lat"], chosen["lon"], chosen["name"])
            bot.send_message(
                chat_id,
                report,
                parse_mode="Markdown",
                reply_markup=get_post_weather_keyboard(),
            )
        except Exception as e:
            bot.send_message(chat_id, f"⚠️ Не вдалося отримати прогноз для {chosen['name']}: {e}")

    elif call.data == "show_sys_metrics":
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        bot.send_message(
            chat_id,
            build_sys_metrics_text(),
            parse_mode="Markdown",
            reply_markup=get_main_inline_keyboard(),
        )

    elif call.data == "show_live_price":
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        catalog = fetch_live_catalog()
        text = catalog if catalog else "⚠️ Не вдалося завантажити прайс із CRM. Спробуйте за хвилину."
        bot.send_message(chat_id, text, reply_markup=get_main_inline_keyboard())

    elif call.data.startswith("demo_sample_"):
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        sample_type = call.data.replace("demo_sample_", "")
        bot.send_chat_action(chat_id, "upload_photo")
        img_bytes, label = generate_demo_sample(sample_type)
        result = edge_scanner.analyze_image(img_bytes)
        caption = format_cv_report(result, header_label=label)

        photo_stream = io.BytesIO(img_bytes)
        photo_stream.name = f"sample_{sample_type}.jpg"
        bot.send_photo(
            chat_id,
            photo_stream,
            caption=caption,
            parse_mode="Markdown",
            reply_markup=get_post_cv_keyboard(result["search_keyword"]),
        )

    elif call.data.startswith("order_cv_"):
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        keyword = call.data.replace("order_cv_", "")
        bot.send_chat_action(chat_id, "typing")
        prompt_text = (
            f"Мене зацікавив рекомендований препарат «{keyword}» після діагностики листя. "
            f"Підкажи актуальну ціну, норму витрати на гектар і запитай, на яку площу мені порахувати замовлення."
        )
        try:
            reply_text = send_with_fallback(chat_id, prompt_text)
            bot.send_message(chat_id, reply_text)
        except Exception:
            bot.send_message(
                chat_id,
                f"Напишіть, на скільки гектарів потрібно розрахувати «{keyword}», і я підготую комерційну пропозицію!",
            )


@bot.message_handler(content_types=["location"])
def handle_user_location(message):
    """Приймає геолокацію поля від користувача та розраховує вікна обприскування."""
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_chat_action(message.chat.id, "typing")
    try:
        lat = message.location.latitude
        lon = message.location.longitude
        report = fetch_spraying_forecast(lat, lon, location_label="Ваше поле (GPS)")
        bot.reply_to(
            message,
            report,
            parse_mode="Markdown",
            reply_markup=get_post_weather_keyboard(),
        )
    except Exception as e:
        print(f"[Помилка прогнозу погоди]: {e}")
        bot.reply_to(
            message,
            "⚠️ Не вдалося завантажити прогноз погоди для цих координат. Спробуйте ще раз або викличте /weather.",
        )


@bot.message_handler(content_types=["photo"])
def handle_user_photo(message):
    """Приймає реальне фото від користувача, стискає в пам'яті та аналізує ONNX-моделлю."""
    awaiting_weather_city.discard(message.chat.id)
    pending_geo_choices.pop(message.chat.id, None)
    bot.send_chat_action(message.chat.id, "typing")
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        downloaded_bytes = bot.download_file(file_info.file_path)
        result = edge_scanner.analyze_image(downloaded_bytes)
        report = format_cv_report(result)
        bot.reply_to(
            message,
            report,
            parse_mode="Markdown",
            reply_markup=get_post_cv_keyboard(result["search_keyword"]),
        )
    except Exception as e:
        print(f"[Помилка обробки фото]: {e}")
        bot.reply_to(
            message,
            "⚠️ Не вдалося обробити зображення. Спробуйте надіслати інше фото або запустіть /demo_scan.",
        )


@bot.message_handler(func=lambda message: True)
def handle_message(message):
    chat_id = message.chat.id
    user_text = (message.text or "").strip()

    # Якщо користувач натиснув /weather і ввів назву населеного пункту або координати
    if chat_id in awaiting_weather_city:
        bot.send_chat_action(chat_id, "typing")
        candidates = geocode_settlement(user_text)
        if not candidates:
            bot.reply_to(
                message,
                f"🔍 Не вдалося знайти «{user_text}» на карті України.\n"
                "Спробуйте вказати назву разом з областю або вставте координати поля з Google Maps:",
                parse_mode="Markdown",
                reply_markup=get_weather_keyboard(),
            )
            return

        # Якщо знайдено кілька населених пунктів з однаковою назвою — пропонуємо уточнити область кнопкою
        if len(candidates) > 1:
            pending_geo_choices[chat_id] = candidates
            bot.reply_to(
                message,
                f"🔍 Знайдено *{len(candidates)}* населених пункти за запитом «{user_text}».\n"
                "Оберіть потрібну область кнопкою нижче:",
                parse_mode="Markdown",
                reply_markup=get_geo_candidates_keyboard(candidates),
            )
            return

        # Якщо збіг один — одразу будуємо метеозвіт
        chosen = candidates[0]
        awaiting_weather_city.discard(chat_id)
        pending_geo_choices.pop(chat_id, None)
        try:
            report = fetch_spraying_forecast(chosen["lat"], chosen["lon"], chosen["name"])
            bot.reply_to(
                message,
                report,
                parse_mode="Markdown",
                reply_markup=get_post_weather_keyboard(),
            )
        except Exception as e:
            bot.reply_to(message, f"⚠️ Не вдалося отримати прогноз для {chosen['name']}: {e}")
        return

    bot.send_chat_action(chat_id, "typing")
    try:
        reply_text = send_with_fallback(chat_id, user_text)

        if "[LEAD:" in reply_text:
            parts = reply_text.split("[LEAD:")
            clean_reply = parts[0].strip()
            lead_info = parts[1].replace("]", "").strip()

            save_lead_to_csv(chat_id, lead_info)
            saved_to_crm = send_lead_to_crm(lead_info)
            bot.reply_to(message, clean_reply)

            pdf_status = "❌ Помилка формування PDF"
            try:
                bot.send_chat_action(chat_id, "upload_document")
                pdf_file = generate_commercial_pdf(lead_info)
                bot.send_document(
                    chat_id,
                    pdf_file,
                    caption="📄 Ваша персональна комерційна пропозиція з актуальними цінами!",
                )
                pdf_status = "✅ PDF відправлено"
            except Exception as pdf_err:
                pdf_status = f"⚠️ Помилка PDF: {pdf_err}"
                print(f"[Помилка генерації PDF]: {pdf_err}")

            username = f"@{message.from_user.username}" if message.from_user.username else "не вказано"
            crm_status = "✅ Збережено" if saved_to_crm else "⚠️ Сервер офлайн"
            now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
            admin_lines = [
                f"🔥 *Нова заявка з Telegram-бота ({pdf_status})!*",
                "",
                f"📋 *Деталі:* {lead_info}",
                f"👤 *Telegram клієнта:* {username} (ID: {chat_id})",
                f"🗄 *База CRM:* {crm_status}",
                f"🕒 *Час:* {now_str}",
            ]
            try:
                bot.send_message(
                    ADMIN_ID,
                    "\n".join(admin_lines),
                    parse_mode="Markdown",
                )
            except Exception as admin_err:
                print(f"[Помилка відправки адміну]: {admin_err}")
        else:
            bot.reply_to(message, reply_text)

    except Exception:
        bot.reply_to(
            message,
            "Зараз спостерігається високе навантаження на лінію. Напишіть, будь ласка, ще раз через 10 секунд!",
        )


class HealthCheckHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"Agro AI Bot is running!")


def run_web_server():
    port = int(os.environ.get("PORT", 10000))
    server = HTTPServer(("0.0.0.0", port), HealthCheckHandler)
    server.serve_forever()


if __name__ == "__main__":
    ensure_cyrillic_fonts()
    setup_bot_commands()
    threading.Thread(target=run_web_server, daemon=True).start()
    threading.Thread(target=background_price_worker, daemon=True).start()
    threading.Thread(target=daily_backup_worker, daemon=True).start()
    print("Агро-агент запущений на сервері...")
    bot.infinity_polling()
