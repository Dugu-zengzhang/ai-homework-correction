# -*- coding: utf-8 -*-
"""OCR 适配层（多引擎 + 图像增强 + 公式排版重建 + 可选视觉大模型）。

识别引擎优先级：
  0) 视觉大模型 OCR（可选，管理员在「DeepSeek 模型设置 → 视觉大模型 OCR」配置后启用）：
     手写体、复杂公式、中英文混排准确率最高；
  1) RapidOCR（默认 PP-OCRv6 medium 高精度模型，缺失时自动回退内置 small 模型）：
     中文/英文/公式混排识别；低清、低对比、模糊照片会自动做 CLAHE + 锐化增强二次识别，
     并按识别置信度择优；数学/理科会做符号规范化，并可选调用大模型校正公式（只校正、不解题）；
  2) Tesseract：RapidOCR 不可用或未识别到文字时的兜底（需内置或系统安装引擎 + chi_sim 语言包）。
都不可用时优雅降级为空文本，由用户在页面对识别结果手动录入/修正
（对应需求 T0304：识别结果支持手动编辑）。

tesseract.exe 定位优先级（无需把引擎加进 PATH）：
  1) 配置项 / 环境变量 TESSERACT_CMD
  2) 项目内置 tesseract/ 目录
  3) 系统 PATH（shutil.which）
  4) 常见安装目录（LOCALAPPDATA / Program Files / Program Files (x86)）
语言包目录 TESSDATA_PREFIX 优先级：
  1) 配置项 / 环境变量 TESSDATA_PREFIX
  2) 项目根目录下的 tessdata 文件夹（随项目自带，免全局安装）
"""
import base64
import os
import re
import shutil
import statistics
from pathlib import Path
from typing import Optional

import config

# 高精度 OCR 模型下载缓存目录（data/ocr_models 已被 .gitignore 忽略）
_OCR_MODELS_DIR = str(Path(__file__).resolve().parent / "data" / "ocr_models")

# 数学/理科：启用符号规范化、排版修复与 AI 公式校正
MATH_SUBJECTS = ("数学", "物理", "化学")


def clean_ocr_text(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _project_dir() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def resolve_tesseract_cmd() -> Optional[str]:
    """定位 tesseract.exe；找不到返回 None。

    优先级：配置 / 环境变量 > 项目内置 tesseract/ > 系统 PATH > 常见安装目录。
    配置项支持相对路径（基于项目根解析），便于分发后免配置。
    """
    settings = config.load_settings()
    # 1) 显式配置 / 环境变量（相对路径基于项目根解析）
    cmd = (settings.get("tesseract_cmd") or "").strip()
    if cmd:
        if not os.path.isabs(cmd):
            cmd = os.path.join(_project_dir(), cmd)
        if os.path.isfile(cmd):
            return cmd
    # 2) 项目内置引擎（tesseract/tesseract.exe，随项目分发，DLL/语言包成套，
    #    优先于 PATH，避免对方机器 PATH 里残缺/版本不兼容的 tesseract 干扰）
    bundled = os.path.join(_project_dir(), "tesseract", "tesseract.exe")
    if os.path.isfile(bundled):
        return bundled
    # 3) 系统 PATH
    found = shutil.which("tesseract")
    if found:
        return found
    # 4) 常见安装目录
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        os.path.join(local_app_data, "Programs", "Tesseract-OCR", "tesseract.exe")
        if local_app_data else "",
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                     "Tesseract-OCR", "tesseract.exe"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                     "Tesseract-OCR", "tesseract.exe"),
    ]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def resolve_tessdata_prefix() -> Optional[str]:
    """定位 tessdata 目录（必须指向 tessdata 文件夹本身）；找不到返回 None。

    配置项支持相对路径（基于项目根解析）。
    """
    settings = config.load_settings()
    prefix = (settings.get("tessdata_prefix") or "").strip()
    if prefix:
        if not os.path.isabs(prefix):
            prefix = os.path.join(_project_dir(), prefix)
        if os.path.isdir(prefix):
            return prefix
    # 项目根目录下的 tessdata 文件夹（随项目自带语言包）
    proj = os.path.join(_project_dir(), "tessdata")
    if os.path.isdir(proj):
        return proj
    return None


def _classify_ocr_error(exc: Exception) -> str:
    """把底层异常映射成可读、可执行的中文修复指引。"""
    name = type(exc).__name__.lower()
    msg = str(exc).lower()
    if "tesseractnotfound" in name or "is not installed" in msg or "not in your path" in msg:
        return ("未检测到 tesseract 引擎：请安装 Tesseract-OCR，或在「模型设置」中填写 "
                "tesseract_cmd 路径 / 设置环境变量 TESSERACT_CMD。")
    if "chi_sim" in msg or "failed loading language" in msg or "language" in msg:
        return ("缺少中文语言包 chi_sim.traineddata：请把它放入 tessdata 目录，"
                "或在「模型设置」中配置 tessdata_prefix 指向含该文件的文件夹。")
    return f"OCR 识别失败（{exc}），请手动录入题目内容。"


# ========================= RapidOCR =========================

_rapidocr_engines = {}
_rapidocr_unavailable = False


def _get_rapidocr(variant: Optional[str] = None):
    """懒加载 RapidOCR 引擎单例；未安装或模型缺失时返回 None。

    variant: None 按配置 ocr_model_size 选择；"medium" 高精度；"small" 轻量内置模型。
    高精度模型首次使用会自动下载到 data/ocr_models；下载/加载失败时自动回退轻量模型。
    """
    global _rapidocr_unavailable
    if variant is None:
        settings = config.load_settings()
        variant = str(settings.get("ocr_model_size") or "medium").strip().lower()
        if variant not in ("medium", "small"):
            variant = "medium"
    if variant in _rapidocr_engines:
        return _rapidocr_engines[variant]
    if _rapidocr_unavailable:
        return None
    try:
        from rapidocr import RapidOCR, ModelType  # type: ignore
    except Exception:  # noqa: BLE001 —— 引擎缺失/模型加载失败时返回 None 走兜底
        _rapidocr_unavailable = True
        return None

    engine = None
    if variant == "medium":
        try:
            os.makedirs(_OCR_MODELS_DIR, exist_ok=True)
            engine = RapidOCR(params={
                "Global.model_root_dir": _OCR_MODELS_DIR,
                "Global.log_level": "error",
                "Det.model_type": ModelType.MEDIUM,
                "Rec.model_type": ModelType.MEDIUM,
            })
        except Exception:  # noqa: BLE001 —— 无网络/下载失败则回退轻量模型
            engine = None
    if engine is None:
        try:
            engine = RapidOCR()
        except Exception:  # noqa: BLE001
            _rapidocr_unavailable = True
            return None
    _rapidocr_engines[variant] = engine
    return engine


def _merge_fraction_items(items: list) -> list:
    """把上下堆叠的「分子 / 分母」小框合并成一个分数项，避免选项排版错乱。"""
    items = [dict(it) for it in items]

    def refresh(it):
        it["w"] = max(it["x1"] - it["x0"], 1.0)
        it["h"] = max(it["y1"] - it["y0"], 1.0)
        it["yc"] = (it["y0"] + it["y1"]) / 2
        it["xc"] = (it["x0"] + it["x1"]) / 2

    for it in items:
        refresh(it)
    if not items:
        return []
    med_h = statistics.median([it["h"] for it in items])
    used = set()
    merged = []
    for li in sorted(range(len(items)), key=lambda k: items[k]["y0"]):
        if li in used:
            continue
        lo = items[li]
        best = None
        for ui, up in enumerate(items):
            if ui == li or ui in used:
                continue
            if up["y0"] >= lo["y0"]:
                continue
            # 纯括号噪声框不能当作分子
            if re.fullmatch(r"[()（）\[\]【】\s]+", up["text"]):
                continue
            # 分子应是单个 token（宽高比过大视为整行，避免把下一行误当分母）
            if up["w"] > 10.0 * up["h"]:
                continue
            gap = lo["y0"] - up["y1"]
            if gap < -0.25 * up["h"] or gap > 0.5 * med_h:
                continue
            ratio = lo["w"] / up["w"]
            if ratio > 0.75 or ratio < 0.12:
                continue
            overlap = min(lo["x1"], up["x1"]) - max(lo["x0"], up["x0"])
            if overlap < 0.5 * lo["w"]:
                continue
            if lo["h"] > 1.1 * up["h"]:
                continue
            if not (up["x0"] - 2 <= lo["xc"] <= up["x1"] + 2):
                continue
            score = overlap / lo["w"] - gap / max(med_h, 1.0)
            if best is None or score > best[0]:
                best = (score, ui)
        if best:
            ui = best[1]
            up = items[ui]
            new = dict(up)
            new["y0"] = min(up["y0"], lo["y0"])
            new["y1"] = max(up["y1"], lo["y1"])
            new["x0"] = min(up["x0"], lo["x0"])
            new["x1"] = max(up["x1"], lo["x1"])
            new["text"] = up["text"] + "/" + lo["text"]
            used.add(li)
            used.add(ui)
            refresh(new)
            merged.append(new)
    for k, it in enumerate(items):
        if k not in used:
            merged.append(it)
    return merged


def _boxes_to_text(boxes, txts) -> str:
    """把 RapidOCR 的检测框还原为可读文本。

    处理逻辑：
      1) 合并上下堆叠的分数（分子/分母）为 "分子/分母"；
      2) 按垂直中心把检测框归并成行，同一行内按 x 坐标排列；
      3) 丢弃与长文本重叠的纯括号噪声框；相邻框间距较大时补空格；
      4) 规范化选项标号（如 "A.1" → "A. 1"）。
    """
    items = []
    if boxes is None or not txts:
        return ""
    for box, txt in zip(boxes, txts):
        text = (txt or "").strip()
        if not text:
            continue
        try:
            xs = [float(p[0]) for p in box]
            ys = [float(p[1]) for p in box]
        except (TypeError, ValueError, IndexError):
            continue
        items.append({
            "x0": min(xs), "x1": max(xs),
            "y0": min(ys), "y1": max(ys),
            "text": text,
        })
    if not items:
        return ""

    items = _merge_fraction_items(items)
    for it in items:
        it["w"] = max(it["x1"] - it["x0"], 1.0)
        it["h"] = max(it["y1"] - it["y0"], 1.0)
        it["yc"] = (it["y0"] + it["y1"]) / 2
    med_h = statistics.median([it["h"] for it in items])

    rows = []
    for it in sorted(items, key=lambda i: (i["yc"], i["x0"])):
        placed = False
        for row in rows:
            if abs(it["yc"] - row["yc"]) <= max(0.55 * med_h, 0.25 * it["h"]):
                row["items"].append(it)
                row["yc"] = sum(x["yc"] for x in row["items"]) / len(row["items"])
                placed = True
                break
        if not placed:
            rows.append({"yc": it["yc"], "items": [it]})
    rows.sort(key=lambda r: r["yc"])

    out_lines = []
    for row in rows:
        its = sorted(row["items"], key=lambda i: i["x0"])
        # 丢弃与长文本重叠的纯括号噪声框（如整行末尾重复识别出的 "()"）
        kept = []
        for it in its:
            if re.fullmatch(r"[()（）\[\]【】\s]+", it["text"]):
                overlapped = any(
                    other is not it and other["w"] > it["w"]
                    and min(other["x1"], it["x1"]) - max(other["x0"], it["x0"]) > 0.2 * it["w"]
                    for other in its
                )
                if overlapped:
                    continue
            kept.append(it)
        parts = []
        prev = None
        for it in kept:
            if prev is not None:
                gap = it["x0"] - prev["x1"]
                if gap > 0.25 * med_h:
                    parts.append(" ")
            parts.append(it["text"])
            prev = it
        line = "".join(parts)
        line = re.sub(r"(?<![A-Za-z])([A-D])[.．、](?=\S)", r"\1. ", line)
        line = re.sub(r"(?<![A-Za-z])([A-D])(?!\s*[.．、])(?=\s*√)", r"\1. ", line)
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            out_lines.append(line)
    return "\n".join(out_lines)


def _load_pil_image(image_path: str):
    """读取图片并按 EXIF 自动纠正方向；失败返回 None。"""
    try:
        from PIL import Image, ImageOps  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    try:
        img = Image.open(image_path)
        try:
            img = ImageOps.exif_transpose(img)
        except Exception:  # noqa: BLE001
            pass
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        return img
    except Exception:  # noqa: BLE001
        return None


def _prepare_rapidocr_input(image_path: str):
    """小图自动放大 2 倍（保护公式上下标与小字），返回 PIL 图片；打不开时返回原路径。"""
    img = _load_pil_image(image_path)
    if img is None:
        return str(image_path)
    try:
        from PIL import Image  # type: ignore
        w, h = img.size
        longest = max(w, h)
        if 0 < longest < 1100:
            resample = getattr(Image, "LANCZOS", 1)
            img = img.resize((max(1, int(w * 2)), max(1, int(h * 2))), resample)
        return img
    except Exception:  # noqa: BLE001
        return str(image_path)


def _needs_enhancement(image_path: str) -> bool:
    """判断图片是否偏暗/过曝/低对比/模糊，需要做增强二次识别。"""
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except Exception:  # noqa: BLE001
        return False
    try:
        data = np.fromfile(image_path, dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
        if img is None or img.size == 0:
            return False
        mean = float(img.mean())
        std = float(img.std())
        lap = cv2.Laplacian(img, cv2.CV_64F)
        lap_var = float(lap.var())
        p99 = float(np.percentile(np.abs(lap), 99))
        if mean < 80:
            return True
        if mean > 248 and std < 25:
            return True
        return std < 20 or lap_var < 150 or p99 < 70
    except Exception:  # noqa: BLE001
        return False


def _enhance_for_ocr(image_path: str):
    """图像增强（提升低对比/模糊/手写照片识别率）：放大 + CLAHE 对比度 + 锐化。"""
    img = _load_pil_image(image_path)
    if img is None:
        return None
    try:
        import cv2  # type: ignore
        import numpy as np  # type: ignore
    except Exception:  # noqa: BLE001 —— 无 OpenCV 时用 PIL 轻量增强兜底
        try:
            from PIL import ImageEnhance, ImageFilter, ImageOps  # type: ignore
            gray = img.convert("L")
            w, h = gray.size
            if max(w, h) < 1400:
                scale = min(2.0, 1500.0 / max(w, h))
                gray = gray.resize(
                    (max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS
                )
            gray = ImageOps.autocontrast(gray)
            gray = ImageEnhance.Sharpness(gray).enhance(1.6)
            return gray.convert("RGB")
        except Exception:  # noqa: BLE001
            return None
    try:
        arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
        h, w = arr.shape[:2]
        if max(h, w) < 1400:
            scale = min(2.0, 1500.0 / max(h, w))
            arr = cv2.resize(
                arr, (max(1, int(w * scale)), max(1, int(h * scale))),
                interpolation=cv2.INTER_CUBIC,
            )
        lab = cv2.cvtColor(arr, cv2.COLOR_BGR2LAB)
        l_ch, a_ch, b_ch = cv2.split(lab)
        l_ch = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8)).apply(l_ch)
        arr = cv2.cvtColor(cv2.merge([l_ch, a_ch, b_ch]), cv2.COLOR_LAB2BGR)
        blurred = cv2.GaussianBlur(arr, (0, 0), 1.2)
        sharpened = cv2.addWeighted(arr, 1.6, blurred, -0.6, 0)
        return cv2.cvtColor(sharpened, cv2.COLOR_BGR2RGB)
    except Exception:  # noqa: BLE001
        return None


def _ocr_rapidocr_once(engine, image_input):
    """执行一次 RapidOCR，返回 (text, avg_score)。"""
    try:
        result = engine(image_input)
    except Exception:  # noqa: BLE001
        return "", 0.0
    if result is None:
        return "", 0.0
    txts = getattr(result, "txts", None)
    if not txts:
        return "", 0.0
    scores = getattr(result, "scores", None)
    score_vals = []
    if scores is not None:
        try:
            score_vals = [float(s) for s in scores]
        except Exception:  # noqa: BLE001
            score_vals = []
    avg_score = sum(score_vals) / len(score_vals) if score_vals else 0.0
    boxes = getattr(result, "boxes", None)
    if boxes is not None and len(boxes) == len(txts):
        text = clean_ocr_text(_boxes_to_text(boxes, txts))
    else:
        text = clean_ocr_text("\n".join(str(t) for t in txts))
    return text, avg_score


def _ocr_with_rapidocr(image_path: str) -> Optional[str]:
    """兼容旧调用：仅返回 RapidOCR 文本；引擎不可用时返回 None。"""
    engine = _get_rapidocr()
    if engine is None:
        return None
    text, _score = _ocr_rapidocr_once(engine, _prepare_rapidocr_input(image_path))
    return text


def _ocr_local_rapidocr(image_path: str):
    """本地 RapidOCR 识别：必要时增强二次识别并按置信度择优。

    返回 (text, avg_score, enhanced_used)；引擎不可用返回 None。
    """
    engine = _get_rapidocr()
    if engine is None:
        return None
    best_text, best_score = _ocr_rapidocr_once(
        engine, _prepare_rapidocr_input(image_path)
    )
    enhanced_used = False
    low_quality = _needs_enhancement(image_path)
    if not best_text or best_score < 0.90 or (low_quality and best_score < 0.96):
        enhanced = _enhance_for_ocr(image_path)
        if enhanced is not None:
            text2, score2 = _ocr_rapidocr_once(engine, enhanced)
            if text2 and (
                not best_text
                or score2 > best_score + 0.005
                or (abs(score2 - best_score) <= 0.005 and len(text2) > len(best_text))
            ):
                best_text, best_score = text2, score2
                enhanced_used = True
    return best_text, best_score, enhanced_used


# ========================= 数学文本规范化 =========================

_FULLWIDTH_TRANS = str.maketrans({
    "（": "(", "）": ")", "＋": "+", "－": "-", "＝": "=",
    "＜": "<", "＞": ">", "％": "%", "／": "/",
    "０": "0", "１": "1", "２": "2", "３": "3", "４": "4",
    "５": "5", "６": "6", "７": "7", "８": "8", "９": "9",
    "Ａ": "A", "Ｂ": "B", "Ｃ": "C", "Ｄ": "D", "Ｅ": "E", "Ｆ": "F",
    "Ｇ": "G", "Ｈ": "H", "Ｉ": "I", "Ｊ": "J", "Ｋ": "K", "Ｌ": "L",
    "Ｍ": "M", "Ｎ": "N", "Ｏ": "O", "Ｐ": "P", "Ｑ": "Q", "Ｒ": "R",
    "Ｓ": "S", "Ｔ": "T", "Ｕ": "U", "Ｖ": "V", "Ｗ": "W", "Ｘ": "X",
    "Ｙ": "Y", "Ｚ": "Z", "ａ": "a", "ｂ": "b", "ｃ": "c", "ｄ": "d",
    "ｅ": "e", "ｆ": "f", "ｇ": "g", "ｈ": "h", "ｉ": "i", "ｊ": "j",
    "ｋ": "k", "ｌ": "l", "ｍ": "m", "ｎ": "n", "ｏ": "o", "ｐ": "p",
    "ｑ": "q", "ｒ": "r", "ｓ": "s", "ｔ": "t", "ｕ": "u", "ｖ": "v",
    "ｗ": "w", "ｘ": "x", "ｙ": "y", "ｚ": "z",
    "−": "-", "–": "-", "—": "-", "∶": ":",
})


def normalize_math_text(text: str) -> str:
    """数学/理科 OCR 文本规范化：全角符号、常见排版粘连、选项标号、上下标。"""
    if not text:
        return ""
    s = text.translate(_FULLWIDTH_TRANS)
    # 4.x → 4x；√ 15 → √15
    s = re.sub(r"([0-9])\.([A-Za-z])", r"\1\2", s)
    s = re.sub(r"√\s+", "√", s)
    # 单字母变量后的 2/3 转为上下标（仅在数学语境启用）
    s = re.sub(r"(?<![A-Za-z])([xyabcmnr])([23])(?![0-9A-Za-z])",
               lambda m: m.group(1) + ("²" if m.group(2) == "2" else "³"), s)
    # 选项标号补点：C√10 → C. √10
    s = re.sub(r"(?<![A-Za-z])([A-D])(?!\s*[.．、])\s*(?=[√])", r"\1. ", s)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in s.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


# ========================= 可选：视觉大模型 OCR =========================

VLM_OCR_PROMPT_TEMPLATE = """你是一名作业批改老师，正在把学生{subject}作业图片精确转写成文本，供后续批改使用。

转写要求：
1. 精确转写图片中出现的全部题目、选项与学生作答，保持题号与换行；看不清的字符用 □ 代替；
2. 数学、物理、化学公式与特殊符号使用学生能看懂的普通文本：分数写成 a/b（如 √15/4），根号写 √，平方写 x²，π、α、θ、∠、△、±、≤、≥、≠、≈ 直接书写；禁止使用任何 LaTeX / Markdown 公式标记（不要出现美元符号、反斜杠命令、代码块）；
3. 英语题保留英文原文的大小写、拼写与标点；中英文混排时两种文字都不能漏；选择题选项（A. B. C. D.）换行或清晰分隔；
4. 严禁解题、严禁给出答案、严禁修改学生作答、严禁补写图片中不存在的内容；
5. 只输出转写后的文本，不要任何解释。"""

_VLM_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "bmp": "image/bmp", "gif": "image/gif",
}


def _vlm_ocr_config():
    settings = config.load_settings()
    if not settings.get("vlm_ocr_enabled"):
        return None
    base_url = str(settings.get("vlm_ocr_base_url") or "").strip().rstrip("/")
    api_key = str(settings.get("vlm_ocr_api_key") or "").strip()
    model = str(settings.get("vlm_ocr_model") or "").strip()
    if not (base_url and api_key and model):
        return None
    return base_url, api_key, model


def _ocr_with_vlm(image_path: str, subject: str = "", stage: str = "") -> Optional[str]:
    """调用视觉大模型（OpenAI 兼容多模态接口）识别整张作业图片；未配置或失败返回 None。"""
    cfg = _vlm_ocr_config()
    if not cfg:
        return None
    try:
        import requests  # type: ignore
    except Exception:  # noqa: BLE001
        return None
    base_url, api_key, model = cfg
    try:
        with open(image_path, "rb") as f:
            b64 = base64.b64encode(f.read()).decode("ascii")
        ext = os.path.splitext(image_path)[1].lower().lstrip(".") or "png"
        mime = _VLM_MIME.get(ext, "image/png")
        subject_label = "".join(x for x in (stage, subject) if x) or "中小学"
        prompt = VLM_OCR_PROMPT_TEMPLATE.format(subject=subject_label)
        url = (base_url if base_url.endswith("/chat/completions")
               else base_url + "/chat/completions")
        payload = {
            "model": model,
            "temperature": 0,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url",
                     "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ],
            }],
        }
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", str(content or "").strip()).strip()
        return text or None
    except Exception:  # noqa: BLE001 —— 视觉模型异常时自动回退本地 OCR
        return None


# ========================= Tesseract 兜底 =========================

def _preprocess_for_tesseract(image):
    """轻量预处理：放大过小的图片 + 灰度化 + 自动对比度，提升 Tesseract 识别率。"""
    try:
        from PIL import Image, ImageOps  # type: ignore
    except Exception:  # noqa: BLE001
        return image
    img = image.convert("L")
    w, h = img.size
    longest = max(w, h)
    if 0 < longest < 1200:
        scale = min(3.0, 1600.0 / longest)
        if scale > 1.2:
            resample = getattr(Image, "LANCZOS", 1)
            img = img.resize((max(1, int(w * scale)), max(1, int(h * scale))), resample)
    try:
        img = ImageOps.autocontrast(img)
    except Exception:  # noqa: BLE001
        pass
    return img


def _ocr_with_tesseract(image_path: str) -> dict:
    """用 Tesseract 识别；返回 {text, available, error_note}。"""
    try:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore
    except ImportError as exc:
        missing = getattr(exc, "name", "pytesseract/Pillow")
        return {
            "text": "",
            "available": False,
            "note": f"未启用自动 OCR（缺少依赖 {missing}），请手动录入题目，或执行 pip install -r requirements-ocr.txt。",
        }

    # 定位引擎并绑定到 pytesseract（避免强依赖 PATH）
    cmd = resolve_tesseract_cmd()
    if not cmd:
        return {
            "text": "",
            "available": False,
            "note": ("未检测到 Tesseract 引擎，请手动录入题目；或安装引擎后在「模型设置」"
                     "填写 tesseract_cmd 路径。"),
        }
    # 绑定路径（兼容 pytesseract 被 mock 的场景：嵌套模块不存在时跳过，不崩溃）
    pt_module = getattr(pytesseract, "pytesseract", None)
    if pt_module is not None:
        pt_module.tesseract_cmd = cmd
    else:
        try:
            pytesseract.tesseract_cmd = cmd
        except Exception:  # noqa: BLE001
            pass

    # 语言包目录：必须指向 tessdata 文件夹本身（而不是其父目录）
    tdp = resolve_tessdata_prefix()
    if tdp:
        os.environ["TESSDATA_PREFIX"] = tdp

    try:
        image = Image.open(image_path)
    except Exception as exc:  # noqa: BLE001 —— 识别失败需转成可读提示
        return {"text": "", "available": True, "note": _classify_ocr_error(exc)}
    try:
        image = _preprocess_for_tesseract(image)
    except Exception:  # noqa: BLE001 —— 预处理失败则用原图继续尝试
        pass
    try:
        text = pytesseract.image_to_string(image, lang="chi_sim+eng")
    except Exception as exc:  # noqa: BLE001 —— 识别失败需转成可读提示
        return {"text": "", "available": True, "note": _classify_ocr_error(exc)}

    return {"text": clean_ocr_text(text), "available": True, "note": ""}


# ========================= 对外统一入口 =========================

def ocr_image(image_path: str, subject: str = "", stage: str = "") -> dict:
    """返回 {text, engine, note}。

    engine 取值：vlm / rapidocr / tesseract / manual。
    优先视觉大模型（若配置）→ RapidOCR（高精度 + 增强二次识别 + 公式校正）
    → 不可用或未识别到文字时回退 Tesseract。
    """
    if not os.path.isfile(image_path):
        return {
            "text": "",
            "engine": "manual",
            "note": "未找到图片文件，请重新上传，或手动录入题目内容。",
        }
    subject = (subject or "").strip()
    stage = (stage or "").strip()
    is_math = subject in MATH_SUBJECTS

    # 0) 视觉大模型 OCR（管理员显式配置后启用，手写/复杂公式准确率最高）
    vlm_text = _ocr_with_vlm(image_path, subject=subject, stage=stage)
    if vlm_text:
        if is_math:
            vlm_text = normalize_math_text(vlm_text)
        return {
            "text": clean_ocr_text(vlm_text),
            "engine": "vlm",
            "note": "已使用视觉大模型 OCR 识别（手写/复杂公式更准），请核对后可手动修改再提交批改。",
        }

    # 1) 本地 RapidOCR（高精度模型 + 低质量图片增强二次识别）
    local = _ocr_local_rapidocr(image_path)
    if local is not None:
        rapid_text, _score, enhanced_used = local
        if rapid_text:
            if is_math:
                rapid_text = normalize_math_text(rapid_text)
            ai_refined = False
            if is_math:
                try:
                    from llm_service import refine_ocr_text  # 延迟导入，避免循环依赖
                    refined = refine_ocr_text(rapid_text, subject=subject, stage=stage)
                    if refined and refined != rapid_text:
                        rapid_text, ai_refined = refined, True
                except Exception:  # noqa: BLE001 —— 校正失败不影响 OCR 结果
                    pass
            notes = []
            if enhanced_used:
                notes.append("清晰度增强")
            if ai_refined:
                notes.append("AI 公式校正")
            note = (
                "已启用 " + " + ".join(notes) + "，请核对后可手动修改再提交批改。"
                if notes else ""
            )
            return {"text": clean_ocr_text(rapid_text), "engine": "rapidocr", "note": note}

    # 2) RapidOCR 不可用或没识别到 → Tesseract 兜底
    result = _ocr_with_tesseract(image_path)
    if result["text"]:
        return {"text": result["text"], "engine": "tesseract", "note": ""}

    # 3) 都不可用：返回可读提示
    if not result["available"]:
        return {"text": "", "engine": "manual", "note": result["note"]}
    if result["note"]:
        # Tesseract 运行报错（如缺引擎/缺语言包/图片无法打开），透出可执行提示
        return {"text": "", "engine": "manual", "note": result["note"]}

    # 引擎可用但没识别出文字
    engine = "rapidocr" if _get_rapidocr() is not None else "tesseract"
    return {
        "text": "",
        "engine": engine,
        "note": "未从图片中识别到文字，请手动录入题目内容。",
    }
