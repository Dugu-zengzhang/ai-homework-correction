# -*- coding: utf-8 -*-
"""掌握规则集成测试：答对原题 ＋ 答对 1 道同类新题，才能自动判定「已掌握」。

覆盖：
- 仅答对原题 → 未掌握（passed_original=1, passed_similar=0）
- 仅答对同类新题 → 未掌握（passed_original=0, passed_similar=1）
- 两项均通过（两种先后顺序）→ 自动 mastered=1
- 已掌握后原题答错 → 重置 passed_original 与 mastered
- 已掌握后同类新题答错 → 重置 passed_similar 与 mastered，且错题自动入库
- 手动 PUT mastered → 被拒绝
"""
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


def _insert_mistake(db_path, user_id):
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(db_path)
    cur = conn.execute(
        "INSERT INTO mistakes (user_id, subject, grade, stage, textbook_version,"
        " question, student_answer, correct_answer, knowledge_point, error_reason,"
        " analysis, image_path, mastered, passed_original, passed_similar,"
        " mistake_score, source, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0,0,0,5,'homework',?)",
        (user_id, "数学", "一年级上", "小学", "人教版",
         "1+1=?", "3", "2", "加法", "算错了", "1+1=2",
         None, now),
    )
    mid = cur.lastrowid
    conn.commit()
    conn.close()
    return mid


def _user_id(db_path, username="student"):
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT id FROM users WHERE username=?", (username,)
    ).fetchone()
    conn.close()
    return row[0]


def _flags(db_path, mid):
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT mastered, passed_original, passed_similar FROM mistakes WHERE id=?",
        (mid,),
    ).fetchone()
    conn.close()
    return tuple(row)


@pytest.fixture()
def mock_llm(monkeypatch):
    """按 is_correct 返回 AI 批改结果的 mock 工厂。"""
    import llm_service

    def _set(is_correct):
        payload = {
            "score": "100" if is_correct else "0",
            "overall_comment": "ok",
            "questions": [{
                "question": "同类新题",
                "student_answer": "1/2",
                "is_correct": is_correct,
                "score": "100" if is_correct else "0",
                "correct_answer": "1/2",
                "error_reason": None if is_correct else "计算错误",
                "knowledge_point": "加法",
                "analysis": "解析",
                "mistake_score": 6,
            }],
        }
        monkeypatch.setattr(
            llm_service, "_post_chat",
            lambda *a, **k: json.dumps(payload, ensure_ascii=False),
        )
        return payload

    return _set


def _practice(client, headers, mid, answer="2"):
    return j(client.post(f"/api/mistakes/{mid}/practice", headers=headers,
                         json={"answer": answer}))


def _check_similar(client, headers, mid, answer="1/2"):
    return j(client.post(f"/api/mistakes/{mid}/check-generated", headers=headers,
                         json={"question": "2+3=?", "answer": answer}))


class TestTwoStepMastery:
    @pytest.mark.integration
    def test_original_correct_alone_not_mastered(self, client, student_headers,
                                                 sandbox_config, mock_llm):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))

        data = _practice(client, student_headers, mid)["data"]
        assert data["is_correct"] is True
        assert data["mastered"] is False
        assert data["passed_original"] is True and data["passed_similar"] is False
        assert _flags(db_path, mid) == (0, 1, 0)

    @pytest.mark.integration
    def test_similar_correct_alone_not_mastered(self, client, student_headers,
                                                sandbox_config, mock_llm):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))

        data = _check_similar(client, student_headers, mid)["data"]
        assert data["is_correct"] is True
        assert data["mastered"] is False
        assert data["passed_original"] is False and data["passed_similar"] is True
        assert _flags(db_path, mid) == (0, 0, 1)

    @pytest.mark.integration
    def test_original_then_similar_gets_mastered(self, client, student_headers,
                                                 sandbox_config, mock_llm):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))

        _practice(client, student_headers, mid)
        assert _flags(db_path, mid) == (0, 1, 0)

        data = _check_similar(client, student_headers, mid)["data"]
        assert data["mastered"] is True
        assert data["passed_original"] is True and data["passed_similar"] is True
        assert _flags(db_path, mid) == (1, 1, 1)

    @pytest.mark.integration
    def test_similar_then_original_gets_mastered(self, client, student_headers,
                                                 sandbox_config, mock_llm):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))

        _check_similar(client, student_headers, mid)
        assert _flags(db_path, mid) == (0, 0, 1)

        data = _practice(client, student_headers, mid)["data"]
        assert data["mastered"] is True
        assert _flags(db_path, mid) == (1, 1, 1)

    @pytest.mark.integration
    def test_wrong_original_resets_mastered(self, client, student_headers,
                                            sandbox_config, mock_llm):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))
        _practice(client, student_headers, mid)
        _check_similar(client, student_headers, mid)
        assert _flags(db_path, mid) == (1, 1, 1)

        mock_llm(False)
        data = _practice(client, student_headers, mid, answer="3")["data"]
        assert data["mastered"] is False
        assert _flags(db_path, mid) == (0, 0, 1)

    @pytest.mark.integration
    def test_wrong_similar_resets_mastered_and_adds_mistake(
        self, client, student_headers, sandbox_config, mock_llm
    ):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))
        _practice(client, student_headers, mid)
        _check_similar(client, student_headers, mid)
        assert _flags(db_path, mid) == (1, 1, 1)

        mock_llm(False)
        data = _check_similar(client, student_headers, mid, answer="5")["data"]
        assert data["mastered"] is False
        assert data["is_correct"] is False
        assert data["added_to_mistakes"] is True
        assert data["mistake_id"] != mid
        assert _flags(db_path, mid) == (0, 1, 0)

    @pytest.mark.integration
    def test_manual_mastered_rejected_even_when_one_flag_set(
        self, client, student_headers, sandbox_config, mock_llm
    ):
        mock_llm(True)
        db_path = str(sandbox_config["DB_PATH"])
        mid = _insert_mistake(db_path, _user_id(db_path))
        _practice(client, student_headers, mid)

        resp = client.put(f"/api/mistakes/{mid}", headers=student_headers,
                          json={"mastered": True})
        assert resp.status_code == 400 and j(resp)["code"] != 0
        assert _flags(db_path, mid) == (0, 1, 0)
