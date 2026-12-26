# -*- coding: utf-8 -*-
"""DeepSeek 大模型服务（对应 Epic-04）。

- 统一封装 OpenAI 兼容的 /chat/completions 调用：超时、重试、异常友好提示；
- 批改 Prompt 模板独立维护，结合 OCR 文本 + RAG 召回资料；
- 结构化解析输出（对错、得分、错误原因、知识点、参考答案、解析）。
"""
import json
import random
import re

import requests

import config


class LLMError(Exception):
    """对前端友好的业务异常。"""


SYSTEM_PROMPT = (
    "你是一名经验丰富、耐心细致的中小学全科教师，正在批改学生的课后作业。"
    "你的讲解语言要通俗易懂，符合中小学生认知水平，多鼓励、少批评。"
    "所有题目、选项、答案与解析一律使用学生能直接看懂的纯文本书写："
    "分数写成 3/2，根号写成 √2，平方写成 x²，乘除写成 ×、÷；"
    "禁止使用任何 LaTeX 或 Markdown 公式标记（不要出现美元符号、反斜杠命令、公式定界符）。"
)

GRADE_PROMPT_TEMPLATE = """请批改以下{grade}{subject}作业。{scope}

【学生作业内容】（由图片 OCR 识别得到，可能包含一道或多道题目及学生作答，也可能存在识别误差）
{homework}

【知识库检索到的参考资料】（来自电子教材/习题库，优先以此作为判题依据）
{context}

批改要求：
1. 逐题判断学生作答是否正确；若资料中有标准答案/解题步骤，请严格依据资料判断。
2. 参考资料未覆盖的题目，可依据你的学科知识判断，但要在解析中说明。
3. 判错要严格：错了就是错了。学生作答与正确答案不符就设 is_correct 为 false，不要因为题目格式简单、题目不完整或表述不流畅而回避判错，也不要把答错判成正确。
4. 若题目内容残缺、无法识别完整题意（如只有零散字符、缺少题干或条件），导致确实无法判断学生答得对不对：is_correct 设为 null，question_incomplete 设为 true，error_reason 写明「题目不全」，并给出能给出的说明。
5. 若某题题目完整但识别不到学生作答：is_correct 设为 null，question_incomplete 设为 false，并直接给出参考答案与解析。
6. 解析要写出关键解题步骤；错题要指出错误原因和对应知识点。
7. 所有字段使用学生看得懂的纯文本：分数写 3/2，根号写 √2，平方写 x²，角写 ∠，乘除写 × ÷；禁止使用 LaTeX/Markdown 公式标记（如美元符号、反斜杠命令、公式定界符）。
8. 只输出 JSON，不要输出任何额外文字，JSON 结构如下：
{{
  "score": "本次作业总体得分（百分制，无法评分可填 null）",
  "overall_comment": "总体评语，含鼓励与改进建议，50-150字",
  "questions": [
    {{
      "question": "题目内容",
      "student_answer": "学生作答，没有则填 null",
      "is_correct": true,
      "question_incomplete": false,
      "score": "该题得分，无法评分填 null",
      "mistake_score": "错题评分（1-10 的整数）：综合题目难度、知识点重要程度、学生错误严重程度，越高越需要优先复习；答对填 null",
      "correct_answer": "参考答案",
      "error_reason": "错误原因，答对填 null",
      "knowledge_point": "对应知识点",
      "analysis": "解题步骤与解析"
    }}
  ]
}}"""


def _post_chat(messages: dict, timeout: int = 60, temperature: float = 0.2):
    settings = config.load_settings()
    api_key = settings.get("deepseek_api_key")
    if not api_key:
        raise LLMError("尚未配置 DeepSeek API Key，请联系管理员在「知识库 → 模型设置」中填写。")

    url = settings["deepseek_base_url"].rstrip("/") + "/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    base_payload = {
        "model": settings.get("deepseek_model") or "deepseek-chat",
        "messages": messages,
        "temperature": temperature,
    }

    last_error = None
    # 第一次尝试 JSON 模式；若兼容端点不支持 response_format，则降级重试一次
    for use_json_mode in (True, False):
        payload = dict(base_payload)
        if use_json_mode:
            payload["response_format"] = {"type": "json_object"}
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.Timeout:
            raise LLMError("大模型服务响应超时，请稍后重试。")
        except requests.RequestException as exc:
            last_error = str(exc)
            continue

        if resp.status_code == 200:
            try:
                return resp.json()["choices"][0]["message"]["content"]
            except (KeyError, IndexError, ValueError):
                raise LLMError("大模型返回内容格式异常，请稍后重试。")

        if resp.status_code in (400, 422) and use_json_mode:
            last_error = resp.text[:300]
            continue  # 降级为普通模式重试

        if resp.status_code == 401:
            raise LLMError("DeepSeek API Key 无效或已过期，请管理员检查设置。")
        if resp.status_code == 402:
            raise LLMError("DeepSeek 账户余额不足，请充值后再试。")
        if resp.status_code == 429:
            raise LLMError("大模型调用过于频繁（限流），请稍后再试。")
        raise LLMError(f"大模型服务异常（HTTP {resp.status_code}），请稍后重试。")

    raise LLMError(f"调用大模型失败：{last_error or '未知错误'}")


def _extract_json(raw: str) -> dict:
    if not isinstance(raw, str):
        raw = str(raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # D-10：从混杂文本中提取第一个完整的 JSON 对象。
    # 用括号配对而非贪婪正则可正确处理字符串内部的 '{'/'}' 与多段 JSON 场景。
    start = raw.find("{")
    if start == -1:
        raise ValueError("大模型输出中未找到 JSON 对象")

    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(raw[start:i + 1])
    raise ValueError("大模型输出中的 JSON 括号不配对")


_LATEX_SYMBOL_MAP = {
    r"\times": "×", r"\div": "÷", r"\cdot": "·", r"\pm": "±",
    r"\mp": "∓", r"\leq": "≤", r"\le": "≤", r"\geq": "≥", r"\ge": "≥",
    r"\neq": "≠", r"\ne": "≠", r"\approx": "≈", r"\equiv": "≡",
    r"\angle": "∠", r"\triangle": "△", r"\circ": "°",
    r"\pi": "π", r"\alpha": "α", r"\beta": "β", r"\gamma": "γ",
    r"\theta": "θ", r"\infty": "∞", r"\perp": "⊥", r"\parallel": "∥",
    r"\because": "∵", r"\therefore": "∴",
}
_SUPERSCRIPT_MAP = str.maketrans("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ")


def plain_math_text(text) -> str:
    """把大模型输出中的 LaTeX / Markdown 数学标记转换为学生看得懂的纯文本。

    例：\\(\\frac{\\sqrt{2}}{2}\\) → √2/2；x^{2} → x²；\\times → ×。
    同时清除公式定界符与残留反斜杠命令，避免学生在页面上看到乱码。
    """
    if text is None:
        return ""
    if not isinstance(text, str):
        return str(text)
    s = text

    # 1) 公式定界符与排版指令
    for token in ("\\(", "\\)", "\\[", "\\]"):
        s = s.replace(token, "")
    s = s.replace("$$", "").replace("$", "")
    s = s.replace("\\\\", "\n")
    s = re.sub(r"\\(?:left|right)\s*", "", s)
    s = re.sub(r"\\(?:quad|qquad|,|;|!|:)\s*", " ", s)
    s = s.replace("^{\\circ}", "°").replace("^\\circ", "°")

    # 2) \text{...} / \mathrm{...} 等只保留花括号内的文字
    for _ in range(4):
        new_s = re.sub(
            r"\\(?:text|mathrm|mathbf|mathit|operatorname|textbf)\{([^{}]*)\}",
            r"\1", s,
        )
        if new_s == s:
            break
        s = new_s

    # 3) 上下标
    def _sup(m):
        inner = m.group(1).strip()
        if inner and all(ch in "0123456789+-=()n" for ch in inner):
            return inner.translate(_SUPERSCRIPT_MAP)
        return f"^({inner})"

    s = re.sub(r"\^\{([^{}]*)\}", _sup, s)
    s = re.sub(r"\^([0-9n])", lambda m: m.group(1).translate(_SUPERSCRIPT_MAP), s)
    s = re.sub(r"_\{([^{}]*)\}", r"\1", s)

    # 4) 根号与分数：循环处理嵌套结构（由内向外）
    def _frac(m):
        num, den = m.group(1).strip(), m.group(2).strip()

        def _part(x):
            if re.fullmatch(r"-?[A-Za-z0-9.√π]+", x):
                return x
            return f"({x})"

        return f"{_part(num)}/{_part(den)}"

    def _sqrt(m):
        inner = m.group(1).strip()
        if len(inner) == 1 and re.fullmatch(r"[A-Za-z0-9π]", inner):
            return "√" + inner
        return f"√({inner})"

    for _ in range(8):
        prev = s
        s = re.sub(r"\\sqrt\s*\[([^\]]+)\]\s*\{([^{}]*)\}", r"\1次根号(\2)", s)
        s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", _sqrt, s)
        s = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", _frac, s)
        if s == prev:
            break

    # 5) 常见数学符号与函数名
    for cmd, sym in _LATEX_SYMBOL_MAP.items():
        s = re.sub(re.escape(cmd) + r"(?![A-Za-z])", sym, s)
    s = re.sub(r"\\(sin|cos|tan|cot|sec|csc|log|ln|lg|lim|max|min|mod)\b", r"\1", s)
    s = s.replace("\\{", "{").replace("\\}", "}")

    # 6) 清除残留 LaTeX 命令与转义符
    s = re.sub(r"\\[A-Za-z]+\s*", "", s)
    s = s.replace("\\", "")

    # 7) 空白整理
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


OCR_REFINE_PROMPT = """下面是对学生{subject}作业图片做 OCR 得到的原始文本，识别结果可能存在错别字、数学符号错误或公式排版错乱。请你只做 OCR 识别校正：

【OCR 原始文本】
{text}

校正要求：
1. 只修正明显的识别错误：错别字、数学/物理/化学符号（如 √ π α β θ ∠ ° ± ≤ ≥ ≠ ≈ ² ³）、上下标、根号与分数排版、选择题选项（A. B. C. D.）和题号分行；保持原有选项和符号完整，不要删减；
2. 严禁解题、严禁给出答案、严禁补充图片中没有出现的题目内容、条件或步骤；不确定的地方必须保持原样；
3. 不要改变学生的作答内容，不要把学生的错误答案改成正确答案；
4. 所有公式用学生能看懂的纯文本：分数写 a/b（如 √15/4），平方写 x²，根号写 √，不要使用 LaTeX / Markdown（不要出现美元符号、反斜杠命令、代码块）；
5. 只输出校正后的文本，保持原有题号与换行，不要任何解释或额外文字。"""


def refine_ocr_text(text: str, subject: str = "", stage: str = "") -> str:
    """用大模型校正 OCR 文本中的公式符号与排版错误。

    仅在配置了 DeepSeek Key 时调用；网络失败、超时或输出长度异常时回退原文，
    保证 OCR 主链路不因校正失败而中断。
    """
    raw_text = (text or "").strip()
    if not raw_text:
        return ""
    settings = config.load_settings()
    if not settings.get("deepseek_api_key"):
        return raw_text
    subject_label = "".join(x for x in (stage, subject) if x) or "中小学"
    prompt = OCR_REFINE_PROMPT.format(subject=subject_label, text=raw_text)
    messages = [
        {"role": "system", "content": "你只负责校正 OCR 文本识别错误，不解题、不补充内容、不修改学生作答。"},
        {"role": "user", "content": prompt},
    ]
    try:
        raw = _post_chat(messages, timeout=25, temperature=0.1)
    except Exception:
        return raw_text
    cleaned = plain_math_text(str(raw or "").strip())
    cleaned = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", cleaned).strip()
    if len(cleaned) < 2:
        return raw_text
    # 防幻觉护栏：校正结果长度明显异常（大幅删改或凭空扩写）时回退原文
    if len(cleaned) < len(raw_text) * 0.4 or len(cleaned) > len(raw_text) * 2.2 + 40:
        return raw_text
    return cleaned


def _is_score_valid(value) -> bool:
    """得分允许 null、空串、数值，或可转数值的字符串（如 "85"）。"""
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return True
        try:
            float(text)
            return True
        except ValueError:
            return False
    return False


def normalize_mistake_score(value):
    """把错题评分规范化为 1-10 的整数；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # 兼容 "8分"、"8/10" 等模型输出
        digits = "".join(ch for ch in text if ch.isdigit() or ch == ".")
        if not digits:
            return None
        try:
            value = float(digits)
        except ValueError:
            return None
    if not isinstance(value, (int, float)):
        return None
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return None
    return max(1, min(10, num))


_INCOMPLETE_HINTS = (
    "题目不全", "题目内容不完整", "题干不完整", "题目信息不足", "内容残缺",
    "无法识别", "无法确定原题", "未完整显示", "没有完整显示", "没有完整识别",
)


def _validate_result(result) -> tuple:
    """按约定 Schema 校验并清洗大模型输出，返回 (cleaned, warnings)。

    处理策略：**单题丢弃并记录**（T-C01）——单题字段缺失或类型非法时只丢弃该题，
    不影响整次批改；总分 / 总评格式非法则置空并记录。这样既不让脏数据写入错题本，
    也不会因为一道题格式异常就让整份作业批改失败。
    """
    warnings = []
    if not isinstance(result, dict):
        return ({"score": None, "overall_comment": "", "questions": []},
                ["模型输出不是 JSON 对象，已降级为空结果"])

    cleaned = dict(result)
    cleaned.setdefault("score", None)
    cleaned.setdefault("overall_comment", "")

    if not _is_score_valid(cleaned.get("score")):
        warnings.append(f"总分格式非法（{cleaned.get('score')!r}），已置空")
        cleaned["score"] = None

    if cleaned.get("overall_comment") is None:
        cleaned["overall_comment"] = ""
    elif not isinstance(cleaned.get("overall_comment"), str):
        warnings.append("总评格式非法，已置空")
        cleaned["overall_comment"] = ""

    raw_questions = cleaned.get("questions")
    if raw_questions is None:
        raw_questions = []
    if not isinstance(raw_questions, list):
        warnings.append("questions 不是数组，已置空")
        cleaned["questions"] = []
        return cleaned, warnings

    kept = []
    for idx, item in enumerate(raw_questions, 1):
        if not isinstance(item, dict):
            warnings.append(f"第 {idx} 题不是对象，已丢弃")
            continue
        if not str(item.get("question") or "").strip():
            warnings.append(f"第 {idx} 题缺少必填字段 question，已丢弃")
            continue
        if "is_correct" not in item:
            warnings.append(f"第 {idx} 题缺少必填字段 is_correct，已丢弃")
            continue
        value = item.get("is_correct")
        # 严格类型校验：不接受 1/0、"true" 等真值近似写法
        if not (isinstance(value, bool) or value is None):
            warnings.append(f"第 {idx} 题 is_correct 类型非法（{value!r}），已丢弃")
            continue
        # 题目不全标记：模型显式标注，或题干/解析文本明确说明无法识别完整题目
        incomplete = item.get("question_incomplete") is True
        if not incomplete and value is not False:
            probe = " ".join(str(item.get(k) or "") for k in (
                "question", "error_reason", "analysis"))
            if any(token in probe for token in _INCOMPLETE_HINTS):
                incomplete = True
        item["question_incomplete"] = incomplete
        # 题目不全时不能显示为「正确」：降级为未判定，由前端显示「题目不全」
        if incomplete and value is True:
            item["is_correct"] = None
            value = None
        if not _is_score_valid(item.get("score")):
            warnings.append(f"第 {idx} 题得分格式非法，已置空")
            item["score"] = None
        item["mistake_score"] = normalize_mistake_score(item.get("mistake_score"))
        for key in ("question", "student_answer", "correct_answer",
                    "error_reason", "knowledge_point", "analysis"):
            if isinstance(item.get(key), str):
                item[key] = plain_math_text(item[key])
        kept.append(item)

    cleaned["questions"] = kept
    cleaned["overall_comment"] = plain_math_text(cleaned.get("overall_comment") or "")
    return cleaned, warnings


def _build_scope(stage: str, textbook_version: str, region: str) -> str:
    """把学段 / 教材版本 / 地区组装成提示词里的「学情范围」段。

    三者全空时返回空串，保持与旧版提示词完全一致的兜底行为。
    """
    parts = []
    if stage:
        parts.append(f"学段：{stage}")
    if textbook_version:
        parts.append(f"教材版本：{textbook_version}")
    if region:
        parts.append(f"地区：{region}")
    if not parts:
        return ""
    return (
        "\n【学情范围】" + "；".join(parts)
        + "。请按该教材版本的知识体系、章节顺序与教学要求判断对错并组织解析。"
    )


def grade_homework(subject: str, grade: str, homework_text: str, contexts: list,
                   stage: str = "", textbook_version: str = "",
                   region: str = "") -> dict:
    """完整批改：组装 RAG 上下文 → 调用大模型 → 解析并校验结构化结果。

    stage / textbook_version / region 用于把「学段 / 教材版本 / 地区」注入提示词，
    使判题口径对齐教材（T-B04）；三者均未传时保持原有行为不变。
    """
    homework_text = (homework_text or "").strip()
    if not homework_text:
        raise LLMError("作业内容为空，请先上传图片识别或手动录入题目。")

    if contexts:
        context_blocks = []
        for idx, item in enumerate(contexts, 1):
            context_blocks.append(
                f"[资料{idx}] 来源：《{item['doc_name']}》（相关度 {item['score']}）\n"
                f"{item['content']}"
            )
        context_text = "\n\n".join(context_blocks)
    else:
        context_text = "（知识库未检索到相关资料，请依据你的学科知识谨慎判断并在解析中注明）"

    prompt = GRADE_PROMPT_TEMPLATE.format(
        grade=grade or "中小学",
        subject=subject or "综合",
        scope=_build_scope(stage, textbook_version, region),
        homework=homework_text,
        context=context_text,
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    raw = _post_chat(messages)
    try:
        result = _extract_json(raw)
    except Exception:
        # 容错重试一次：要求模型仅输出 JSON
        messages.append({"role": "assistant", "content": raw})
        messages.append({
            "role": "user",
            "content": "你上一次的输出不是合法 JSON。请严格只输出符合约定结构的 JSON，不要输出其他任何内容。",
        })
        raw = _post_chat(messages)
        result = _extract_json(raw)

    result, warnings = _validate_result(result)
    if warnings:
        # 透出校验告警，便于前端提示与问题回溯；无异常时不改变原有返回结构
        result["warnings"] = warnings
    return result


GENERATION_ANGLES = (
    "更换数字与数据组合，保持运算关系不变",
    "把题目情境换成生活购物/超市结账",
    "把题目情境换成校园里的图书角、运动会或班级活动",
    "反过来已知结果，求原来的条件",
    "把题目情境换成图形、测量或动手操作",
    "在原题基础上增加一个相关的小步骤，做成综合题",
    "换成判断、选择或说理表述的设问方式",
    "调整题目的已知与所求顺序，改变提问角度",
)

GENERATE_PROMPT_TEMPLATE = """你是一名经验丰富、善于因材施教的中小学{grade}{subject}老师。
学生做错了下面这道题，请围绕同一个知识点，为他出一道「同类型的新题」用于检验掌握情况。{scope}

【学生做错的原题】
{question}

【原题知识点】{knowledge_point}
【原题参考答案】{original_answer}
【原题解析】{original_analysis}
【学生当时的错误原因】{error_reason}

【知识库检索到的参考资料】（仅作教材表述与难度参考；如果资料内容与原题知识点不一致，一律以原题和【原题知识点】为准，严禁跨知识点出题）
{context}

【此前已经生成过的同类题目】（本次新题必须与这些题目明显不同：更换数字、情境、称呼或设问方式，不得照抄或只改标点）
{avoid_questions}

本次出题的变式角度提示：{angle}（可灵活运用，但必须保证与原题、历史题目都不相同）

出题要求：
1. 必须与原题考查同一个知识点、同一种题型和解题方法，难度相当，不超纲；新题的知识点必须与原题知识点一致，不能换成其他知识点；
2. 必须更换数字、情境或表述方式，不能照抄原题，也不能与上面「已生成过的同类题目」重复或只微调数字；
3. 若生成选择题，四个选项必须完整、互不矛盾且至少有一个正确答案，答案与选项一致；
4. 题目、选项、答案、解析全部使用学生能直接看懂的纯文本：分数写成 3/2，根号写成 √2，平方写成 x²，角写成 ∠，乘除写成 × ÷；禁止使用任何 LaTeX 或 Markdown 公式标记（不要出现美元符号、反斜杠命令、公式定界符）；
5. 题目表述清晰、条件完整，答案唯一且便于判分；
6. 只输出 JSON，不要输出任何额外文字，JSON 结构如下：
{{
  "question": "新题目内容（如为选择题，选项直接写在题干后面）",
  "answer": "参考答案，含关键步骤",
  "analysis": "解题思路与易错点提示",
  "knowledge_point": "本题考查的知识点（必须与原题知识点一致）",
  "mistake_score": "若做错这道题的错题评分（1-10 的整数，综合难度与重要性）"
}}"""


def _format_contexts(contexts: list) -> str:
    """把 RAG 召回结果拼成提示词里的参考资料段。"""
    if not contexts:
        return "（知识库未检索到相关资料，请依据你的学科知识谨慎出题并在解析中注明）"
    blocks = []
    for idx, item in enumerate(contexts, 1):
        blocks.append(
            f"[资料{idx}] 来源：《{item['doc_name']}》（相关度 {item['score']}）\n"
            f"{item['content']}"
        )
    return "\n\n".join(blocks)


def generate_similar_question(subject: str, grade: str, question: str, contexts: list,
                              knowledge_point: str = "", error_reason: str = "",
                              stage: str = "", textbook_version: str = "",
                              region: str = "", avoid_questions: list = None,
                              original_answer: str = "",
                              original_analysis: str = "") -> dict:
    """AI 出题：依据学生的错题生成同知识点、同题型的新题。

    avoid_questions 为此前已经生成过的同类题目，会注入提示词避免重复；
    original_answer / original_analysis 帮助模型准确理解原题，防止跨知识点出题。
    每次调用还会随机挑选一个「变式角度」并提高采样温度，保证题目有变化。
    返回 {"question", "answer", "analysis", "knowledge_point", "mistake_score"}。
    answer 是否下发给前端由接口层控制（默认不下发，避免学生提前看到答案）。
    """
    question = (question or "").strip()
    if not question:
        raise LLMError("原题内容为空，无法出题。")

    avoid = [str(q).strip() for q in (avoid_questions or []) if str(q).strip()]
    if avoid:
        avoid_text = "\n".join(f"{idx}. {q}" for idx, q in enumerate(avoid[-6:], 1))
    else:
        avoid_text = "（暂无，但请务必变换数字与情境）"

    prompt = GENERATE_PROMPT_TEMPLATE.format(
        grade=grade or "中小学",
        subject=subject or "综合",
        scope=_build_scope(stage, textbook_version, region),
        question=question,
        knowledge_point=knowledge_point or "（原题未标注，请自行判断）",
        original_answer=original_answer or "（未记录）",
        original_analysis=original_analysis or "（未记录）",
        error_reason=error_reason or "（未记录）",
        context=_format_contexts(contexts),
        avoid_questions=avoid_text,
        angle=random.choice(GENERATION_ANGLES),
    )
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]

    raw = _post_chat(messages, timeout=90, temperature=1.0)
    try:
        result = _extract_json(raw)
    except Exception:
        # 与批改一致：容错重试一次，明确要求只输出 JSON
        messages.append({"role": "assistant", "content": raw})
        messages.append({
            "role": "user",
            "content": "你上一次的输出不是合法 JSON。请严格只输出符合约定结构的 JSON，不要输出其他任何内容。",
        })
        raw = _post_chat(messages, timeout=90, temperature=1.0)
        result = _extract_json(raw)

    if not isinstance(result, dict):
        raise LLMError("AI 出题结果格式异常，请稍后重试。")
    new_question = str(result.get("question") or "").strip()
    if not new_question:
        raise LLMError("AI 未能生成有效题目，请稍后重试。")
    return {
        "question": plain_math_text(new_question),
        "answer": plain_math_text(str(result.get("answer") or "").strip()),
        "analysis": plain_math_text(str(result.get("analysis") or "").strip()),
        "knowledge_point": plain_math_text(
            str(result.get("knowledge_point") or knowledge_point or "").strip()
        ),
        "mistake_score": normalize_mistake_score(result.get("mistake_score")),
    }


def llm_status() -> dict:
    settings = config.load_settings()
    return {
        "configured": bool(settings.get("deepseek_api_key")),
        "model": settings.get("deepseek_model"),
        "base_url": settings.get("deepseek_base_url"),
    }
