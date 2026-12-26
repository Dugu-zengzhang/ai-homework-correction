# -*- coding: utf-8 -*-
"""智能复习计划集成测试：/api/review/plan、/api/review/paper、SM-2 练习调度。"""
import datetime
import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))


def j(body):
    return body.get_json(silent=True) or {}


def _user_id(db_path, username):
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT id FROM users WHERE username=?", (username,)
    ).fetchone()
    conn.close()
    return row[0] if row else None


def _insert_mistake(db_path, user_id, subject="数学", kp="分数加法", score=5,
                    mastered=0, created_at=None, question="1/2 + 1/3 = ?"):
    now = created_at or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    flag = 1 if mastered else 0
    cur = conn.execute(
        "INSERT INTO mistakes (user_id, subject, grade, stage, textbook_version,"
        " question, student_answer, correct_answer, knowledge_point, error_reason,"
        " analysis, image_path, mastered, passed_original, passed_similar,"
        " mistake_score, source, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'homework',?)",
        (user_id, subject, "一年级上", "小学", "人教版",
         question, "1/2", "5/6", kp, "通分错误", "通分后相加得 5/6",
         None, mastered, flag, flag, score, now),
    )
    mistake_id = cur.lastrowid
    conn.commit()
    conn.close()
    return mistake_id


class TestReviewPlan:
    @pytest.mark.integration
    def test_plan_requires_auth(self, client):
        resp = client.get("/api/review/plan")
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_plan_empty_for_new_user(self, client, student_headers):
        resp = client.get("/api/review/plan", headers=student_headers)
        assert resp.status_code == 200 and j(resp)["code"] == 0
        data = j(resp)["data"]
        assert data["total"] == 0 and data["due_now"] == 0
        assert len(data["forecast"]) == 7 and len(data["curve"]) == 15

    @pytest.mark.integration
    def test_plan_includes_all_mistakes_with_breakdown(self, client, student_headers,
                                                       sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "student")
        _insert_mistake(db_path, uid, kp="分数加法", score=9)
        _insert_mistake(db_path, uid, kp="几何图形", score=4)
        _insert_mistake(db_path, uid, kp="已掌握知识点", score=8, mastered=1)

        resp = client.get("/api/review/plan", headers=student_headers)
        data = j(resp)["data"]
        assert data["total"] == 3
        assert data["unmastered"] == 2 and data["mastered"] == 1
        assert data["due_now"] == 3
        assert data["knowledge_point_count"] == 3
        assert len(data["top"]) == 3
        assert data["top"][0]["mistake_score"] == 9

    @pytest.mark.integration
    def test_plan_filters_by_subject(self, client, student_headers, sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "student")
        _insert_mistake(db_path, uid, subject="数学")
        _insert_mistake(db_path, uid, subject="语文", kp="阅读理解")

        resp = client.get("/api/review/plan?subject=语文", headers=student_headers)
        data = j(resp)["data"]
        assert data["total"] == 1
        assert data["top"][0]["subject"] == "语文"

    @pytest.mark.integration
    def test_plan_isolation_between_users(self, client, student_headers,
                                          alice_headers, sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        _insert_mistake(db_path, _user_id(db_path, "student"))
        resp = client.get("/api/review/plan", headers=alice_headers)
        assert j(resp)["data"]["total"] == 0


class TestReviewPaper:
    @pytest.mark.integration
    def test_paper_requires_auth(self, client):
        resp = client.post("/api/review/paper", json={"count": 3})
        assert resp.status_code == 401

    @pytest.mark.integration
    def test_paper_selects_by_algorithm_and_orders_easy_to_hard(
        self, client, student_headers, sandbox_config
    ):
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "student")
        _insert_mistake(db_path, uid, kp="分数加法", score=10, question="难题")
        _insert_mistake(db_path, uid, kp="几何图形", score=2, question="简单题")
        _insert_mistake(db_path, uid, kp="方程", score=6, question="中等题")
        _insert_mistake(db_path, uid, kp="已掌握", score=10, mastered=1)

        resp = client.post("/api/review/paper", headers=student_headers,
                           json={"count": 3})
        data = j(resp)["data"]
        assert data["count"] == 3
        assert data["available"] == 4          # 已掌握错题也纳入调度（巩固复习）
        assert data["coverage"] == 3           # 三个不同知识点全部覆盖
        scores = [it["mistake_score"] for it in data["items"]]
        assert scores == sorted(scores)        # 由易到难
        for it in data["items"]:
            assert "correct_answer" not in it and "analysis" not in it
            assert it["priority"] >= 0 and 0 <= it["retention"] <= 100
            assert it["reason"]
            assert "mastered" in it

    @pytest.mark.integration
    def test_paper_count_and_filters(self, client, student_headers, sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "student")
        for i in range(6):
            _insert_mistake(db_path, uid, kp=f"知识点{i}", score=5)
        _insert_mistake(db_path, uid, subject="英语", kp="时态", score=5)

        resp = client.post("/api/review/paper", headers=student_headers,
                           json={"count": 2, "subject": "英语"})
        data = j(resp)["data"]
        assert data["count"] == 1
        assert data["available"] == 1
        assert data["items"][0]["subject"] == "英语"

        resp2 = client.post("/api/review/paper", headers=student_headers,
                            json={"count": 4})
        assert j(resp2)["data"]["count"] == 4

    @pytest.mark.integration
    def test_paper_clamps_count(self, client, student_headers, sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "student")
        _insert_mistake(db_path, uid)
        resp = client.post("/api/review/paper", headers=student_headers,
                           json={"count": 999})
        assert j(resp)["data"]["count"] == 1
        resp = client.post("/api/review/paper", headers=student_headers,
                           json={"count": "abc"})
        assert resp.status_code == 200 and j(resp)["code"] == 0


class TestSM2Practice:
    def _mock_llm(self, monkeypatch, is_correct):
        payload = {
            "score": "100",
            "overall_comment": "ok",
            "questions": [{
                "question": "1/2 + 1/3 = ?", "student_answer": "5/6",
                "is_correct": is_correct, "score": "100",
                "correct_answer": "5/6", "error_reason": None,
                "knowledge_point": "分数加法", "analysis": "通分后相加。",
            }],
        }
        import llm_service
        monkeypatch.setattr(llm_service, "_post_chat",
                            lambda *a, **k: json.dumps(payload, ensure_ascii=False))

    @pytest.mark.integration
    def test_practice_correct_updates_sm2_schedule(self, client, student_headers,
                                                   sandbox_config, monkeypatch):
        self._mock_llm(monkeypatch, True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path, "student"))

        resp = client.post(f"/api/mistakes/{mid}/practice",
                           headers=student_headers, json={"answer": "5/6"})
        data = j(resp)["data"]
        assert data["is_correct"] is True
        assert data["next_review_at"] and data["interval_days"] == 1.0
        assert data["schedule"]["ease_factor"] == pytest.approx(2.6)

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT mastered, review_count, correct_count, streak, ease_factor,"
            " interval_days, last_review_at, next_review_at, passed_original,"
            " passed_similar FROM mistakes WHERE id=?",
            (mid,),
        ).fetchone()
        conn.close()
        assert row[0] == 0                 # 答对原题仅完成第一步，需再答对同类新题才自动掌握
        assert row[1] == 1 and row[2] == 1 and row[3] == 1
        assert row[4] == pytest.approx(2.6)
        assert row[5] == 1.0
        assert row[6] and row[7]
        assert row[8] == 1 and row[9] == 0
        assert data["mastered"] is False

    @pytest.mark.integration
    def test_practice_wrong_resets_streak(self, client, student_headers,
                                          sandbox_config, monkeypatch):
        self._mock_llm(monkeypatch, False)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path, "student"))
        # 模拟此前已连续答对 2 次（间隔 6 天）
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE mistakes SET review_count=2, correct_count=2, streak=2,"
            " ease_factor=2.7, interval_days=6 WHERE id=?", (mid,)
        )
        conn.commit()
        conn.close()

        resp = client.post(f"/api/mistakes/{mid}/practice",
                           headers=student_headers, json={"answer": "1/2"})
        data = j(resp)["data"]
        assert data["is_correct"] is False
        assert data["interval_days"] == 1.0

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT mastered, review_count, correct_count, streak, ease_factor,"
            " interval_days FROM mistakes WHERE id=?", (mid,)
        ).fetchone()
        conn.close()
        assert row[0] == 0
        assert row[1] == 3 and row[2] == 2 and row[3] == 0
        assert row[4] == pytest.approx(2.38)
        assert row[5] == 1.0

    @pytest.mark.integration
    def test_practice_wrong_unmarks_mastered(self, client, student_headers,
                                             sandbox_config, monkeypatch):
        self._mock_llm(monkeypatch, False)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path, "student"), mastered=1)
        resp = client.post(f"/api/mistakes/{mid}/practice",
                           headers=student_headers, json={"answer": "1/2"})
        assert j(resp)["data"]["mastered"] is False
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT mastered, passed_original, passed_similar FROM mistakes WHERE id=?",
            (mid,),
        ).fetchone()
        conn.close()
        assert row == (0, 0, 1)

    @pytest.mark.integration
    def test_legacy_rows_get_default_schedule(self, client, admin_headers,
                                              sandbox_config):
        """旧库迁移回填：未设置复习字段的错题在查询时按默认值参与算法。"""
        db_path = str(sandbox_config["DB_PATH"])
        uid = _user_id(db_path, "admin")
        _insert_mistake(db_path, uid)
        conn = sqlite3.connect(db_path)
        conn.execute(
            "UPDATE mistakes SET review_count=NULL, ease_factor=NULL, interval_days=NULL"
            " WHERE user_id=?", (uid,)
        )
        conn.commit()
        conn.close()
        # 重新执行迁移应幂等回填
        import app as app_module
        conn = sqlite3.connect(db_path)
        app_module._migrate_db(conn)
        conn.commit()
        row = conn.execute(
            "SELECT review_count, ease_factor FROM mistakes WHERE user_id=?", (uid,)
        ).fetchone()
        conn.close()
        assert row[0] == 0 and row[1] == pytest.approx(2.5)

        resp = client.get("/api/review/plan", headers=admin_headers)
        assert resp.status_code == 200 and j(resp)["data"]["total"] == 1
