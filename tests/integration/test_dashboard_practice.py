# -*- coding: utf-8 -*-
"""新增功能集成测试：管理员数据看板 + 错题 AI 重练。"""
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


def _insert_mistake(db_path, user_id, subject="数学", question="1+1=?", correct="2"):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        "INSERT INTO mistakes (user_id, record_id, subject, grade, stage,"
        " textbook_version, question, student_answer, correct_answer,"
        " knowledge_point, error_reason, analysis, image_path, mastered, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
        (user_id, None, subject, "一年级上", "小学", "人教版",
         question, "3", correct, "加法", "算错了", "1+1=2", None, now),
    )
    mistake_id = cur.lastrowid
    conn.commit()
    conn.close()
    return mistake_id


# =====================================================================
# 数据看板
# =====================================================================
class TestDashboard:
    @pytest.mark.integration
    def test_dashboard_student_forbidden(self, client, student_headers):
        resp = client.get("/api/stats/dashboard", headers=student_headers)
        assert resp.status_code == 403
        assert j(resp)["code"] == 403

    @pytest.mark.integration
    def test_dashboard_admin_returns_aggregates(self, client, admin_headers,
                                               sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO records (user_id, subject, grade, stage, textbook_version,"
            " region, image_path, question_text, score, result_json, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (_user_id(db_path, "student"), "数学", "一年级上", "小学", "人教版",
             "福建省", None, "1+1=?", "85", "{}", now),
        )
        conn.commit()
        conn.close()
        _insert_mistake(db_path, _user_id(db_path, "student"))

        resp = client.get("/api/stats/dashboard", headers=admin_headers)
        assert resp.status_code == 200 and j(resp)["code"] == 0
        data = j(resp)["data"]
        assert data["user_count"] == 4  # admin / student / alice / bob
        assert data["record_count"] == 1
        assert data["mistake_count"] == 1
        assert data["mastered_count"] == 0
        assert data["mastery_rate"] == 0
        assert data["avg_score"] == 85.0
        assert data["record_subjects"] == [{"subject": "数学", "count": 1}]
        assert data["mistake_subjects"] == [{"subject": "数学", "count": 1}]
        assert data["recent_7d"][-1]["count"] == 1


# =====================================================================
# 错题 AI 重练
# =====================================================================
class TestMistakePractice:
    def _mock_llm(self, monkeypatch, is_correct):
        payload = {
            "score": "100",
            "overall_comment": "很好，已经掌握了。",
            "questions": [{
                "question": "1+1=?",
                "student_answer": "2",
                "is_correct": is_correct,
                "score": "100",
                "correct_answer": "2",
                "error_reason": None,
                "knowledge_point": "加法",
                "analysis": "1+1=2。",
            }],
        }
        import llm_service
        monkeypatch.setattr(llm_service, "_post_chat",
                            lambda *a, **k: json.dumps(payload, ensure_ascii=False))
        return payload

    @pytest.mark.integration
    def test_practice_correct_only_marks_original_passed(self, client, student_headers,
                                                         sandbox_config, monkeypatch):
        """答对原题只是第一步：还需答对 1 道同类新题才会自动标记为已掌握。"""
        self._mock_llm(monkeypatch, True)
        db_path = str(sandbox_config["DB_PATH"])
        mistake_id = _insert_mistake(db_path, _user_id(db_path, "student"))

        resp = client.post(f"/api/mistakes/{mistake_id}/practice",
                           headers=student_headers,
                           json={"answer": "2"})
        assert resp.status_code == 200 and j(resp)["code"] == 0
        data = j(resp)["data"]
        assert data["is_correct"] is True
        assert data["mastered"] is False
        assert data["passed_original"] is True
        assert data["passed_similar"] is False

        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT mastered, passed_original, passed_similar FROM mistakes WHERE id=?",
            (mistake_id,),
        ).fetchone()
        conn.close()
        assert row[0] == 0 and row[1] == 1 and row[2] == 0

    @pytest.mark.integration
    def test_practice_wrong_keeps_unmastered(self, client, student_headers,
                                             sandbox_config, monkeypatch):
        self._mock_llm(monkeypatch, False)
        db_path = str(sandbox_config["DB_PATH"])
        mistake_id = _insert_mistake(db_path, _user_id(db_path, "student"))

        resp = client.post(f"/api/mistakes/{mistake_id}/practice",
                           headers=student_headers,
                           json={"answer": "3"})
        data = j(resp)["data"]
        assert data["is_correct"] is False
        assert data["mastered"] is False

    @pytest.mark.integration
    def test_practice_requires_empty_answer(self, client, student_headers,
                                            sandbox_config):
        mistake_id = _insert_mistake(
            str(sandbox_config["DB_PATH"]), _user_id(str(sandbox_config["DB_PATH"]), "student")
        )
        resp = client.post(f"/api/mistakes/{mistake_id}/practice",
                           headers=student_headers, json={"answer": "  "})
        assert j(resp)["code"] != 0

    @pytest.mark.integration
    def test_practice_other_user_forbidden(self, client, student_headers,
                                           alice_headers, sandbox_config):
        db_path = str(sandbox_config["DB_PATH"])
        mistake_id = _insert_mistake(db_path, _user_id(db_path, "student"))
        resp = client.post(f"/api/mistakes/{mistake_id}/practice",
                           headers=alice_headers, json={"answer": "2"})
        assert resp.status_code == 403
