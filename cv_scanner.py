import io
import os
import re
import time
import urllib.parse
import urllib.request
import numpy as np
import onnx
from onnx import TensorProto, helper
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageFilter
import psutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "agro_edge_cv_v2.onnx")
SAMPLES_DIR = os.path.join(BASE_DIR, "samples")

# Реальні знімки з відкритого агро-датасету PlantVillage (завантаження без лімітів GitHub API)
PLANTVILLAGE_SOURCES = {
    "healthy": {
        "folder": "Corn_(maize)___healthy",
        "cache_name": "pv_corn_healthy.jpg",
        "label": "PlantVillage Dataset: Здоровий листок кукурудзи",
    },
    "rust": {
        "folder": "Corn_(maize)___Common_rust_",
        "cache_name": "pv_corn_rust.jpg",
        "label": "PlantVillage Dataset: Кукурудза (бура іржа / хлороз)",
    },
    "grain": {
        "folder": "Corn_(maize)___Northern_Leaf_Blight",
        "cache_name": "pv_corn_blight.jpg",
        "label": "PlantVillage Dataset: Некротичне ураження / плямистість",
    },
}

CLASSES = [
    {
        "id": 0,
        "code": "healthy_crop",
        "title": "Здорова рослина / кондиційне насіння",
        "diagnosis": "Ознак грибкових уражень, хлорозу чи некрозу не виявлено. Листова пластина в нормі.",
        "recommendation": "Для підтримки потенціалу врожайності рекомендуємо планове підживлення: Аміачна селітра (N 34,4%).",
        "search_keyword": "Аміачна селітра",
    },
    {
        "id": 1,
        "code": "leaf_rust_deficiency",
        "title": "Іржа листя / хлороз (грибковий стрес або дефіцит живлення)",
        "diagnosis": "Виявлено характерні руді пустули іржі та пожовтіння тканин — ознака ураження патогеном або дефіциту азоту.",
        "recommendation": "Рекомендовано підживлення азотом (Аміачна селітра) та контроль бур'янів-конкурентів на ділянці.",
        "search_keyword": "Аміачна селітра",
    },
    {
        "id": 2,
        "code": "weeds_or_grain_damage",
        "title": "Некроз / забур'яненість або пошкодження тканин",
        "diagnosis": "Зафіксовано високу частку потемнілих/некротичних ділянок або сторонніх включень.",
        "recommendation": "Для очищення площ перед посівом рекомендуємо гербіцид «Гліфовіт Екстра», а для посіву — стійкі гібриди ДКС 3939 / LG 59580.",
        "search_keyword": "Гліфовіт",
    },
]


def get_process_ram_mb():
    """Повертає поточне споживання оперативної пам'яті процесом у МБ."""
    process = psutil.Process(os.getpid())
    return round(process.memory_info().rss / (1024 * 1024), 1)


def build_edge_onnx_model(model_path=MODEL_PATH):
    """Створює та зберігає компактну нейромережу у форматі ONNX, відкалібровану під реальні фото листя."""
    if os.path.exists(model_path):
        return

    w1_data = np.array(
        [
            [-1.8,  2.2,  0.4],  # R (червоний канал: високий при іржі/пожовтінні)
            [ 3.2, -0.6, -1.6],  # G (зелений канал: домінує у здорової рослини)
            [-1.4, -1.5,  1.2],  # B (синій канал)
            [ 4.5, -2.2, -2.0],  # Greenness index (2G - R - B)
            [-2.4,  3.8, -0.6],  # Rust/Yellow index (R + G - 2B)
            [-1.2, -0.4,  3.6],  # Necrotic/Dark ratio (темні плями некрозу / пошкоджень)
            [-1.0,  2.4,  1.5],  # Texture variance (пустули іржі та контрастні плями)
            [ 1.0,  0.4, -1.8],  # Brightness balance
        ],
        dtype=np.float32,
    )
    b1_data = np.array([-0.8, -0.7, -0.5], dtype=np.float32)

    X = helper.make_tensor_value_info("input_features", TensorProto.FLOAT, [1, 8])
    Y = helper.make_tensor_value_info("class_probs", TensorProto.FLOAT, [1, 3])

    W1 = helper.make_tensor("W1", TensorProto.FLOAT, [8, 3], w1_data.flatten().tolist())
    B1 = helper.make_tensor("B1", TensorProto.FLOAT, [3], b1_data.tolist())

    matmul_node = helper.make_node("MatMul", ["input_features", "W1"], ["logits_raw"])
    add_node = helper.make_node("Add", ["logits_raw", "B1"], ["logits"])
    softmax_node = helper.make_node("Softmax", ["logits"], ["class_probs"], axis=1)

    graph = helper.make_graph(
        [matmul_node, add_node, softmax_node],
        "AgroEdgeCVNetV2",
        [X],
        [Y],
        [W1, B1],
    )
    model = helper.make_model(
        graph,
        producer_name="AgroPostachEdgeAI",
        opset_imports=[helper.make_opsetid("", 13)],
    )
    onnx.checker.check_model(model)
    onnx.save(model, model_path)


class AgroEdgeCVScanner:
    """Легкий Edge CV сканер на базі ONNX Runtime для роботи в умовах жорстких лімітів RAM."""

    def __init__(self, model_path=MODEL_PATH):
        build_edge_onnx_model(model_path)
        sess_options = ort.SessionOptions()
        sess_options.intra_op_num_threads = 1
        sess_options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(
            model_path,
            sess_options=sess_options,
            providers=["CPUExecutionProvider"],
        )
        self.input_name = self.session.get_inputs()[0].name
        self.total_scans = 0
        self.last_latency_ms = 0.0

    def _extract_features(self, image_bytes):
        """Стискає зображення до 224x224 у пам'яті та виділяє центральну зону листка для аналізу."""
        with Image.open(io.BytesIO(image_bytes)) as img:
            img_rgb = img.convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
            arr = np.asarray(img_rgb, dtype=np.float32) / 255.0

        center = arr[32:192, 32:192, :]
        r = center[:, :, 0]
        g = center[:, :, 1]
        b = center[:, :, 2]

        mean_r = float(np.mean(r))
        mean_g = float(np.mean(g))
        mean_b = float(np.mean(b))

        green_idx = float(np.mean(2.0 * g - r - b))
        yellow_idx = float(np.mean(r + g - 2.0 * b))
        dark_ratio = float(np.mean((r < 0.32) & (g < 0.30) & (b < 0.28)))
        texture_var = float(np.std(r - g) * 4.0)
        brightness = float(np.mean(center))

        features = np.array(
            [[mean_r, mean_g, mean_b, green_idx, yellow_idx, dark_ratio, texture_var, brightness]],
            dtype=np.float32,
        )
        return features

    def analyze_image(self, image_bytes):
        """Виконує інференс ONNX-моделі та повертає діагноз, впевненість і метрики заліза."""
        start_ts = time.perf_counter()
        features = self._extract_features(image_bytes)
        outputs = self.session.run(None, {self.input_name: features})
        probs = outputs[0][0]
        latency_ms = round((time.perf_counter() - start_ts) * 1000, 2)

        self.total_scans += 1
        self.last_latency_ms = latency_ms

        best_idx = int(np.argmax(probs))
        confidence = round(float(probs[best_idx]) * 100, 1)
        matched = CLASSES[best_idx]

        return {
            "class_code": matched["code"],
            "title": matched["title"],
            "diagnosis": matched["diagnosis"],
            "recommendation": matched["recommendation"],
            "search_keyword": matched["search_keyword"],
            "confidence": confidence,
            "latency_ms": latency_ms,
            "ram_mb": get_process_ram_mb(),
        }


def _fetch_real_plantvillage_photo(sample_type):
    """Завантажує реальне фото з PlantVillage через звичайну вебсторінку GitHub (без API-лімітів) і кешує в samples/."""
    cfg = PLANTVILLAGE_SOURCES.get(sample_type)
    if not cfg:
        return None, None

    os.makedirs(SAMPLES_DIR, exist_ok=True)
    cache_path = os.path.join(SAMPLES_DIR, cfg["cache_name"])

    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 1024:
        with open(cache_path, "rb") as f:
            return f.read(), cfg["label"]

    folder_encoded = urllib.parse.quote(cfg["folder"])
    tree_url = f"https://github.com/spMohanty/PlantVillage-Dataset/tree/master/raw/color/{folder_encoded}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }

    req = urllib.request.Request(tree_url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="ignore")

    # Витягуємо назву першого JPG-файлу зі сторінки папки GitHub
    matches = re.findall(
        rf"raw/color/{re.escape(cfg['folder'])}/([^\"'<>]+\.(?:jpg|jpeg|JPG|JPEG))",
        html,
    )
    if not matches:
        return None, None

    filename = urllib.parse.unquote(matches[0])
    filename_encoded = urllib.parse.quote(filename)
    raw_url = f"https://raw.githubusercontent.com/spMohanty/PlantVillage-Dataset/master/raw/color/{folder_encoded}/{filename_encoded}"

    img_req = urllib.request.Request(raw_url, headers=headers)
    with urllib.request.urlopen(img_req, timeout=15) as img_resp:
        img_bytes = img_resp.read()

    if len(img_bytes) > 1024:
        with open(cache_path, "wb") as out_f:
            out_f.write(img_bytes)
        return img_bytes, cfg["label"]

    return None, None


def _generate_fallback_sample(sample_type="rust"):
    """Резервний генератор зображення на випадок відсутності зв'язку з мережею."""
    rng = np.random.default_rng(42)
    img = Image.new("RGB", (320, 320), (235, 240, 232))
    draw = ImageDraw.Draw(img)

    if sample_type == "healthy":
        draw.ellipse([45, 30, 275, 290], fill=(38, 138, 56), outline=(25, 100, 38), width=4)
        label = "DEMO (Fallback): Здоровий листок кукурудзи"
    elif sample_type == "rust":
        draw.ellipse([45, 30, 275, 290], fill=(195, 175, 48), outline=(145, 115, 30), width=4)
        for _ in range(38):
            cx = int(rng.integers(75, 245))
            cy = int(rng.integers(60, 260))
            r = int(rng.integers(5, 13))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(148, 68, 24))
        label = "DEMO (Fallback): Листок з іржею"
    else:
        img = Image.new("RGB", (320, 320), (58, 52, 48))
        draw = ImageDraw.Draw(img)
        for _ in range(55):
            cx = int(rng.integers(30, 290))
            cy = int(rng.integers(30, 290))
            is_damaged = rng.random() < 0.45
            color = (42, 34, 32) if is_damaged else (196, 160, 74)
            draw.ellipse([cx - 14, cy - 9, cx + 14, cy + 9], fill=color, outline=(28, 22, 20))
        label = "DEMO (Fallback): Зимовий аналіз зерна (пошкодження)"

    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue(), label


def generate_demo_sample(sample_type="rust"):
    """Повертає реальне фото культури з PlantVillage-Dataset (із кешуванням) або резервний зразок."""
    try:
        img_bytes, label = _fetch_real_plantvillage_photo(sample_type)
        if img_bytes:
            return img_bytes, label
    except Exception as e:
        print(f"[PlantVillage fetch fallback]: {e}")

    return _generate_fallback_sample(sample_type)


# Ініціалізуємо єдиний екземпляр сканера при старті модуля
edge_scanner = AgroEdgeCVScanner()
