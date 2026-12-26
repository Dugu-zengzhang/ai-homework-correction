# -*- coding: utf-8 -*-
"""智能复习调度算法模块（艾宾浩斯遗忘曲线 + SM-2 间隔重复 + 贪心组卷）。

本模块只包含纯算法函数（不访问数据库、不发起网络请求），便于单元测试与复用：

1. 记忆保持率估计（遗忘曲线）：R(t) = exp(-t / S)
   t 为距上次复习（未复习过则取入库时间）的天数，S 为记忆稳定度（天）。
2. SM-2 间隔重复调度：根据每次作答结果更新难度因子 EF、复习间隔 I 与下次复习时间。
3. 智能组卷：多因子优先级评分 + 带知识点覆盖增益与学科均衡的贪心选择，
   最后按错题评分由易到难排序形成难度梯度。
"""
import math
import re
from datetime import datetime, timedelta

DEFAULT_EASE = 2.5
MIN_EASE = 1.3
MAX_EASE = 2.8
MAX_INTERVAL_DAYS = 180.0
FRESH_STABILITY_DAYS = 0.5  # 尚未复习过的新错题：记忆稳定度仅 0.5 天

# 复习优先级权重（合计 1.0）
PRIORITY_WEIGHTS = {
    "forgetting": 0.45,     # 遗忘风险：1 - 当前记忆保持率
    "severity": 0.30,       # 错题严重度：mistake_score / 10
    "error_history": 0.15,  # 历史错误率：1 - 平滑正确率
    "overdue": 0.10,        # 逾期程度：min(1, 逾期天数 / 7)
}
COVERAGE_BONUS = 0.35          # 知识点覆盖增益系数
SUBJECT_BALANCE_PENALTY = 0.15  # 同学科已选题数的均衡惩罚系数

_KP_SPLIT_RE = re.compile(r"[、,，;；/／|｜]+")
_WS_RE = re.compile(r"\s+")


# ========================= 基础工具 =========================

def parse_datetime(value):
    """解析数据库/前端传入的时间字符串，失败返回 None。"""
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def format_datetime(dt):
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _clamp(value, low, high):
    return max(low, min(high, value))


def _as_int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_knowledge_point(text):
    """知识点归一化：去空白、统一中英文标点；空值归为「未标注」。"""
    if not text:
        return "未标注"
    t = str(text).strip()
    t = t.replace("（", "(").replace("）", ")").replace("，", ",").replace("；", ";")
    t = _WS_RE.sub("", t)
    return t or "未标注"


def knowledge_tokens(knowledge_point):
    """把知识点拆分为归一化标签集合（按顿号/逗号/分号切分），用于覆盖率计算。"""
    if not knowledge_point:
        return {"未标注"}
    parts = [p for p in _KP_SPLIT_RE.split(str(knowledge_point)) if p and p.strip()]
    tokens = {normalize_knowledge_point(p).lower() for p in parts}
    tokens.discard("")
    return tokens or {"未标注"}


def normalize_state(item, now=None):
    """把错题行（数据库 Row 转成的 dict）标准化为调度状态。"""
    item = item or {}
    now = now or datetime.now()
    ease = _as_float(item.get("ease_factor"), DEFAULT_EASE)
    if ease <= 0:
        ease = DEFAULT_EASE
    return {
        "id": item.get("id"),
        "review_count": max(0, _as_int(item.get("review_count"), 0)),
        "correct_count": max(0, _as_int(item.get("correct_count"), 0)),
        "streak": max(0, _as_int(item.get("streak"), 0)),
        "ease_factor": _clamp(ease, MIN_EASE, MAX_EASE),
        "interval_days": max(0.0, _as_float(item.get("interval_days"), 0.0)),
        "last_review_at": parse_datetime(item.get("last_review_at")),
        "next_review_at": parse_datetime(item.get("next_review_at")),
        "created_at": parse_datetime(item.get("created_at")) or now,
        "mastered": bool(item.get("mastered")),
        "passed_original": _as_int(item.get("passed_original"), 0) == 1,
        "passed_similar": _as_int(item.get("passed_similar"), 0) == 1,
        "mistake_score": _clamp(_as_int(item.get("mistake_score"), 5), 1, 10),
        "subject": (str(item.get("subject") or "综合").strip()) or "综合",
        "knowledge_point": item.get("knowledge_point") or "",
        "question": item.get("question") or "",
        "source": item.get("source") or "homework",
    }


# ========================= 遗忘曲线模型 =========================

def memory_stability(state):
    """记忆稳定度 S（天）：复习过取当前排期间隔，新错题取 0.5 天。"""
    if state["review_count"] <= 0 or state["interval_days"] <= 0:
        return FRESH_STABILITY_DAYS
    return max(state["interval_days"], 1.0)


def retention(state, now=None):
    """艾宾浩斯遗忘曲线：距上次复习 t 天后的记忆保持率 R(t) = exp(-t / S)，取值 [0,1]。"""
    now = now or datetime.now()
    reference = state["last_review_at"] or state["created_at"] or now
    elapsed = max(0.0, (now - reference).total_seconds() / 86400.0)
    return _clamp(math.exp(-elapsed / memory_stability(state)), 0.0, 1.0)


def accuracy(state):
    """拉普拉斯平滑后的历史正确率：(correct + 1) / (review + 2)，避免 0 次作答时失真。"""
    return (state["correct_count"] + 1.0) / (state["review_count"] + 2.0)


def mastery(state, now=None):
    """综合掌握度 = 历史正确率 × (0.3 + 0.7 × 记忆保持率)，取值 [0,1]。"""
    return _clamp(accuracy(state) * (0.3 + 0.7 * retention(state, now)), 0.0, 1.0)


def is_due(state, now=None):
    """是否已到复习期（未排期的新错题视为立即到期）。"""
    now = now or datetime.now()
    if state["next_review_at"] is None:
        return True
    return state["next_review_at"] <= now


def overdue_days(state, now=None):
    """逾期天数（未到期或未排期返回 0）。"""
    now = now or datetime.now()
    if state["next_review_at"] is None:
        return 0.0
    delta = (now - state["next_review_at"]).total_seconds() / 86400.0
    return max(0.0, delta)


# ========================= 优先级评分 =========================

def priority_score(state, now=None):
    """复习优先级（0~100）：

    P = 100 × (0.45×遗忘风险 + 0.30×错题严重度 + 0.15×历史错误率 + 0.10×逾期程度)
    """
    now = now or datetime.now()
    forgetting = 1.0 - retention(state, now)
    severity = state["mistake_score"] / 10.0
    error_history = 1.0 - accuracy(state)
    overdue = min(1.0, overdue_days(state, now) / 7.0)
    raw = (
        PRIORITY_WEIGHTS["forgetting"] * forgetting
        + PRIORITY_WEIGHTS["severity"] * severity
        + PRIORITY_WEIGHTS["error_history"] * error_history
        + PRIORITY_WEIGHTS["overdue"] * overdue
    )
    return round(_clamp(raw, 0.0, 1.0) * 100.0, 1)


def explain_reason(state, now=None):
    """用一句话解释这道题为什么被排进复习计划。"""
    now = now or datetime.now()
    r_pct = int(round(retention(state, now) * 100))
    overdue = overdue_days(state, now)
    if overdue >= 1.0:
        return f"已到复习期且逾期 {int(overdue)} 天（预计记忆保持率 {r_pct}%）"
    if r_pct < 40:
        return f"记忆保持率仅 {r_pct}%，不复习很快就会遗忘"
    if state["review_count"] >= 2 and accuracy(state) < 0.5:
        return (f"反复出错（{state['correct_count']}/{state['review_count']} 次答对），"
                "需重点巩固")
    if state["mistake_score"] >= 8:
        return f"高难度错题（错题评分 {state['mistake_score']}/10）"
    if is_due(state, now):
        return "到达记忆复习期，趁热打铁巩固"
    return f"按遗忘曲线排期（预计保持率 {r_pct}%），提前复习更牢固"


# ========================= SM-2 间隔重复调度 =========================

def review_outcome_update(item, is_correct, now=None):
    """按 SM-2 算法根据本次作答结果计算新的调度状态。

    - 作答正确（quality = 5）：
        连续答对次数 streak + 1；间隔依次为 1 天 → 6 天 → 上次间隔 × EF（上限 180 天）
    - 作答错误（quality = 2）：
        streak 清零，间隔重置为 1 天（遗忘后需要重新巩固）
    - 难度因子 EF' = clamp(EF + 0.1 - (5-q)×(0.08 + (5-q)×0.02), 1.3, 2.8)
    返回可写回 mistakes 表的字段字典（时间为 "%Y-%m-%d %H:%M:%S" 字符串）。
    """
    now = now or datetime.now()
    state = normalize_state(item, now)
    quality = 5 if is_correct else 2
    ease = state["ease_factor"]

    review_count = state["review_count"] + 1
    correct_count = state["correct_count"] + (1 if is_correct else 0)
    if is_correct:
        streak = state["streak"] + 1
        if streak == 1:
            interval = 1.0
        elif streak == 2:
            interval = 6.0
        else:
            interval = min(
                MAX_INTERVAL_DAYS,
                max(1.0, round(state["interval_days"] * ease, 1)),
            )
    else:
        streak = 0
        interval = 1.0

    delta = 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)
    ease_new = _clamp(ease + delta, MIN_EASE, MAX_EASE)
    next_review = now + timedelta(days=interval)
    return {
        "review_count": review_count,
        "correct_count": correct_count,
        "streak": streak,
        "ease_factor": round(ease_new, 3),
        "interval_days": interval,
        "last_review_at": format_datetime(now),
        "next_review_at": format_datetime(next_review),
    }


# ========================= 智能组卷（贪心 + 覆盖增益） =========================

def _enrich(item, now):
    """给单道错题附加算法计算结果（优先级、保持率、掌握度、原因等）。"""
    state = normalize_state(item, now)
    r = retention(state, now)
    m = mastery(state, now)
    enriched = dict(item)
    enriched.update({
        "priority": priority_score(state, now),
        "retention": round(r * 100.0, 1),
        "mastery": round(m * 100.0, 1),
        "is_due": is_due(state, now),
        "overdue_days": round(overdue_days(state, now), 1),
        "review_count": state["review_count"],
        "correct_count": state["correct_count"],
        "streak": state["streak"],
        "ease_factor": state["ease_factor"],
        "interval_days": state["interval_days"],
        "last_review_at": format_datetime(state["last_review_at"]) if state["last_review_at"] else None,
        "next_review_at": format_datetime(state["next_review_at"]) if state["next_review_at"] else None,
        "mastered": state["mastered"],
        "passed_original": state["passed_original"],
        "passed_similar": state["passed_similar"],
        "mistake_score": state["mistake_score"],
        "subject": state["subject"],
        "reason": explain_reason(state, now),
    })
    return enriched


def build_review_paper(items, count, now=None):
    """贪心组卷：在候选错题中选出 count 道组成智能复习卷。

    每一步在剩余候选题中选择使下式最大者：
        value = priority × (1 + 0.35 × 新增知识点覆盖率) × 1 / (1 + 0.15 × 该学科已选数)
    其中「新增知识点覆盖率」为该题知识点中尚未被已选题覆盖的比例，
    从而在保证优先级的同时尽量覆盖更多知识点、并避免同一学科扎堆。
    选完后按错题评分由低到高排序（先易后难，形成难度梯度）。
    时间复杂度 O(K·N)，K 为题量、N 为候选数。
    """
    now = now or datetime.now()
    try:
        count = int(count or 5)
    except (TypeError, ValueError):
        count = 5
    count = max(1, count)

    candidates = [_enrich(it, now) for it in (items or [])]
    if not candidates:
        return []

    selected = []
    covered_tokens = set()
    subject_counts = {}
    remaining = candidates[:]

    while remaining and len(selected) < count:
        best_idx = 0
        best_value = -1.0
        for idx, cand in enumerate(remaining):
            tokens = knowledge_tokens(cand.get("knowledge_point"))
            uncovered = len(tokens - covered_tokens)
            gain = uncovered / float(len(tokens))
            subject = (cand.get("subject") or "综合").strip() or "综合"
            balance = 1.0 / (1.0 + SUBJECT_BALANCE_PENALTY * subject_counts.get(subject, 0))
            value = cand["priority"] * (1.0 + COVERAGE_BONUS * gain) * balance
            if value > best_value:
                best_value = value
                best_idx = idx
        chosen = remaining.pop(best_idx)
        selected.append(chosen)
        covered_tokens |= knowledge_tokens(chosen.get("knowledge_point"))
        subject = (chosen.get("subject") or "综合").strip() or "综合"
        subject_counts[subject] = subject_counts.get(subject, 0) + 1

    # 难度梯度：由易到难排序，同分按优先级降序
    selected.sort(key=lambda c: (c.get("mistake_score") or 5, -c["priority"]))
    return selected


def public_paper_items(selected):
    """把选中的题目裁剪为可下发给前端的字段（不含参考答案与解析）。"""
    out = []
    for c in selected or []:
        out.append({
            "id": c.get("id"),
            "subject": c.get("subject"),
            "grade": c.get("grade"),
            "knowledge_point": c.get("knowledge_point"),
            "question": c.get("question"),
            "mistake_score": c.get("mistake_score"),
            "source": c.get("source"),
            "priority": c.get("priority"),
            "retention": c.get("retention"),
            "mastery": c.get("mastery"),
            "is_due": c.get("is_due"),
            "overdue_days": c.get("overdue_days"),
            "review_count": c.get("review_count"),
            "interval_days": c.get("interval_days"),
            "next_review_at": c.get("next_review_at"),
            "mastered": bool(c.get("mastered")),
            "passed_original": bool(c.get("passed_original")),
            "passed_similar": bool(c.get("passed_similar")),
            "reason": c.get("reason"),
        })
    return out


def plan_summary(items, now=None, top_n=5):
    """生成复习计划总览：今日待复习数、平均保持率/掌握度、7 天复习量预测、14 天遗忘曲线、高优先题目。"""
    now = now or datetime.now()
    items = list(items or [])
    total = len(items)

    empty_curve = [
        {"day": d, "label": "今天" if d == 0 else f"+{d}天", "retention": 0.0}
        for d in range(15)
    ]
    empty_forecast = []
    for i in range(7):
        day = (now + timedelta(days=i)).date()
        label = "今天" if i == 0 else ("明天" if i == 1 else day.strftime("%m-%d"))
        empty_forecast.append({"date": day.strftime("%Y-%m-%d"), "label": label, "count": 0})
    if total == 0:
        return {
            "total": 0, "unmastered": 0, "mastered": 0, "due_now": 0,
            "avg_retention": 0.0, "avg_mastery": 0.0,
            "knowledge_point_count": 0, "forecast": empty_forecast,
            "curve": empty_curve, "top": [],
        }

    states = [normalize_state(it, now) for it in items]
    enriched = [_enrich(it, now) for it in items]

    avg_retention = round(sum(retention(s, now) for s in states) / total * 100.0, 1)
    avg_mastery = round(sum(mastery(s, now) for s in states) / total * 100.0, 1)
    due_now = sum(1 for s in states if is_due(s, now))
    mastered_count = sum(1 for s in states if s["mastered"])

    # 未来 7 天复习量预测：按 next_review_at 归入对应日期，已逾期归入今天
    forecast = [dict(f) for f in empty_forecast]
    for s in states:
        due_date = (s["next_review_at"] or now).date()
        idx = max(0, (due_date - now.date()).days)
        if idx < 7:
            forecast[idx]["count"] += 1

    # 未来 14 天遗忘曲线预测：按当前稳定度推演每天的平均记忆保持率
    curve = []
    for d in range(15):
        future = now + timedelta(days=d)
        avg = sum(retention(s, future) for s in states) / total * 100.0
        curve.append({
            "day": d,
            "label": "今天" if d == 0 else f"+{d}天",
            "retention": round(avg, 1),
        })

    tokens = set()
    for it in items:
        tokens |= knowledge_tokens(it.get("knowledge_point"))

    top = sorted(enriched, key=lambda c: -c["priority"])[:top_n]
    top_out = [{
        "id": c.get("id"),
        "subject": c.get("subject"),
        "knowledge_point": c.get("knowledge_point"),
        "question": c.get("question"),
        "mistake_score": c.get("mistake_score"),
        "priority": c["priority"],
        "retention": c["retention"],
        "is_due": c["is_due"],
        "mastered": bool(c.get("mastered")),
        "next_review_at": c["next_review_at"],
        "reason": c["reason"],
    } for c in top]

    return {
        "total": total,
        "unmastered": total - mastered_count,
        "mastered": mastered_count,
        "due_now": due_now,
        "avg_retention": avg_retention,
        "avg_mastery": avg_mastery,
        "knowledge_point_count": len(tokens),
        "forecast": forecast,
        "curve": curve,
        "top": top_out,
    }
