# -*- coding: utf-8 -*-
"""OCR 优化单元测试：公式排版重建、数学符号规范化、图像增强、VLM OCR 与 AI 校正链路。"""
import json

import pytest

pytestmark = pytest.mark.unit


class TestLayoutReconstruction:
    def _box(self, x0, y0, x1, y1):
        return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

    def test_fractions_and_options_reconstructed(self):
        """上下堆叠的分子/分母合并为 a/b，选项不串行。"""
        from ocr_service import _boxes_to_text
        boxes = [
            self._box(90, 20, 700, 52),     # 题干行
            self._box(91, 70, 126, 92),     # A.1
            self._box(290, 67, 316, 92),    # B.
            self._box(315, 54, 357, 86),    # √15
            self._box(328, 88, 344, 108),   # 4
            self._box(480, 58, 522, 98),    # C
            self._box(514, 54, 557, 86),    # √10
            self._box(528, 88, 544, 108),   # 4
            self._box(688, 64, 714, 92),    # D.
            self._box(715, 55, 747, 84),    # √6
            self._box(723, 88, 740, 108),   # 4
        ]
        txts = [
            "6. 过点(0,-2)与圆x²+y²-4x-1=0相切的两条直线的夹角为α，则sinα=（",
            "A.1", "B.", "√15", "4", "C", "√10", "4", "D.", "√6", "4",
        ]
        text = _boxes_to_text(boxes, txts)
        lines = text.splitlines()
        assert lines[0].startswith("6. 过点")
        option_line = [ln for ln in lines if "A. 1" in ln][0]
        assert "√15/4" in option_line
        assert "√10/4" in option_line
        assert "√6/4" in option_line
        assert "C. √10/4" in option_line

    def test_empty_bracket_noise_dropped(self):
        from ocr_service import _boxes_to_text
        boxes = [
            self._box(90, 20, 707, 52),
            self._box(694, 24, 745, 50),
        ]
        txts = ["则sinα=（", "()"]
        text = _boxes_to_text(boxes, txts)
        assert "sinα=（" in text
        assert "()" not in text

    def test_separate_lines_not_merged_as_fraction(self):
        """两行整行文本即使上下相邻也不能被误合并成分数。"""
        from ocr_service import _boxes_to_text
        boxes = [
            self._box(80, 20, 600, 50),
            self._box(80, 56, 590, 86),
        ]
        txts = ["第一行题目内容", "第二行题目内容"]
        text = _boxes_to_text(boxes, txts)
        assert text.splitlines() == ["第一行题目内容", "第二行题目内容"]


class TestMathNormalization:
    def test_fullwidth_and_common_ocr_fixes(self):
        from ocr_service import normalize_math_text
        out = normalize_math_text(
            "圆 x²+y2−4.x−1=0，则sinα=（ ）\nA.1  B.√15/4  C√10/4"
        )
        assert "y²" in out
        assert "4x" in out and "4.x" not in out
        assert "−" not in out
        assert "C. √10/4" in out
        assert "（ ）" not in out

    def test_keeps_english_text(self):
        from ocr_service import normalize_math_text
        text = "She has been studying English for three years."
        assert normalize_math_text(text) == text


class TestImageEnhancement:
    def test_needs_enhancement_detects_low_contrast_and_blur(self, tmp_path):
        from PIL import Image, ImageDraw, ImageFilter
        from ocr_service import _needs_enhancement
        sharp = Image.new("RGB", (500, 160), "white")
        d = ImageDraw.Draw(sharp)
        for i in range(8):
            d.line((20, 20 + i * 18, 480, 20 + i * 18), fill="black", width=4)
        sharp_path = tmp_path / "sharp.png"
        sharp.save(str(sharp_path))
        assert _needs_enhancement(str(sharp_path)) is False

        blurry = sharp.filter(ImageFilter.GaussianBlur(6))
        blur_path = tmp_path / "blur.png"
        blurry.save(str(blur_path))
        assert _needs_enhancement(str(blur_path)) is True

    def test_enhance_returns_usable_image(self, tmp_path):
        from PIL import Image
        from ocr_service import _enhance_for_ocr
        img = Image.new("RGB", (320, 120), (120, 120, 120))
        path = tmp_path / "dim.png"
        img.save(str(path))
        enhanced = _enhance_for_ocr(str(path))
        assert enhanced is not None
        assert _enhance_for_ocr(str(tmp_path / "missing.png")) is None


class TestVLMOCR:
    def _settings(self, monkeypatch, **over):
        import config
        data = {
            "vlm_ocr_enabled": True,
            "vlm_ocr_base_url": "https://vision.mock/v1",
            "vlm_ocr_api_key": "sk-vlm-test",
            "vlm_ocr_model": "qwen-vl-max",
        }
        data.update(over)
        monkeypatch.setattr(config, "load_settings", lambda: data)

    def test_vlm_disabled_returns_none(self, tmp_path, monkeypatch):
        from ocr_service import _ocr_with_vlm
        self._settings(monkeypatch, vlm_ocr_enabled=False)
        p = tmp_path / "a.png"
        p.write_bytes(b"fake")
        assert _ocr_with_vlm(str(p)) is None

    def test_vlm_success_strips_code_fence(self, tmp_path, monkeypatch):
        from ocr_service import _ocr_with_vlm
        self._settings(monkeypatch)
        p = tmp_path / "a.png"
        p.write_bytes(b"fake-image-bytes")
        captured = {}

        class FakeResp:
            status_code = 200

            def json(self):
                return {"choices": [{"message": {
                    "content": "```text\n6. 过点(0,-2)与圆 x²+y²-4x-1=0\nA. 1 B. √15/4\n```"
                }}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["payload"] = json
            return FakeResp()

        import requests
        monkeypatch.setattr(requests, "post", fake_post)
        text = _ocr_with_vlm(str(p), subject="数学", stage="初中")
        assert text.startswith("6. 过点")
        assert "```" not in text
        assert captured["url"] == "https://vision.mock/v1/chat/completions"
        content = captured["payload"]["messages"][0]["content"]
        assert any(part.get("type") == "image_url" for part in content)
        assert captured["payload"]["model"] == "qwen-vl-max"

    def test_vlm_error_falls_back_to_none(self, tmp_path, monkeypatch):
        from ocr_service import _ocr_with_vlm
        self._settings(monkeypatch)
        p = tmp_path / "a.png"
        p.write_bytes(b"fake-image-bytes")

        class FakeResp:
            status_code = 500

            def json(self):
                return {}

        import requests
        monkeypatch.setattr(requests, "post", lambda *a, **k: FakeResp())
        assert _ocr_with_vlm(str(p), subject="数学") is None


class TestOCRImagePipeline:
    def _block_vlm(self, monkeypatch):
        import ocr_service
        monkeypatch.setattr(ocr_service, "_ocr_with_vlm", lambda *a, **k: None)

    def test_vlm_preferred_when_configured(self, tmp_path, monkeypatch):
        import ocr_service
        p = tmp_path / "hw.png"
        p.write_bytes(b"img")
        monkeypatch.setattr(ocr_service, "_ocr_with_vlm",
                            lambda *a, **k: "2x+1=5\nx=2")
        result = ocr_service.ocr_image(str(p), subject="数学", stage="初中")
        assert result["engine"] == "vlm"
        assert "2x+1=5" in result["text"]

    def test_math_subject_runs_normalize_and_ai_refine(self, tmp_path, monkeypatch):
        import ocr_service
        import llm_service
        p = tmp_path / "hw.png"
        p.write_bytes(b"img")
        self._block_vlm(monkeypatch)
        monkeypatch.setattr(ocr_service, "_ocr_local_rapidocr",
                            lambda path: ("C√10/4 y2", 0.95, False))
        monkeypatch.setattr(llm_service, "refine_ocr_text",
                            lambda text, subject="", stage="": text + "（已校正）")
        result = ocr_service.ocr_image(str(p), subject="数学", stage="初中")
        assert result["engine"] == "rapidocr"
        assert "C. √10/4" in result["text"] and "y²" in result["text"]
        assert "AI 公式校正" in result["note"]

    def test_english_subject_skips_math_normalize_and_ai(self, tmp_path, monkeypatch):
        import ocr_service
        import llm_service
        p = tmp_path / "hw.png"
        p.write_bytes(b"img")
        self._block_vlm(monkeypatch)
        monkeypatch.setattr(ocr_service, "_ocr_local_rapidocr",
                            lambda path: ("She has been studying English.", 0.97, False))

        def _fail(*a, **k):
            raise AssertionError("英语学科不应调用数学公式校正")

        monkeypatch.setattr(llm_service, "refine_ocr_text", _fail)
        result = ocr_service.ocr_image(str(p), subject="英语", stage="初中")
        assert result["text"] == "She has been studying English."
        assert result["note"] == ""

    def test_enhanced_pass_note(self, tmp_path, monkeypatch):
        import ocr_service
        import llm_service
        p = tmp_path / "hw.png"
        p.write_bytes(b"img")
        self._block_vlm(monkeypatch)
        monkeypatch.setattr(ocr_service, "_ocr_local_rapidocr",
                            lambda path: ("25 - 8 + 3 = 20", 0.9, True))
        monkeypatch.setattr(llm_service, "refine_ocr_text", lambda text, **k: text)
        result = ocr_service.ocr_image(str(p), subject="数学")
        assert "清晰度增强" in result["note"]

    def test_missing_file_safe(self):
        from ocr_service import ocr_image
        result = ocr_image("does_not_exist_ocr_xyz.png", subject="数学")
        assert result["engine"] == "manual"
        assert "手动" in result["note"] or "录入" in result["note"]


class TestRefineOCRText:
    def _settings(self, monkeypatch, key="sk-test"):
        import config
        monkeypatch.setattr(config, "load_settings", lambda: {
            "deepseek_api_key": key,
            "deepseek_base_url": "https://mock.local",
            "deepseek_model": "deepseek-chat",
        })

    def test_no_key_returns_original(self, monkeypatch):
        import llm_service
        self._settings(monkeypatch, key="")
        monkeypatch.setattr(llm_service, "_post_chat",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调用")))
        assert llm_service.refine_ocr_text("A.1 B. √15/4", subject="数学") == "A.1 B. √15/4"

    def test_refines_and_prompt_forbids_solving(self, monkeypatch):
        import llm_service
        self._settings(monkeypatch)
        captured = {}

        def fake_post(messages, timeout=60, temperature=0.2):
            captured["prompt"] = messages[1]["content"]
            return "A. 1 B. √15/4 C. √10/4 D. √6/4"

        monkeypatch.setattr(llm_service, "_post_chat", fake_post)
        out = llm_service.refine_ocr_text(
            "A.1 B. √15/4 √10/C./4 4", subject="数学", stage="初中"
        )
        assert out == "A. 1 B. √15/4 C. √10/4 D. √6/4"
        assert "严禁解题" in captured["prompt"]
        assert "严禁补充" in captured["prompt"]

    def test_hallucinated_expansion_falls_back(self, monkeypatch):
        import llm_service
        self._settings(monkeypatch)
        monkeypatch.setattr(llm_service, "_post_chat",
                            lambda *a, **k: "补充：" + "很长的内容" * 50)
        original = "1+1=2"
        assert llm_service.refine_ocr_text(original, subject="数学") == original

    def test_llm_error_falls_back(self, monkeypatch):
        import llm_service
        self._settings(monkeypatch)

        def boom(*a, **k):
            raise llm_service.LLMError("超时")

        monkeypatch.setattr(llm_service, "_post_chat", boom)
        assert llm_service.refine_ocr_text("1+1=2", subject="数学") == "1+1=2"
