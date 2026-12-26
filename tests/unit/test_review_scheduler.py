# -*- coding: utf-8 -*-
"""智能复习调度算法单元测试（纯算法：遗忘曲线 / SM-2 / 贪心组卷 / 计划总览）。"""
import math
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

import review_scheduler as rs  # noqa: E402


NOW = datetime(2026, 12, 20, 10, 0, 0)


def _item(**kw):
    base = {
        "id": 1, "subject": "数学", "knowledge_point": "分数加法",
        "question": "1/2 + 1/3 = ?", "mistake_score": 5, "created_at": NOW,
    }
    base.update(kw)
    return base


# ========================= 遗忘曲线模型 =========================

class TestForgettingCurve:
    @pytest.mark.unit
    def test_retention_starts_at_one_then_decays_exponentially(self):
        state = rs.normalize_state(_item(created_at=NOW), NOW)
        assert rs.retention(state, NOW) == pytest.approx(1.0)
        # 新错题稳定度 S=0.5 天：1 天后 R = exp(-2)
        assert rs.retention(state, NOW + timedelta(days=1)) == pytest.approx(
            math.exp(-2), rel=1e-3
        )

    @pytest.mark.unit
    def test_retention_uses_interval_after_review(self):
        state = rs.normalize_state(
            _item(review_count=2, interval_days=6, last_review_at=NOW), NOW
        )
        # 稳定度 S = interval = 6 天，3 天后 R = exp(-0.5)
        assert rs.retention(state, NOW + timedelta(days=3)) == pytest.approx(
            math.exp(-0.5), rel=1e-3
        )

    @pytest.mark.unit
    def test_mastery_combines_accuracy_and_retention(self):
        state = rs.normalize_state(
            _item(review_count=2, correct_count=2, interval_days=6,
                  last_review_at=NOW), NOW
        )
        # 平滑正确率 = (2+1)/(2+2) = 0.75；刚复习保持率 1 → 0.75
        assert rs.mastery(state, NOW) == pytest.approx(0.75, rel=1e-3)

    @pytest.mark.unit
    def test_due_and_overdue(self):
        fresh = rs.normalize_state(_item(), NOW)
        assert rs.is_due(fresh, NOW) is True
        assert rs.overdue_days(fresh, NOW) == 0

        future = rs.normalize_state(
            _item(next_review_at=NOW + timedelta(days=3)), NOW
        )
        assert rs.is_due(future, NOW) is False
        assert rs.overdue_days(future, NOW) == 0

        overdue = rs.normalize_state(
            _item(next_review_at=NOW - timedelta(days=2, hours=12)), NOW
        )
        assert rs.is_due(overdue, NOW) is True
        assert rs.overdue_days(overdue, NOW) == pytest.approx(2.5, rel=1e-3)


# ========================= SM-2 间隔重复 =========================

class TestSM2:
    @pytest.mark.unit
    def test_correct_sequence_intervals_1_6_then_ease_product(self):
        state = {}
        # 第 1 次答对：间隔 1 天，EF 2.5 → 2.6
        r1 = rs.review_outcome_update(state, True, now=NOW)
        assert r1["streak"] == 1 and r1["interval_days"] == 1.0
        assert r1["ease_factor"] == pytest.approx(2.6)
        assert r1["next_review_at"] == (NOW + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        assert r1["review_count"] == 1 and r1["correct_count"] == 1

        # 第 2 次答对：间隔 6 天，EF 2.7
        r2 = rs.review_outcome_update(r1, True, now=NOW)
        assert r2["streak"] == 2 and r2["interval_days"] == 6.0
        assert r2["ease_factor"] == pytest.approx(2.7)

        # 第 3 次答对：间隔 = 6 × 2.7 = 16.2 天，EF 封顶 2.8
        r3 = rs.review_outcome_update(r2, True, now=NOW)
        assert r3["streak"] == 3 and r3["interval_days"] == pytest.approx(16.2)
        assert r3["ease_factor"] == pytest.approx(2.8)

    @pytest.mark.unit
    def test_wrong_resets_streak_and_shrinks_ease(self):
        prev = {"streak": 3, "interval_days": 16.2, "ease_factor": 2.8,
                "review_count": 3, "correct_count": 3}
        r = rs.review_outcome_update(prev, False, now=NOW)
        assert r["streak"] == 0
        assert r["interval_days"] == 1.0
        assert r["review_count"] == 4 and r["correct_count"] == 3
        # EF 惩罚：2.8 - (0.1 - (5-2)*(0.08+(5-2)*0.02)) = 2.8 - 0.32 = 2.48
        assert r["ease_factor"] == pytest.approx(2.48)

    @pytest.mark.unit
    def test_ease_factor_clamped_between_bounds(self):
        # 连续答错：EF 下界 1.3
        state = {}
        for _ in range(20):
            state = rs.review_outcome_update(state, False, now=NOW)
        assert state["ease_factor"] == pytest.approx(1.3)

        # 连续答对：EF 上界 2.8
        state = {}
        for _ in range(20):
            state = rs.review_outcome_update(state, True, now=NOW)
        assert state["ease_factor"] == pytest.approx(2.8)
        # 间隔不超过上限 180 天
        assert state["interval_days"] <= rs.MAX_INTERVAL_DAYS


# ========================= 优先级评分 =========================

class TestPriority:
    @pytest.mark.unit
    def test_forgetting_increases_priority(self):
        fresh = rs.normalize_state(_item(knowledge_point="加法"), NOW)
        stale = rs.normalize_state(_item(knowledge_point="加法",
                                         created_at=NOW - timedelta(days=3)), NOW)
        assert rs.priority_score(stale, NOW) > rs.priority_score(fresh, NOW)

    @pytest.mark.unit
    def test_high_score_mistake_ranks_higher(self):
        low = rs.normalize_state(_item(mistake_score=2), NOW)
        high = rs.normalize_state(_item(mistake_score=10), NOW)
        assert rs.priority_score(high, NOW) > rs.priority_score(low, NOW)

    @pytest.mark.unit
    def test_priority_within_0_100(self):
        for score in (1, 5, 10):
            for age in (0, 1, 10):
                state = rs.normalize_state(
                    _item(mistake_score=score, created_at=NOW - timedelta(days=age)), NOW
                )
                p = rs.priority_score(state, NOW)
                assert 0.0 <= p <= 100.0

    @pytest.mark.unit
    def test_reason_mentions_dominant_factor(self):
        overdue = rs.normalize_state(
            _item(next_review_at=NOW - timedelta(days=3), last_review_at=NOW - timedelta(days=10),
                  interval_days=6, review_count=1), NOW
        )
        assert "逾期" in rs.explain_reason(overdue, NOW)

        weak = rs.normalize_state(_item(created_at=NOW - timedelta(days=2)), NOW)
        assert "记忆保持率" in rs.explain_reason(weak, NOW)


# ========================= 贪心组卷 =========================

class TestBuildReviewPaper:
    @pytest.mark.unit
    def test_respects_count_and_empty_input(self):
        assert rs.build_review_paper([], 5, now=NOW) == []
        items = [_item(id=i, knowledge_point=f"知识点{i}") for i in range(1, 8)]
        picked = rs.build_review_paper(items, 3, now=NOW)
        assert len(picked) == 3

    @pytest.mark.unit
    def test_coverage_bonus_prefers_new_knowledge_point(self):
        # 两道同知识点（优先级略高）+ 一道新知识点（优先级略低）→ 应覆盖新知识点
        items = [
            _item(id=1, knowledge_point="分数加法", mistake_score=9),
            _item(id=2, knowledge_point="分数加法", mistake_score=9),
            _item(id=3, knowledge_point="几何图形", mistake_score=8),
        ]
        picked = rs.build_review_paper(items, 2, now=NOW)
        kps = {p["knowledge_point"] for p in picked}
        assert kps == {"分数加法", "几何图形"}

    @pytest.mark.unit
    def test_subject_balance_avoids_same_subject_crowding(self):
        items = [
            _item(id=1, subject="数学", knowledge_point="代数", mistake_score=6),
            _item(id=2, subject="数学", knowledge_point="几何", mistake_score=6),
            _item(id=3, subject="语文", knowledge_point="阅读", mistake_score=6),
        ]
        picked = rs.build_review_paper(items, 2, now=NOW)
        subjects = {p["subject"] for p in picked}
        assert subjects == {"数学", "语文"}

    @pytest.mark.unit
    def test_output_sorted_easy_to_hard(self):
        items = [
            _item(id=1, knowledge_point="a", mistake_score=10),
            _item(id=2, knowledge_point="b", mistake_score=2),
            _item(id=3, knowledge_point="c", mistake_score=6),
        ]
        picked = rs.build_review_paper(items, 3, now=NOW)
        scores = [p["mistake_score"] for p in picked]
        assert scores == sorted(scores) == [2, 6, 10]

    @pytest.mark.unit
    def test_each_item_has_algorithm_metadata(self):
        picked = rs.build_review_paper([_item()], 1, now=NOW)
        one = picked[0]
        for key in ("priority", "retention", "mastery", "reason", "is_due", "next_review_at"):
            assert key in one

    @pytest.mark.unit
    def test_public_paper_items_hide_answers(self):
        raw = _item(id=9, correct_answer="5/6", analysis="通分后相加", student_answer="1")
        picked = rs.build_review_paper([raw], 1, now=NOW)
        pub = rs.public_paper_items(picked)[0]
        assert "correct_answer" not in pub and "analysis" not in pub
        assert pub["id"] == 9 and "priority" in pub


# ========================= 计划总览 =========================

class TestPlanSummary:
    @pytest.mark.unit
    def test_empty_plan_shape(self):
        summary = rs.plan_summary([], now=NOW)
        assert summary["total"] == 0 and summary["due_now"] == 0
        assert len(summary["forecast"]) == 7
        assert len(summary["curve"]) == 15
        assert summary["top"] == []

    @pytest.mark.unit
    def test_forecast_and_curve(self):
        items = [
            _item(id=1, created_at=NOW),                                   # 今天到期
            _item(id=2, created_at=NOW, next_review_at=NOW + timedelta(days=2)),  # 2 天后
            _item(id=3, created_at=NOW, next_review_at=NOW - timedelta(days=1)),  # 逾期 → 今天
        ]
        summary = rs.plan_summary(items, now=NOW)
        assert summary["total"] == 3
        assert summary["due_now"] == 2
        assert summary["forecast"][0]["count"] == 2
        assert summary["forecast"][2]["count"] == 1
        # 曲线单调不增，且第 0 天等于平均保持率
        curve = [c["retention"] for c in summary["curve"]]
        assert all(curve[i] >= curve[i + 1] for i in range(len(curve) - 1))
        assert summary["avg_retention"] == pytest.approx(curve[0], abs=0.2)

    @pytest.mark.unit
    def test_top_sorted_by_priority(self):
        items = [
            _item(id=1, mistake_score=2),
            _item(id=2, mistake_score=10, created_at=NOW - timedelta(days=3)),
            _item(id=3, mistake_score=6),
        ]
        summary = rs.plan_summary(items, now=NOW, top_n=2)
        assert len(summary["top"]) == 2
        assert summary["top"][0]["id"] == 2
        assert summary["top"][0]["priority"] >= summary["top"][1]["priority"]


# ========================= 知识点归一化 =========================

class TestKnowledgeTokens:
    @pytest.mark.unit
    def test_split_and_normalize(self):
        assert rs.normalize_knowledge_point(" 分数加法，约分 ") == "分数加法,约分"
        assert rs.normalize_knowledge_point("") == "未标注"
        tokens = rs.knowledge_tokens("分数加法、约分；通分")
        assert tokens == {"分数加法", "约分", "通分"}

    @pytest.mark.unit
    def test_empty_tokens_fallback(self):
        assert rs.knowledge_tokens(None) == {"未标注"}
        assert rs.knowledge_tokens("  ") == {"未标注"}
