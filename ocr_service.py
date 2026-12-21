# -*- coding: utf-8 -*-
"""OCR 适配层。

识别引擎优先级：
  1) RapidOCR（PP-OCRv6 ONNX 模型）：中文/英文/公式混排识别准确率高；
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

如需接入百度 OCR 等云服务，可在此文件新增 provider，业务代码无需改动。
"""
import os
import re
import shutil
from typing import Optional

import config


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

_rapidocr_engine = None
_rapidocr_unavailable = False


def _get_rapidocr():
    """懒加载 RapidOCR 引擎单例；未安装或模型缺失时返回 None。"""
    global _rapidocr_engine, _rapidocr_unavailable
    if _rapidocr_engine is not None:
        return _rapidocr_engine
    if _rapidocr_unavailable:
        return None
    try:
        from rapidocr import RapidOCR  # type: ignore
        _rapidocr_engine = RapidOCR()
        return _rapidocr_engine
    except Exception:  # noqa: BLE001 —— 引擎缺失/模型加载失败时返回 None 走兜底
        _rapidocr_unavailable = True
        return None


def _boxes_to_text(boxes, txts) -> str:
    """把 RapidOCR 的检测框还原为可读文本。

    处理逻辑：按垂直位置把检测框归并成行；同一行内按 x 坐标排列成列；
    若一列里纵向堆叠了多个框（分数分子/分母、下标等），用 "/" 连接。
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

    items.sort(key=lambda it: (it["y0"], it["x0"]))
    lines = []
    for it in items:
        h = max(it["y1"] - it["y0"], 1.0)
        for line in lines:
            overlap = min(it["y1"], line["y1"]) - max(it["y0"], line["y0"])
            line_h = max(line["y1"] - line["y0"], 1.0)
            if overlap > 0.35 * min(h, line_h):
                line["items"].append(it)
                line["y0"] = min(line["y0"], it["y0"])
                line["y1"] = max(line["y1"], it["y1"])
                break
        else:
            lines.append({"y0": it["y0"], "y1": it["y1"], "items": [it]})
    lines.sort(key=lambda ln: ln["y0"])

    out_lines = []
    for line in lines:
        cols = []  # 同一行内的列：x 区间重叠的框归到同一列（纵向堆叠的分数等）
        for it in sorted(line["items"], key=lambda it: it["x0"]):
            width = max(it["x1"] - it["x0"], 1.0)
            for col in cols:
                overlap = min(it["x1"], col["x1"]) - max(it["x0"], col["x0"])
                col_w = max(col["x1"] - col["x0"], 1.0)
                if overlap > 0.5 * min(width, col_w):
                    col["items"].append(it)
                    col["x0"] = min(col["x0"], it["x0"])
                    col["x1"] = max(col["x1"], it["x1"])
                    break
            else:
                cols.append({"x0": it["x0"], "x1": it["x1"], "items": [it]})
        cols.sort(key=lambda c: c["x0"])
        parts = []
        for col in cols:
            col["items"].sort(key=lambda it: it["y0"])
            parts.append("/".join(it["text"] for it in col["items"]))
        out_lines.append(" ".join(parts))
    return "\n".join(out_lines)


def _prepare_rapidocr_input(image_path: str):
    """小图自动放大 2 倍（保护公式上下标与小字），返回 PIL 图片；打不开时返回原路径。"""
    try:
        from PIL import Image  # type: ignore
    except Exception:  # noqa: BLE001
        return str(image_path)
    try:
        img = Image.open(image_path)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        w, h = img.size
        longest = max(w, h)
        if 0 < longest < 1400:
            resample = getattr(Image, "LANCZOS", 1)
            img = img.resize((max(1, int(w * 2)), max(1, int(h * 2))), resample)
        return img
    except Exception:  # noqa: BLE001
        return str(image_path)


def _ocr_with_rapidocr(image_path: str) -> Optional[str]:
    """用 RapidOCR 识别图片；引擎不可用时返回 None，识别不到文字返回空串。"""
    engine = _get_rapidocr()
    if engine is None:
        return None
    try:
        result = engine(_prepare_rapidocr_input(image_path))
    except Exception:  # noqa: BLE001
        return ""
    if result is None:
        return ""
    txts = getattr(result, "txts", None)
    if not txts:
        return ""
    boxes = getattr(result, "boxes", None)
    if boxes is not None and len(boxes) == len(txts):
        return clean_ocr_text(_boxes_to_text(boxes, txts))
    return clean_ocr_text("\n".join(str(t) for t in txts))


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

def ocr_image(image_path: str) -> dict:
    """返回 {text, engine, note}。

    engine 取值：rapidocr / tesseract / manual。
    优先 RapidOCR（中文与公式混排更准确），不可用或未识别到文字时回退 Tesseract。
    """
    # 1) 优先 RapidOCR
    rapid_text = _ocr_with_rapidocr(image_path)
    if rapid_text:
        return {"text": rapid_text, "engine": "rapidocr", "note": ""}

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
