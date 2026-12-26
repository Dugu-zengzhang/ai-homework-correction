# -*- coding: utf-8 -*-
"""浏览器 UI 自动化测试：知识库标签管理、数据看板、错题重练。

运行方式：
    python run_tests.py --ui

依赖：
    pip install playwright
    本机需安装 Chrome 或 Edge（脚本自动探测常见安装目录）。

说明：本套用例使用独立沙箱数据库与 RAG 索引，不会污染生产 data/ 目录。
"""
import json
import os
import sqlite3
import sys
import threading
from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - 仅在缺少依赖时提示
    pytest.skip("需要先安装 playwright：pip install playwright", allow_module_level=True)

from werkzeug.serving import make_server  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))


def _browser_executable():
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


BROWSER_EXE = _browser_executable()


@pytest.fixture()
def ui_env(sandbox_config, rag_engine_sandbox, tmp_path, monkeypatch):
    """启动一个使用沙箱数据的真实 Flask 服务，返回 base_url 与预置数据 id。"""
    if not BROWSER_EXE:
        pytest.skip("未找到 Chrome / Edge 浏览器")

    # 重新导入 app，使用 sandbox_config 已经 patch 好的路径
    for mod in list(sys.modules):
        if mod == "app":
            del sys.modules[mod]
    import app as app_module

    monkeypatch.setattr(app_module, "rag_engine", rag_engine_sandbox)
    app_module.init_db()

    # 预置一份带标签的知识库资料
    kb = tmp_path / "小学知识点.txt"
    kb.write_text("长方形面积等于长乘宽，计算面积时用长×宽。", encoding="utf-8")
    doc = rag_engine_sandbox.add_file(
        str(kb), source="folder", stage="小学", textbook_version="人教版"
    )

    # 预置一条批改记录与一条学生错题，让看板饼图有数据
    db_path = str(sandbox_config["DB_PATH"])
    conn = sqlite3.connect(db_path)
    student_id = conn.execute(
        "SELECT id FROM users WHERE username='student'"
    ).fetchone()[0]
    now = "2026-12-15 00:00:00"
    conn.execute(
        "INSERT INTO records (user_id, subject, grade, stage, textbook_version,"
        " region, image_path, question_text, score, result_json, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (student_id, "数学", "一年级上", "小学", "人教版", "福建省",
         None, "1+1=?", "85", "{}", now),
    )
    cur = conn.execute(
        "INSERT INTO mistakes (user_id, record_id, subject, grade, stage,"
        " textbook_version, question, student_answer, correct_answer,"
        " knowledge_point, error_reason, analysis, image_path, mastered, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)",
        (student_id, None, "数学", "一年级上", "小学", "人教版",
         "1+1=?", "3", "2", "加法", "算错了", "1+1=2", None, now),
    )
    mistake_id = cur.lastrowid
    conn.commit()
    conn.close()

    server = make_server("127.0.0.1", 0, app_module.app, threaded=True)
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "base_url": f"http://127.0.0.1:{port}",
            "doc_id": doc["id"],
            "mistake_id": mistake_id,
        }
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.fixture()
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(
            executable_path=BROWSER_EXE, headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        yield b
        b.close()


@pytest.fixture()
def mock_practice_llm(monkeypatch):
    """错题重练使用 mock LLM，避免真实调用。"""
    import llm_service
    payload = {
        "score": "100",
        "overall_comment": "很好，已经掌握了。",
        "questions": [{
            "question": "1+1=?",
            "student_answer": "2",
            "is_correct": True,
            "score": "100",
            "correct_answer": "2",
            "error_reason": None,
            "knowledge_point": "加法",
            "analysis": "1+1=2。",
        }],
    }
    monkeypatch.setattr(
        llm_service, "_post_chat",
        lambda *a, **k: json.dumps(payload, ensure_ascii=False),
    )
    return payload


def _login(page, base_url, username, password):
    page.goto(base_url + "/", wait_until="domcontentloaded")
    page.fill("#username", username)
    page.fill("#password", password)
    page.click("#submit-btn")
    page.wait_for_url("**/app", timeout=20000)
    page.wait_for_function(
        "document.querySelectorAll('#c-grade option').length > 0", timeout=20000
    )


@pytest.mark.ui
def test_knowledge_label_editor_and_filter(ui_env, browser):
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    try:
        _login(page, ui_env["base_url"], "admin", "admin123")
        page.click("#nav-knowledge")
        page.wait_for_selector("#doc-list .doc-row", timeout=15000)

        doc_id = ui_env["doc_id"]
        page.select_option(f"#doc-stage-{doc_id}", "小学")
        page.select_option(f"#doc-textbook-{doc_id}", "北师大版")
        page.click('button:has-text("保存标签")')
        page.wait_for_function(
            f"document.getElementById('doc-textbook-{doc_id}').value === '北师大版'",
            timeout=10000,
        )

        page.select_option("#k-stage-filter", "小学")
        page.select_option("#k-textbook-filter", "北师大版")
        page.fill("#search-query", "长方形面积")
        page.click("#search-btn")
        page.wait_for_selector("#search-result .context-item", timeout=15000)
        assert page.locator("#search-result .context-item").count() >= 1
        assert page.locator("#search-result .context-group").count() >= 1
        assert page.locator("#search-result .context-content").count() >= 1
    finally:
        page.close()


@pytest.mark.ui
def test_dashboard_renders(ui_env, browser):
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    try:
        _login(page, ui_env["base_url"], "admin", "admin123")
        assert page.is_visible("#nav-dashboard")
        page.click("#nav-dashboard")
        page.wait_for_selector("#dash-cards .stat-card", timeout=15000)
        assert page.locator("#dash-cards .stat-card").count() >= 6
        assert "注册用户" in page.locator("#dash-cards").inner_text()
        assert page.locator("#dash-recent .chart-svg").count() == 1
        assert page.locator("#dash-record-subjects .pie").count() == 1
        assert page.locator("#dash-mistake-subjects .pie").count() == 1
    finally:
        page.close()


@pytest.mark.ui
def test_practice_marks_mastered(ui_env, browser, mock_practice_llm):
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    try:
        _login(page, ui_env["base_url"], "student", "123456")
        page.click('button[data-view="mistakes"]')
        page.wait_for_selector("#mistake-list .mistake-card", timeout=15000)
        # 错题卡片不再提供手动「标记已掌握」按钮
        assert page.locator('#mistake-list button:has-text("标记已掌握")').count() == 0
        card_text = page.locator("#mistake-list .mistake-card").first.inner_text()
        assert "掌握进度" in card_text
        page.click('#mistake-list .mistake-card button:has-text("重练")')
        page.wait_for_selector("#practice-answer", timeout=10000)
        page.fill("#practice-answer", "2")
        page.click("#practice-submit")
        page.wait_for_selector("#practice-feedback .q-card", timeout=30000)
        badge = page.locator("#practice-feedback .q-badge").inner_text()
        # 只答对原题不算掌握，提示还需答对同类新题
        assert "已掌握" not in badge and "原题答对" in badge
        feedback = page.locator("#practice-feedback").inner_text()
        assert "同类新题" in feedback
    finally:
        page.close()
