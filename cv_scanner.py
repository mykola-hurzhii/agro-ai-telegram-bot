import io
import os
import time
import numpy as np
import onnx
from onnx import TensorProto, helper
import onnxruntime as ort
from PIL import Image, ImageDraw, ImageFilter
import psutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MODEL_PATH = os.path.join(BASE_DIR, "agro_edge_cv.onnx")

CLASSES = [
    {
        "id": 0,
        "code": "healthy_crop",
        "title": "Здорова рослина / кондиційне насіння",
        "diagnosis": "Ознак грибкових уражень, хлорозу чи плісняви не виявлено. Листова пластина / зернівка в нормі.",
        "recommendation": "Для підтримки потенціалу врожайності рекомендуємо планове підживлення: Аміачна селітра (N 34,4%).",
        "search_keyword": "Аміачна селітра",
    },
    {
        "id": 1,
        "code": "leaf_rust_deficiency",
        "title": "Хлороз / іржа листя (дефіцит живлення)",
        "diagnosis": "Виявлено пожовтіння та бурі плями на листовій поверхні — типова ознака дефіциту азоту або грибкового стресу.",
        "recommendation": "Рекомендовано позакореневе або прикореневе підживлення азотом (Аміачна селітра) та контроль бур'янів-конкурентів.",
        "search_keyword": "Аміачна селітра",
    },
    {
        "id": 2,
        "code": "weeds_or_grain_damage",
        "title": "Забур'яненість ділянки / пошкодження зерна",
        "diagnosis": "Зафіксовано високу частку сторонніх включень або потемніння/пошкодження оболонки зерна при зберіганні.",
        "recommendation": "Для очищення площ перед посівом рекомендуємо гербіцид «Гліфовіт Екстра», а для посіву — сертифіковане насіння ДКС 3939 / LG 59580.",
        "search_keyword": "Гліфовіт",
    },
]


def get_process_ram_mb():
    """Повертає поточне споживання оперативної пам'яті процесом у МБ."""
    process = psutil.Process(os.getpid())
    return round(process.memory_info().rss / (1024 * 1024), 1)


def build_edge_onnx_model(model_path=MODEL_PATH):
    """Створює та зберігає компактну MLP-нейромережу у форматі ONNX (8 ознак -> 3 класи)."""
    if os.path.exists(model_path):
        return

    # Матриця ваг (8 вхідних спектрально-текстурних ознак -> 3 класи стану)
    w1_data = np.array(
        [
            [-1.2,  1.8, -0.5],  # R (червоний канал)
            [ 2.4, -0.4, -1.5],  # G (зелений канал)
            [-1.1, -1.2,  2.1],  # B (синій / темний спектр)
            [ 3.1, -1.8, -1.2],  # Greenness index (2G - R - B)
            [-1.5,  3.2, -0.8],  # Yellow/Rust index (R + G - 2B)
            [-0.8,  0.5,  2.6],  # Dark/Damage ratio
            [-0.4,  1.4,  1.2],  # Texture variance (плямистість / неоднорідність)
            [ 1.2, -0.6, -0.9],  # Brightness balance
        ],
        dtype=np.float32,
    )
    b1_data = np.array([-0.6, -0.5, -0.4], dtype=np.float32)

    X = helper.make_tensor_value_info("input_features", TensorProto.FLOAT, [1, 8])
    Y = helper.make_tensor_value_info("class_probs", TensorProto.FLOAT, [1, 3])

    W1 = helper.make_tensor("W1", TensorProto.FLOAT, [8, 3], w1_data.flatten().tolist())
    B1 = helper.make_tensor("B1", TensorProto.FLOAT, [3], b1_data.tolist())

    matmul_node = helper.make_node("MatMul", ["input_features", "W1"], ["logits_raw"])
    add_node = helper.make_node("Add", ["logits_raw", "B1"], ["logits"])
    softmax_node = helper.make_node("Softmax", ["logits"], ["class_probs"], axis=1)

    graph = helper.make_graph(
        [matmul_node, add_node, softmax_node],
        "AgroEdgeCVNet",
        [X],
        [Y],
        [W1, B1],
    )
    model = helper.make_model(graph, producer_name="AgroPostachEdgeAI", opset_imports=[helper.make_opsetid("", 13)])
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
        """Стискає зображення до 224x224 у пам'яті та обчислює 8 спектрально-текстурних ознак."""
        with Image.open(io.BytesIO(image_bytes)) as img:
            img_rgb = img.convert("RGB").resize((224, 224), Image.Resampling.BILINEAR)
            arr = np.asarray(img_rgb, dtype=np.float32) / 255.0

        r = arr[:, :, 0]
        g = arr[:, :, 1]
        b = arr[:, :, 2]

        mean_r = float(np.mean(r))
        mean_g = float(np.mean(g))
        mean_b = float(np.mean(b))

        green_idx = float(np.mean(2.0 * g - r - b))
        yellow_idx = float(np.mean(r + g - 2.0 * b))
        dark_ratio = float(np.mean((r < 0.35) & (g < 0.35) & (b < 0.35)))
        texture_var = float(np.std(g - r) * 3.0)
        brightness = float(np.mean(arr))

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


def generate_demo_sample(sample_type="rust"):
    """Генерує реалістичний контрольний зразок (224x224 JPEG) для зимового тестування /demo_scan."""
    rng = np.random.default_rng(42)
    img = Image.new("RGB", (320, 320), (235, 240, 232))
    draw = ImageDraw.Draw(img)

    if sample_type == "healthy":
        # Здоровий насичено-зелений листок із прожилками
        draw.ellipse([45, 30, 275, 290], fill=(38, 138, 56), outline=(25, 100, 38), width=4)
        draw.line([160, 35, 160, 285], fill=(72, 175, 86), width=5)
        for y in range(70, 260, 35):
            draw.line([160, y, 85, y - 20], fill=(65, 165, 80), width=3)
            draw.line([160, y, 235, y - 20], fill=(65, 165, 80), width=3)
        label = "DEMO: Здоровий листок кукурудзи"

    elif sample_type == "rust":
        # Листок із хлорозом (жовтизна) та бурими плямами іржі
        draw.ellipse([45, 30, 275, 290], fill=(195, 175, 48), outline=(145, 115, 30), width=4)
        draw.line([160, 35, 160, 285], fill=(165, 140, 35), width=4)
        for _ in range(38):
            cx = int(rng.integers(75, 245))
            cy = int(rng.integers(60, 260))
            r = int(rng.integers(5, 13))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(148, 68, 24))
        label = "DEMO: Листок соняшнику (іржа / хлороз)"

    else:
        # Зимовий зразок: зерно в коморі з темними пошкодженнями / домішками
        img = Image.new("RGB", (320, 320), (58, 52, 48))
        draw = ImageDraw.Draw(img)
        for _ in range(55):
            cx = int(rng.integers(30, 290))
            cy = int(rng.integers(30, 290))
            is_damaged = rng.random() < 0.45
            color = (45, 38, 36) if is_damaged else (190, 155, 72)
            draw.ellipse([cx - 14, cy - 9, cx + 14, cy + 9], fill=color, outline=(30, 25, 22))
        label = "DEMO: Зимовий аналіз зерна (пошкодження)"

    img = img.filter(ImageFilter.SMOOTH)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue(), label


# Ініціалізуємо єдиний екземпляр сканера при старті модуля
edge_scanner = AgroEdgeCVScanner()
