# -*- coding: utf-8 -*-
"""AI 智能作业批改 Web 平台 —— Flask 后端主服务。

主链路：图片上传 → OCR 识别（可手动修正）→ RAG 知识库检索
        → DeepSeek AI 批改 → 结构化结果 → 错题自动落库。
统一响应结构：{"code": 0, "msg": "ok", "data": {...}}
"""
import datetime
from datetime import timezone as _dt_timezone
import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from functools import wraps

import jwt
from flask import Flask, g, jsonify, request, send_from_directory
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import config
import dict_service
import llm_service
import ocr_service
import review_scheduler
from rag_engine import rag_engine

app = Flask(__name__, static_folder="static", static_url_path="/static")

# 批改链路运行日志（D-11）：写入 logs/app.log，目录已被 .gitignore 忽略
logger = logging.getLogger("ai_homework_check")
if not logger.handlers:
    _log_dir = os.path.join(os.path.dirname(__file__), "logs")
    os.makedirs(_log_dir, exist_ok=True)
    _handler = logging.FileHandler(
        os.path.join(_log_dir, "app.log"), encoding="utf-8"
    )
    _handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(message)s"
    ))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


# ========================= 数据库 =========================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(str(config.DB_PATH))
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# 表结构升级计划：旧库补齐新增列（幂等，可重复执行）
_SCHEMA_UPGRADES = {
    "records": ["stage", "textbook_version", "region"],
    "mistakes": ["grade", "stage", "textbook_version", "mistake_score", "source"],
}

# 智能复习调度字段（艾宾浩斯遗忘曲线 + SM-2 间隔重复）
_REVIEW_COLUMN_DDL = {
    "review_count": "INTEGER DEFAULT 0",
    "correct_count": "INTEGER DEFAULT 0",
    "streak": "INTEGER DEFAULT 0",
    "ease_factor": "REAL DEFAULT 2.5",
    "interval_days": "REAL DEFAULT 0",
    "last_review_at": "TEXT",
    "next_review_at": "TEXT",
}

# 掌握判定字段：答对原题 + 答对 1 道同类新题，二者同时满足才自动标记为已掌握
_MASTERY_COLUMN_DDL = {
    "passed_original": "INTEGER DEFAULT 0",
    "passed_similar": "INTEGER DEFAULT 0",
}


def _migrate_db(db):
    """为已存在的旧库补齐新增字段，并回填可推断的学段；幂等，可重复执行。"""
    added = []
    for table, columns in _SCHEMA_UPGRADES.items():
        existing = {r[1] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
        for col in columns:
            if col not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
                added.append(f"{table}.{col}")

    # 智能复习调度字段补齐（旧库默认：未复习、EF=2.5、间隔 0）
    existing = {r[1] for r in db.execute("PRAGMA table_info(mistakes)").fetchall()}
    for col, ddl in _REVIEW_COLUMN_DDL.items():
        if col not in existing:
            db.execute(f"ALTER TABLE mistakes ADD COLUMN {col} {ddl}")
            added.append(f"mistakes.{col}")
    db.execute("UPDATE mistakes SET review_count=0 WHERE review_count IS NULL")
    db.execute("UPDATE mistakes SET correct_count=0 WHERE correct_count IS NULL")
    db.execute("UPDATE mistakes SET streak=0 WHERE streak IS NULL")
    db.execute(
        "UPDATE mistakes SET ease_factor=2.5"
        " WHERE ease_factor IS NULL OR ease_factor <= 0"
    )
    db.execute("UPDATE mistakes SET interval_days=0 WHERE interval_days IS NULL")

    # 掌握判定字段补齐：历史「已掌握」数据视为已通过原题与同类新题两项检验
    existing = {r[1] for r in db.execute("PRAGMA table_info(mistakes)").fetchall()}
    for col, ddl in _MASTERY_COLUMN_DDL.items():
        if col not in existing:
            db.execute(f"ALTER TABLE mistakes ADD COLUMN {col} {ddl}")
            added.append(f"mistakes.{col}")
    db.execute("UPDATE mistakes SET passed_original=0 WHERE passed_original IS NULL")
    db.execute("UPDATE mistakes SET passed_similar=0 WHERE passed_similar IS NULL")
    db.execute(
        "UPDATE mistakes SET passed_original=1, passed_similar=1"
        " WHERE mastered=1 AND COALESCE(passed_original,0)=0"
        " AND COALESCE(passed_similar,0)=0"
    )

    # 老数据兼容：records 有扁平 grade 但缺 stage，按年级前缀回填（无 grade 的错题行保持 NULL）
    rows = db.execute(
        "SELECT id, grade FROM records WHERE (stage IS NULL OR stage='') AND grade IS NOT NULL"
    ).fetchall()
    for row in rows:
        stage = dict_service.stage_of_grade(row[1])
        if stage:
            db.execute("UPDATE records SET stage=? WHERE id=?", (stage, row[0]))

    # 老错题补齐错题评分（默认 5 分）与来源
    db.execute(
        "UPDATE mistakes SET mistake_score=5"
        " WHERE mistake_score IS NULL OR mistake_score='' OR CAST(mistake_score AS INTEGER) < 1"
    )
    db.execute("UPDATE mistakes SET source='homework' WHERE source IS NULL OR source=''")
    return added


def init_db():
    db = sqlite3.connect(str(config.DB_PATH))
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            subject TEXT, grade TEXT,
            stage TEXT, textbook_version TEXT, region TEXT,
            image_path TEXT, question_text TEXT,
            score TEXT, result_json TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mistakes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            record_id INTEGER,
            subject TEXT, grade TEXT,
            stage TEXT, textbook_version TEXT,
            question TEXT, student_answer TEXT,
            correct_answer TEXT, knowledge_point TEXT,
            error_reason TEXT, analysis TEXT, image_path TEXT,
            mastered INTEGER NOT NULL DEFAULT 0,
            mistake_score INTEGER DEFAULT 5,
            source TEXT DEFAULT 'homework',
            review_count INTEGER DEFAULT 0,
            correct_count INTEGER DEFAULT 0,
            streak INTEGER DEFAULT 0,
            ease_factor REAL DEFAULT 2.5,
            interval_days REAL DEFAULT 0,
            last_review_at TEXT,
            next_review_at TEXT,
            passed_original INTEGER DEFAULT 0,
            passed_similar INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS generated_questions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            source_key TEXT NOT NULL,
            source_mistake_id INTEGER,
            question TEXT NOT NULL,
            knowledge_point TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_mistakes_user ON mistakes(user_id);
        CREATE INDEX IF NOT EXISTS idx_records_user ON records(user_id);
        CREATE INDEX IF NOT EXISTS idx_generated_source
            ON generated_questions(user_id, source_key);
        """
    )
    _migrate_db(db)

    def ensure_user(username, password, role):
        row = db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            db.execute(
                "INSERT INTO users (username, password_hash, role, created_at) VALUES (?,?,?,?)",
                (username, generate_password_hash(password), role,
                 datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
            )

    ensure_user("admin", "admin123", "admin")
    ensure_user("student", "123456", "user")
    db.commit()
    db.close()


# ========================= 统一响应 / 鉴权 =========================

def ok(data=None, msg="ok"):
    return jsonify({"code": 0, "msg": msg, "data": data})


def fail(msg="请求失败", code=1, http_status=400):
    return jsonify({"code": code, "msg": msg, "data": None}), http_status


def make_token(user: dict) -> str:
    payload = {
        "uid": user["id"],
        "username": user["username"],
        "role": user["role"],
        "exp": datetime.datetime.now(_dt_timezone.utc)
        + datetime.timedelta(hours=config.JWT_EXPIRE_HOURS),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def auth_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        if not token:
            return fail("未登录，请先登录", 401, 401)
        try:
            payload = jwt.decode(token, config.JWT_SECRET,
                                 algorithms=[config.JWT_ALGORITHM])
        except jwt.ExpiredSignatureError:
            return fail("登录已过期，请重新登录", 401, 401)
        except jwt.InvalidTokenError:
            return fail("登录凭证无效，请重新登录", 401, 401)
        g.user = {"id": payload["uid"], "username": payload["username"],
                  "role": payload["role"]}
        return func(*args, **kwargs)
    return wrapper


def admin_required(func):
    @wraps(func)
    @auth_required
    def wrapper(*args, **kwargs):
        if g.user["role"] != "admin":
            return fail("需要管理员权限", 403, 403)
        return func(*args, **kwargs)
    return wrapper


# ========================= 页面 =========================

@app.route("/")
def page_login():
    return send_from_directory(app.static_folder, "login.html")


@app.route("/app")
def page_app():
    return send_from_directory(app.static_folder, "index.html")


@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    """作业原图访问：必须携带有效登录态（Authorization 头或 ?token= 查询参数）。

    前端 <img> 无法携带自定义请求头，因此同时支持 ?token=；
    已落库的图片仅本人与管理员可读，避免作业原图被其他账号直接拉取。
    """
    auth = request.headers.get("Authorization", "")
    token = auth[7:] if auth.startswith("Bearer ") else (request.args.get("token") or "")
    payload = None
    if token:
        try:
            payload = jwt.decode(token, config.JWT_SECRET,
                                 algorithms=[config.JWT_ALGORITHM])
        except jwt.InvalidTokenError:
            payload = None
    if not payload:
        return fail("未登录，请先登录", 401, 401)

    name = os.path.basename(filename)
    row = get_db().execute(
        "SELECT user_id FROM records WHERE image_path=?"
        " UNION SELECT user_id FROM mistakes WHERE image_path=? LIMIT 1",
        (name, name),
    ).fetchone()
    if row and row["user_id"] != payload["uid"] and payload["role"] != "admin":
        return fail("无权访问该图片", 403, 403)
    return send_from_directory(str(config.UPLOAD_DIR), filename)


# ========================= 认证模块（Epic-07） =========================

@app.post("/api/auth/register")
def register():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    if not (3 <= len(username) <= 20) or not re_username(username):
        return fail("用户名需为 3-20 位字母、数字或下划线")
    if len(password) < 6:
        return fail("密码至少 6 位")
    db = get_db()
    if db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone():
        return fail("该用户名已被注册")
    db.execute(
        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?,?,?,?)",
        (username, generate_password_hash(password), "user",
         datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )
    db.commit()
    row = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    user = dict(row)
    return ok({"token": make_token(user), "user": public_user(user)}, "注册成功")


# 登录失败计数与临时锁定（D-03）：内存态，进程内有效；同账号连续失败 5 次锁 5 分钟
_LOGIN_LOCK_THRESHOLD = 5
_LOGIN_LOCK_SECONDS = 300
_login_attempts = {}  # username -> {"fail": int, "locked_until": float}


@app.post("/api/auth/login")
def login():
    data = request.get_json(silent=True) or {}
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""

    # 命中锁定则直接拒绝，不查询数据库
    now = time.monotonic()
    state = _login_attempts.get(username)
    if state and state.get("locked_until", 0) > now:
        remain = int(state["locked_until"] - now)
        return fail(f"登录尝试过于频繁，请在 {remain} 秒后重试", 429, 429)

    row = get_db().execute(
        "SELECT * FROM users WHERE username=?", (username,)
    ).fetchone()
    if not row or not check_password_hash(row["password_hash"], password):
        # 记录失败；连续失败达到阈值则锁定
        state = _login_attempts.setdefault(username, {"fail": 0, "locked_until": 0})
        state["fail"] += 1
        if state["fail"] >= _LOGIN_LOCK_THRESHOLD:
            state["locked_until"] = time.monotonic() + _LOGIN_LOCK_SECONDS
            state["fail"] = 0
            return fail(f"连续失败次数过多，账号已锁定 {_LOGIN_LOCK_SECONDS // 60} 分钟", 429, 429)
        return fail("用户名或密码错误", http_status=401)

    # 登录成功则清零失败记录
    _login_attempts.pop(username, None)
    user = dict(row)
    return ok({"token": make_token(user), "user": public_user(user)}, "登录成功")


@app.get("/api/auth/me")
@auth_required
def me():
    row = get_db().execute(
        "SELECT id, username, role, created_at FROM users WHERE id=?",
        (g.user["id"],),
    ).fetchone()
    return ok(dict(row))


def re_username(name: str) -> bool:
    import re
    return bool(re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff]{3,20}", name))


def public_user(user: dict) -> dict:
    return {"id": user["id"], "username": user["username"], "role": user["role"]}


# ========================= 五级级联字典（Epic-09 / T-B01） =========================

@app.get("/api/dict")
@auth_required
def api_dict():
    """五级级联字典：按上级取值返回下级候选。

    无参数                      → 返回地区表、学段表与前端默认值
    ?stage=初中                 → 返回该学段可选学科
    ?stage=初中&subject=数学     → 返回该学段可选教材版本
    ?stage=初中&textbook=人教版  → 返回该学段可选年级（上/下册）
    ?province=福建省            → 返回该省可选城市
    """
    province = request.args.get("province", "").strip()
    stage = request.args.get("stage", "").strip()
    subject = request.args.get("subject", "").strip()
    textbook = request.args.get("textbook", "").strip()

    if province:
        cities = dict_service.cities_of(province)
        if cities is None:
            return fail(f"地区「{province}」不在字典范围内")
        return ok({"province": province, "cities": cities})

    if not stage:
        return ok({
            "regions": dict_service.regions(),
            "stages": dict_service.stage_list(),
            "defaults": dict_service.defaults(),
        })

    stages = dict_service.stage_list()
    if stages and stage not in stages:
        return fail(f"学段「{stage}」不在字典范围内")

    subjects = dict_service.subjects_of(stage)
    textbooks = dict_service.textbooks_of(stage)

    # 已指定教材版本 → 直接返回年级，不要求同时传 subject
    if textbook:
        if textbooks and textbook not in textbooks:
            return fail(f"「{stage}」不含教材版本「{textbook}」")
        return ok({"stage": stage, "subject": subject, "textbook": textbook,
                   "grades": dict_service.grades_of(stage)})

    if not subject:
        return ok({"stage": stage, "subjects": subjects})
    if subjects and subject not in subjects:
        return fail(f"「{stage}」不含学科「{subject}」")

    return ok({"stage": stage, "subject": subject, "textbooks": textbooks})


# ========================= 作业批改主链路（Epic-01/02/03/04） =========================

def _parse_doc_ids(raw) -> list:
    """解析前端提交的资料 ID 列表（限定检索资料范围），非法项忽略。"""
    if not isinstance(raw, list):
        return []
    ids = []
    for item in raw:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


@app.post("/api/homework/upload")
@auth_required
def homework_upload():
    """第一步：上传作业图片 → 保存 → OCR 识别（结果可在前端手动修正）。"""
    file = request.files.get("image")
    if not file:
        return fail("请选择作业图片")
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in config.ALLOWED_IMAGE_EXT:
        return fail("仅支持 JPG / PNG / WEBP / BMP 格式图片")

    content = file.read()
    if len(content) > config.MAX_IMAGE_MB * 1024 * 1024:
        return fail(f"图片不能超过 {config.MAX_IMAGE_MB}MB")

    filename = f"{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(str(config.UPLOAD_DIR), filename)
    with open(save_path, "wb") as f:
        f.write(content)

    # 学科 / 学段用于选择公式识别策略与 AI 校正（未传时保持通用识别）
    upload_subject = (request.form.get("subject") or "").strip()
    upload_stage = (request.form.get("stage") or "").strip()
    ocr_result = ocr_service.ocr_image(
        save_path, subject=upload_subject, stage=upload_stage
    )
    return ok({
        "image_name": filename,
        "image_url": f"/uploads/{filename}",
        "ocr_text": ocr_result["text"],
        "ocr_engine": ocr_result["engine"],
        "ocr_note": ocr_result["note"],
    })


@app.post("/api/homework/grade")
@auth_required
def homework_grade():
    """第二步：RAG 检索 → AI 批改 → 保存记录 → 错题自动落库。"""
    data = request.get_json(silent=True) or {}
    subject = (data.get("subject") or "综合").strip()
    grade = (data.get("grade") or "").strip()
    # T-B02 / T-B05：五级参数（学段 / 教材版本 / 地区）
    # 前端提交字段为 textbook_version，同时兼容 textbook 别名
    stage = (data.get("stage") or "").strip()
    textbook_version = (data.get("textbook_version") or data.get("textbook") or "").strip()
    region = (data.get("region") or "").strip()
    question_text = (data.get("question_text") or "").strip()
    image_name = data.get("image_name")
    if image_name:
        image_name = secure_filename(image_name)
        if not os.path.exists(os.path.join(str(config.UPLOAD_DIR), image_name)):
            image_name = None
    if not question_text:
        return fail("作业题目内容为空，请识别或手动录入后再提交")

    # 五级字典校验：字典外的学段/学科/教材版本/年级/地区一律拒绝，不静默入库
    valid, msg = dict_service.validate_selection(stage, subject, textbook_version,
                                                 grade, region)
    if not valid:
        return fail(msg)

    # RAG 召回：学生可勾选限定资料（只检索正在学/学过的教材，避免超纲）；
    # 未勾选时按学段 / 教材版本过滤，避免跨学段资料串库
    doc_ids = _parse_doc_ids(data.get("doc_ids"))
    contexts = rag_engine.search(
        question_text,
        stage=stage or None,
        textbook_version=textbook_version or None,
        doc_ids=doc_ids or None,
    )

    # AI 批改
    try:
        result = llm_service.grade_homework(
            subject, grade, question_text, contexts,
            stage=stage, textbook_version=textbook_version, region=region,
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        # D-11：异常必须落日志，避免线上问题无法定位
        logger.exception("批改服务异常 user_id=%s subject=%s", g.user["id"], subject)
        return fail("批改服务暂时不可用，请稍后重试")

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db = get_db()
    cur = db.execute(
        "INSERT INTO records (user_id, subject, grade, stage, textbook_version, region,"
        " image_path, question_text, score, result_json, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (g.user["id"], subject, grade, stage, textbook_version, region,
         image_name, question_text,
         str(result.get("score") or ""), json.dumps(result, ensure_ascii=False), now),
    )
    record_id = cur.lastrowid

    # 错题自动落库（仅判定为错误的题目；is_correct=null 不入错题）
    wrong_items = []
    correct_count = 0
    incomplete_count = 0
    unknown_count = 0
    for q in result.get("questions", []):
        if q.get("is_correct") is False:
            mistake_score = llm_service.normalize_mistake_score(q.get("mistake_score")) or 5
            db.execute(
                "INSERT INTO mistakes (user_id, record_id, subject, grade, stage,"
                " textbook_version, question, student_answer, correct_answer,"
                " knowledge_point, error_reason, analysis, image_path, mastered,"
                " mistake_score, source, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
                (g.user["id"], record_id, subject, grade, stage, textbook_version,
                 q.get("question"), q.get("student_answer"),
                 q.get("correct_answer"), q.get("knowledge_point"),
                 q.get("error_reason"), q.get("analysis"), image_name,
                 mistake_score, MISTAKE_SOURCE_HOMEWORK, now),
            )
            wrong_items.append(q.get("question", "")[:30])
        elif q.get("is_correct") is True:
            correct_count += 1
        elif q.get("question_incomplete") is True:
            incomplete_count += 1
        else:
            unknown_count += 1
    db.commit()

    return ok({
        "record_id": record_id,
        "result": result,
        "contexts": contexts,
        "image_url": f"/uploads/{image_name}" if image_name else None,
        "wrong_count": len(wrong_items),
        "correct_count": correct_count,
        "incomplete_count": incomplete_count,
        "unknown_count": unknown_count,
    }, "批改完成")


GENERATION_HISTORY_LIMIT = 8
MISTAKE_SOURCE_HOMEWORK = "homework"
MISTAKE_SOURCE_AI = "ai_similar"


def _question_signature(text: str) -> str:
    """题目归一化签名：只保留字母、数字与汉字，用于重复题检测。"""
    return "".join(ch.lower() for ch in (text or "") if ch.isalnum())


def _is_similar_question(a: str, b: str) -> bool:
    """判断两道题是否重复（归一化完全相同，或字符二元组相似度过高）。"""
    a_sig, b_sig = _question_signature(a), _question_signature(b)
    if not a_sig or not b_sig:
        return False
    if a_sig == b_sig:
        return True
    if len(a_sig) < 12 or len(b_sig) < 12:
        return False
    bigrams_a = {a_sig[i:i + 2] for i in range(len(a_sig) - 1)}
    bigrams_b = {b_sig[i:i + 2] for i in range(len(b_sig) - 1)}
    union = bigrams_a | bigrams_b
    if not union:
        return False
    return len(bigrams_a & bigrams_b) / len(union) >= 0.9


def _source_key_for_question(question: str) -> str:
    sig = _question_signature(question)
    return "homework:" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:20]


def _generate_varied_question(db, user_id: int, source_key: str, source_mistake_id,
                              *, subject: str, grade: str, question: str,
                              contexts: list, knowledge_point: str = "",
                              error_reason: str = "", stage: str = "",
                              textbook_version: str = "", region: str = "",
                              original_answer: str = "",
                              original_analysis: str = "") -> dict:
    """生成同类新题并保证每次不同：携带历史生成记录、重复时自动重试一次。"""
    rows = db.execute(
        "SELECT question FROM generated_questions"
        " WHERE user_id=? AND source_key=? ORDER BY id DESC LIMIT ?",
        (user_id, source_key, GENERATION_HISTORY_LIMIT),
    ).fetchall()
    history = [r["question"] for r in rows if r["question"]]

    generated = None
    for _attempt in range(2):
        generated = llm_service.generate_similar_question(
            subject, grade, question, contexts,
            knowledge_point=knowledge_point, error_reason=error_reason,
            stage=stage, textbook_version=textbook_version, region=region,
            avoid_questions=list(history),
            original_answer=original_answer,
            original_analysis=original_analysis,
        )
        if not any(_is_similar_question(generated["question"], old) for old in history):
            break
        history.append(generated["question"])

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    db.execute(
        "INSERT INTO generated_questions (user_id, source_key, source_mistake_id,"
        " question, knowledge_point, created_at) VALUES (?,?,?,?,?,?)",
        (user_id, source_key, source_mistake_id, generated["question"],
         generated.get("knowledge_point") or knowledge_point, now),
    )
    db.commit()
    return generated


def _save_generated_wrong_mistake(db, user_id: int, first_q: dict, *, question: str,
                                  answer: str, subject: str, grade: str, stage: str,
                                  textbook_version: str,
                                  fallback_knowledge_point: str = "") -> dict:
    """同类新题做错时写入错题本（同题重复做错则更新原记录），返回错题信息与评分。"""
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    score = llm_service.normalize_mistake_score(first_q.get("mistake_score")) or 5
    correct_answer = first_q.get("correct_answer") or ""
    knowledge_point = first_q.get("knowledge_point") or fallback_knowledge_point or ""
    error_reason = first_q.get("error_reason") or ""
    analysis = first_q.get("analysis") or ""

    existing = db.execute(
        "SELECT id FROM mistakes WHERE user_id=? AND question=? ORDER BY id DESC LIMIT 1",
        (user_id, question),
    ).fetchone()
    if existing:
        mistake_id = existing["id"]
        db.execute(
            "UPDATE mistakes SET student_answer=?, correct_answer=?, knowledge_point=?,"
            " error_reason=?, analysis=?, mastered=0, mistake_score=?, source=?"
            " WHERE id=?",
            (answer, correct_answer, knowledge_point, error_reason, analysis,
             score, MISTAKE_SOURCE_AI, mistake_id),
        )
    else:
        cur = db.execute(
            "INSERT INTO mistakes (user_id, record_id, subject, grade, stage,"
            " textbook_version, question, student_answer, correct_answer,"
            " knowledge_point, error_reason, analysis, image_path, mastered,"
            " mistake_score, source, created_at)"
            " VALUES (?,NULL,?,?,?,?,?,?,?,?,?,?,NULL,0,?,?,?)",
            (user_id, subject, grade, stage, textbook_version, question, answer,
             correct_answer, knowledge_point, error_reason, analysis,
             score, MISTAKE_SOURCE_AI, now),
        )
        mistake_id = cur.lastrowid
    db.commit()
    return {
        "id": mistake_id,
        "mistake_score": score,
        "correct_answer": correct_answer,
        "knowledge_point": knowledge_point,
        "error_reason": error_reason,
        "analysis": analysis,
    }


@app.post("/api/homework/generate")
@auth_required
def homework_generate_question():
    """AI 出题（批改结果页）：依据批改结果中的某道题生成同类型新题。

    与错题本入口不同，此处题目可能尚未入库为错题，因此按题目内容直接出题，
    只返回新题面（不含答案与解析）。
    """
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    if not question:
        return fail("题目内容为空，无法出题")

    subject = (data.get("subject") or "综合").strip()
    grade = (data.get("grade") or "").strip()
    stage = (data.get("stage") or "").strip()
    textbook_version = (data.get("textbook_version") or data.get("textbook") or "").strip()
    region = (data.get("region") or "").strip()
    knowledge_point = (data.get("knowledge_point") or "").strip()
    error_reason = (data.get("error_reason") or "").strip()
    original_answer = (data.get("correct_answer") or "").strip()
    original_analysis = (data.get("analysis") or "").strip()

    contexts = rag_engine.search(
        question, stage=stage or None, textbook_version=textbook_version or None,
    )
    db = get_db()
    try:
        generated = _generate_varied_question(
            db, g.user["id"], _source_key_for_question(question), None,
            subject=subject, grade=grade, question=question, contexts=contexts,
            knowledge_point=knowledge_point, error_reason=error_reason,
            stage=stage, textbook_version=textbook_version, region=region,
            original_answer=original_answer, original_analysis=original_analysis,
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        logger.exception("AI 出题异常 user_id=%s", g.user["id"])
        return fail("AI 出题暂时不可用，请稍后重试")

    return ok({
        "question": generated["question"],
        "knowledge_point": generated["knowledge_point"],
    }, "AI 已生成同类型新题")


@app.post("/api/homework/check-generated")
@auth_required
def homework_check_generated():
    """批改学生对 AI 生成题的作答；答错自动加入错题本并给出错题评分。"""
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    answer = (data.get("answer") or "").strip()
    if not question:
        return fail("缺少题目内容，请重新生成")
    if not answer:
        return fail("请先写下你的作答")

    subject = (data.get("subject") or "综合").strip()
    grade = (data.get("grade") or "").strip()
    stage = (data.get("stage") or "").strip()
    textbook_version = (data.get("textbook_version") or data.get("textbook") or "").strip()
    region = (data.get("region") or "").strip()

    contexts = rag_engine.search(
        question, stage=stage or None, textbook_version=textbook_version or None,
    )
    homework_text = f"题目：{question}\n学生的新作答：{answer}"
    try:
        result = llm_service.grade_homework(
            subject, grade, homework_text, contexts,
            stage=stage, textbook_version=textbook_version, region=region,
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        logger.exception("AI 变式题批改异常 user_id=%s", g.user["id"])
        return fail("批改暂时不可用，请稍后重试")

    questions = result.get("questions") or []
    first = questions[0] if questions else None
    is_correct = first.get("is_correct") if first else None

    added_to_mistakes = False
    mistake_info = None
    if is_correct is False and first:
        db = get_db()
        mistake_info = _save_generated_wrong_mistake(
            db, g.user["id"], first, question=question, answer=answer,
            subject=subject, grade=grade, stage=stage,
            textbook_version=textbook_version,
        )
        added_to_mistakes = True

    return ok({
        "is_correct": is_correct,
        "result": result,
        "contexts": contexts,
        "added_to_mistakes": added_to_mistakes,
        "mistake_id": mistake_info["id"] if mistake_info else None,
        "mistake_score": mistake_info["mistake_score"] if mistake_info else None,
    }, "批改完成")


# ========================= 批改记录 & 错题本（Epic-05） =========================

def _parse_pagination():
    """解析分页参数 page / page_size（D-08）。

    两者均未传时返回 (None, None)，保持旧版"全量返回"行为不变；
    一旦传入分页参数，page 默认 1、page_size 默认 20、上限 100，返回分页结构。
    """
    page_raw = request.args.get("page")
    size_raw = request.args.get("page_size")
    if page_raw is None and size_raw is None:
        return None, None
    try:
        page = max(int(page_raw or 1), 1)
    except (TypeError, ValueError):
        page = 1
    try:
        size = int(size_raw or 20)
    except (TypeError, ValueError):
        size = 20
    size = min(max(size, 1), 100)
    return page, size


@app.get("/api/records")
@auth_required
def list_records():
    page, page_size = _parse_pagination()
    db = get_db()
    if page is not None:
        total = db.execute(
            "SELECT COUNT(*) FROM records WHERE user_id=?", (g.user["id"],)
        ).fetchone()[0]
        rows = db.execute(
            "SELECT id, subject, grade, stage, textbook_version, region, image_path,"
            " score, created_at FROM records WHERE user_id=?"
            " ORDER BY id DESC LIMIT ? OFFSET ?",
            (g.user["id"], page_size, (page - 1) * page_size),
        ).fetchall()
    else:
        rows = db.execute(
            "SELECT id, subject, grade, stage, textbook_version, region, image_path,"
            " score, created_at FROM records"
            " WHERE user_id=? ORDER BY id DESC LIMIT 50",
            (g.user["id"],),
        ).fetchall()

    items = []
    for r in rows:
        item = dict(r)
        if item.get("image_path"):
            item["image_url"] = f"/uploads/{item['image_path']}"
        items.append(item)

    if page is not None:
        return ok({"items": items, "total": total, "page": page, "page_size": page_size})
    return ok(items)


@app.get("/api/records/<int:record_id>")
@auth_required
def record_detail(record_id):
    """批改记录详情：返回逐题批改结果（参考答案、解析、错误原因），供学生复习查看。"""
    db = get_db()
    row = db.execute(
        "SELECT id, subject, grade, stage, textbook_version, region, image_path,"
        " question_text, score, result_json, created_at FROM records"
        " WHERE id=? AND user_id=?",
        (record_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("批改记录不存在或无权查看", 404, 404)
    item = dict(row)
    if item.get("image_path"):
        item["image_url"] = f"/uploads/{item['image_path']}"
    try:
        item["result"] = json.loads(item.get("result_json") or "{}")
    except (TypeError, ValueError):
        item["result"] = {}
    item.pop("result_json", None)
    return ok(item)


@app.get("/api/mistakes")
@auth_required
def list_mistakes():
    subject = request.args.get("subject", "").strip()
    stage = request.args.get("stage", "").strip()
    # 前端提交字段为 textbook_version，同时兼容 textbook 别名
    textbook = (request.args.get("textbook_version")
                or request.args.get("textbook") or "").strip()
    grade = request.args.get("grade", "").strip()
    keyword = request.args.get("keyword", "").strip()
    mastered = request.args.get("mastered", "").strip()
    page, page_size = _parse_pagination()

    where = " WHERE user_id=?"
    params = [g.user["id"]]
    if subject:
        where += " AND subject=?"
        params.append(subject)
    if stage:
        where += " AND stage=?"
        params.append(stage)
    if textbook:
        where += " AND textbook_version=?"
        params.append(textbook)
    if grade:
        where += " AND grade=?"
        params.append(grade)
    if mastered in ("0", "1"):
        where += " AND mastered=?"
        params.append(int(mastered))
    if keyword:
        where += " AND (question LIKE ? OR knowledge_point LIKE ?)"
        params.extend([f"%{keyword}%", f"%{keyword}%"])

    db = get_db()
    total = None
    if page is not None:
        total = db.execute("SELECT COUNT(*) FROM mistakes" + where, params).fetchone()[0]

    select = ("SELECT id, subject, grade, stage, textbook_version, question,"
              " student_answer, correct_answer, knowledge_point, error_reason,"
              " analysis, image_path, mastered, mistake_score, source,"
              " passed_original, passed_similar, created_at"
              " FROM mistakes")
    if page is not None:
        rows = db.execute(
            select + where + " ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    else:
        rows = db.execute(
            select + where + " ORDER BY id DESC LIMIT 200", params
        ).fetchall()

    items = []
    for r in rows:
        item = dict(r)
        if item.get("image_path"):
            item["image_url"] = f"/uploads/{item['image_path']}"
        score = item.get("mistake_score")
        try:
            item["mistake_score"] = max(1, min(10, int(float(score)))) if score not in (None, "") else 5
        except (TypeError, ValueError):
            item["mistake_score"] = 5
        items.append(item)

    if page is not None:
        return ok({"items": items, "total": total, "page": page, "page_size": page_size})
    return ok(items)


def _bool_flag(value):
    """把 SQLite 中的 0/1 标志位安全转换为 bool。"""
    if isinstance(value, str):
        return value.strip() in ("1", "true", "True")
    return bool(value)


def _refresh_mastery(db, mistake_id):
    """掌握判定规则：答对原题 + 答对 1 道同类新题，两项都通过才自动标记为「已掌握」。

    不允许学生手动标记掌握（防止偷懒自评）；调用方需先写入对应标志位再调用本函数。
    返回 (mastered, passed_original, passed_similar)。
    """
    row = db.execute(
        "SELECT passed_original, passed_similar FROM mistakes WHERE id=?",
        (mistake_id,),
    ).fetchone()
    if not row:
        return False, False, False
    original = _bool_flag(row[0])
    similar = _bool_flag(row[1])
    mastered = bool(original and similar)
    db.execute(
        "UPDATE mistakes SET mastered=? WHERE id=?",
        (1 if mastered else 0, mistake_id),
    )
    return mastered, original, similar


@app.put("/api/mistakes/<int:mistake_id>")
@auth_required
def update_mistake(mistake_id):
    data = request.get_json(silent=True) or {}
    db = get_db()
    row = db.execute(
        "SELECT id FROM mistakes WHERE id=? AND user_id=?",
        (mistake_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("错题不存在或无权操作", 403, 403)
    if "mastered" in data:
        return fail(
            "掌握状态由系统自动判定：需重练答对原题并答对 1 道同类新题，不能手动标记"
        )

    fields = []
    params = []
    if "mistake_score" in data:
        raw_score = data.get("mistake_score")
        score = None
        if not isinstance(raw_score, bool):
            try:
                if isinstance(raw_score, (int, float)):
                    if float(raw_score).is_integer():
                        score = int(raw_score)
                else:
                    score = int(str(raw_score).strip())
            except (TypeError, ValueError):
                score = None
        if score is None or not 1 <= score <= 10:
            return fail("错题评分需为 1-10 的整数")
        fields.append("mistake_score=?")
        params.append(score)
    if not fields:
        return fail("没有可更新的字段")

    db.execute(
        "UPDATE mistakes SET " + ", ".join(fields) + " WHERE id=?",
        params + [mistake_id],
    )
    db.commit()
    return ok({"id": mistake_id}, "已更新")


@app.post("/api/mistakes/<int:mistake_id>/practice")
@auth_required
def practice_mistake(mistake_id):
    """错题重练：学生重新作答原题，由 AI 判分。

    掌握规则：答对原题仅记为「原题已通过」，还需答对 1 道同类新题；
    两项都通过后由系统自动标记为「已掌握」（不允许手动标记）。
    """
    data = request.get_json(silent=True) or {}
    answer = (data.get("answer") or "").strip()
    if not answer:
        return fail("请先写下你的新作答")

    db = get_db()
    row = db.execute(
        "SELECT id, subject, grade, stage, textbook_version, question"
        " FROM mistakes WHERE id=? AND user_id=?",
        (mistake_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("错题不存在或无权操作", 403, 403)

    mistake = dict(row)
    question = mistake.get("question") or ""
    stage = mistake.get("stage") or ""
    textbook_version = mistake.get("textbook_version") or ""
    contexts = rag_engine.search(
        question, stage=stage or None, textbook_version=textbook_version or None,
    )
    homework_text = f"题目：{question}\n学生的新作答：{answer}"
    try:
        result = llm_service.grade_homework(
            mistake.get("subject") or "综合",
            mistake.get("grade") or "",
            homework_text,
            contexts,
            stage=stage,
            textbook_version=textbook_version,
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        logger.exception("错题重练批改异常 mistake_id=%s", mistake_id)
        return fail("重练批改暂时不可用，请稍后重试")

    questions = result.get("questions") or []
    first = questions[0] if questions else None
    is_correct = first.get("is_correct") if first else None

    # 智能复习调度：按 SM-2 算法更新复习间隔与下次复习时间
    schedule = None
    if is_correct is not None:
        state_row = db.execute(
            "SELECT review_count, correct_count, streak, ease_factor, interval_days,"
            " last_review_at, next_review_at, created_at, mistake_score"
            " FROM mistakes WHERE id=?",
            (mistake_id,),
        ).fetchone()
        now = datetime.datetime.now()
        update = review_scheduler.review_outcome_update(
            dict(state_row) if state_row else {}, is_correct is True, now=now
        )
        db.execute(
            "UPDATE mistakes SET review_count=?, correct_count=?, streak=?, ease_factor=?,"
            " interval_days=?, last_review_at=?, next_review_at=? WHERE id=?",
            (update["review_count"], update["correct_count"], update["streak"],
             update["ease_factor"], update["interval_days"],
             update["last_review_at"], update["next_review_at"], mistake_id),
        )
        schedule = {
            "review_count": update["review_count"],
            "interval_days": update["interval_days"],
            "ease_factor": update["ease_factor"],
            "next_review_at": update["next_review_at"],
        }
    # 掌握判定：答对原题置 passed_original=1；答错则重置该标志
    mastered = None
    passed_original = False
    passed_similar = False
    if is_correct is True:
        db.execute("UPDATE mistakes SET passed_original=1 WHERE id=?", (mistake_id,))
    elif is_correct is False:
        db.execute(
            "UPDATE mistakes SET passed_original=0, mastered=0 WHERE id=?",
            (mistake_id,),
        )
    if is_correct is not None:
        mastered, passed_original, passed_similar = _refresh_mastery(db, mistake_id)
        db.commit()
    return ok({
        "is_correct": is_correct,
        "mastered": bool(mastered),
        "passed_original": passed_original,
        "passed_similar": passed_similar,
        "schedule": schedule,
        "next_review_at": schedule["next_review_at"] if schedule else None,
        "interval_days": schedule["interval_days"] if schedule else None,
        "result": result,
        "contexts": contexts,
    }, "重练完成")


@app.post("/api/mistakes/quiz")
@auth_required
def mistake_quiz():
    """随机抽题：从当前学生的错题中随机抽取若干道重新作答。

    入参：count（1~20）、stage / subject / grade / textbook_version / mastered（可选筛选）。
    返回题目不含答案与解析，避免提前看到参考答案。
    """
    data = request.get_json(silent=True) or {}
    try:
        count = int(data.get("count") or 5)
    except (TypeError, ValueError):
        count = 5
    count = max(1, min(count, 20))

    subject = (data.get("subject") or "").strip()
    stage = (data.get("stage") or "").strip()
    textbook = (data.get("textbook_version") or data.get("textbook") or "").strip()
    grade = (data.get("grade") or "").strip()
    mastered = str(data.get("mastered") or "").strip()

    where = " WHERE user_id=?"
    params = [g.user["id"]]
    if subject:
        where += " AND subject=?"
        params.append(subject)
    if stage:
        where += " AND stage=?"
        params.append(stage)
    if textbook:
        where += " AND textbook_version=?"
        params.append(textbook)
    if grade:
        where += " AND grade=?"
        params.append(grade)
    if mastered in ("0", "1"):
        where += " AND mastered=?"
        params.append(int(mastered))

    db = get_db()
    available = db.execute(
        "SELECT COUNT(*) FROM mistakes" + where, params
    ).fetchone()[0]
    rows = db.execute(
        "SELECT id, subject, grade, knowledge_point, question, mistake_score, source,"
        " created_at FROM mistakes" + where + " ORDER BY RANDOM() LIMIT ?",
        params + [count],
    ).fetchall()
    items = [dict(r) for r in rows]
    return ok({"items": items, "count": len(items), "available": available})


# ========================= 智能复习计划（遗忘曲线 + SM-2 + 贪心组卷） =========================

_REVIEW_SELECT = (
    "SELECT id, subject, grade, stage, textbook_version, question, knowledge_point,"
    " mistake_score, source, mastered, created_at, review_count, correct_count, streak,"
    " ease_factor, interval_days, last_review_at, next_review_at,"
    " passed_original, passed_similar FROM mistakes"
)


def _review_candidates(db, user_id, filters):
    """纳入智能复习调度的错题（含已掌握错题：已掌握者到复习期同样需要巩固复习防遗忘）。

    支持按学段/学科/年级/教材版本筛选。
    """
    where = " WHERE user_id=?"
    params = [user_id]
    for key, column in (
        ("stage", "stage"), ("subject", "subject"),
        ("grade", "grade"), ("textbook_version", "textbook_version"),
    ):
        value = (filters.get(key) or "").strip()
        if value:
            where += f" AND {column}=?"
            params.append(value)
    rows = db.execute(
        _REVIEW_SELECT + where + " ORDER BY id DESC LIMIT 500", params
    ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/review/plan")
@auth_required
def review_plan():
    """智能复习计划总览：今日待复习数、平均保持率/掌握度、7 天复习量预测、14 天遗忘曲线。"""
    filters = {
        "stage": request.args.get("stage", "").strip(),
        "subject": request.args.get("subject", "").strip(),
        "grade": request.args.get("grade", "").strip(),
        "textbook_version": (request.args.get("textbook_version")
                             or request.args.get("textbook") or "").strip(),
    }
    db = get_db()
    items = _review_candidates(db, g.user["id"], filters)
    return ok(review_scheduler.plan_summary(items))


@app.post("/api/review/paper")
@auth_required
def review_paper():
    """生成智能复习卷：用贪心组卷算法按优先级 + 知识点覆盖 + 学科均衡选题，由易到难排序。"""
    data = request.get_json(silent=True) or {}
    try:
        count = int(data.get("count") or 5)
    except (TypeError, ValueError):
        count = 5
    count = max(1, min(count, 20))
    filters = {
        "stage": (data.get("stage") or "").strip(),
        "subject": (data.get("subject") or "").strip(),
        "grade": (data.get("grade") or "").strip(),
        "textbook_version": (data.get("textbook_version")
                             or data.get("textbook") or "").strip(),
    }
    db = get_db()
    items = _review_candidates(db, g.user["id"], filters)
    selected = review_scheduler.build_review_paper(items, count)
    tokens = set()
    for c in selected:
        tokens |= review_scheduler.knowledge_tokens(c.get("knowledge_point"))
    return ok({
        "items": review_scheduler.public_paper_items(selected),
        "count": len(selected),
        "available": len(items),
        "coverage": len(tokens),
    })


@app.post("/api/mistakes/<int:mistake_id>/generate")
@auth_required
def generate_mistake_question(mistake_id):
    """AI 出题：依据某道错题生成同知识点、同题型的变式题。

    只返回新题面（不含答案与解析），学生提交后由 check_generated_answer 批改。
    """
    db = get_db()
    row = db.execute(
        "SELECT id, subject, grade, stage, textbook_version, question,"
        " knowledge_point, error_reason, correct_answer, analysis FROM mistakes"
        " WHERE id=? AND user_id=?",
        (mistake_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("错题不存在或无权操作", 403, 403)

    mistake = dict(row)
    contexts = rag_engine.search(
        mistake.get("question") or "",
        stage=mistake.get("stage") or None,
        textbook_version=mistake.get("textbook_version") or None,
    )
    try:
        generated = _generate_varied_question(
            db, g.user["id"], f"mistake:{mistake_id}", mistake_id,
            subject=mistake.get("subject") or "综合",
            grade=mistake.get("grade") or "",
            question=mistake.get("question") or "",
            contexts=contexts,
            knowledge_point=mistake.get("knowledge_point") or "",
            error_reason=mistake.get("error_reason") or "",
            stage=mistake.get("stage") or "",
            textbook_version=mistake.get("textbook_version") or "",
            original_answer=mistake.get("correct_answer") or "",
            original_analysis=mistake.get("analysis") or "",
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        logger.exception("AI 出题异常 mistake_id=%s", mistake_id)
        return fail("AI 出题暂时不可用，请稍后重试")

    return ok({
        "question": generated["question"],
        "knowledge_point": generated["knowledge_point"],
        "source_mistake_id": mistake_id,
    }, "AI 已生成同类型新题")


@app.post("/api/mistakes/<int:mistake_id>/check-generated")
@auth_required
def check_generated_answer(mistake_id):
    """批改学生对 AI 同类新题的作答。

    掌握规则：答对该同类题仅记为「同类新题已通过」，需与原题重练答对同时满足
    才自动标记为「已掌握」；答错则重置该标志、自动加入错题本并给出错题评分。
    """
    data = request.get_json(silent=True) or {}
    question = (data.get("question") or "").strip()
    answer = (data.get("answer") or "").strip()
    if not question:
        return fail("缺少题目内容，请重新生成")
    if not answer:
        return fail("请先写下你的作答")

    db = get_db()
    row = db.execute(
        "SELECT id, subject, grade, stage, textbook_version, knowledge_point"
        " FROM mistakes WHERE id=? AND user_id=?",
        (mistake_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("错题不存在或无权操作", 403, 403)

    mistake = dict(row)
    stage = mistake.get("stage") or ""
    textbook_version = mistake.get("textbook_version") or ""
    contexts = rag_engine.search(
        question, stage=stage or None, textbook_version=textbook_version or None,
    )
    homework_text = f"题目：{question}\n学生的新作答：{answer}"
    try:
        result = llm_service.grade_homework(
            mistake.get("subject") or "综合",
            mistake.get("grade") or "",
            homework_text,
            contexts,
            stage=stage,
            textbook_version=textbook_version,
        )
    except llm_service.LLMError as exc:
        return fail(str(exc))
    except Exception:
        logger.exception("AI 变式题批改异常 mistake_id=%s", mistake_id)
        return fail("批改暂时不可用，请稍后重试")

    questions = result.get("questions") or []
    first = questions[0] if questions else None
    is_correct = first.get("is_correct") if first else None
    added_to_mistakes = False
    mistake_info = None
    mastered = None
    passed_original = False
    passed_similar = False
    if is_correct is True:
        db.execute("UPDATE mistakes SET passed_similar=1 WHERE id=?", (mistake_id,))
    elif is_correct is False:
        # 同类新题未通过：重置该标志并回退掌握状态
        db.execute(
            "UPDATE mistakes SET passed_similar=0, mastered=0 WHERE id=?",
            (mistake_id,),
        )
        if first:
            mistake_info = _save_generated_wrong_mistake(
                db, g.user["id"], first, question=question, answer=answer,
                subject=mistake.get("subject") or "综合",
                grade=mistake.get("grade") or "",
                stage=stage, textbook_version=textbook_version,
                fallback_knowledge_point=mistake.get("knowledge_point") or "",
            )
            added_to_mistakes = True
    if is_correct is not None:
        mastered, passed_original, passed_similar = _refresh_mastery(db, mistake_id)
        db.commit()

    return ok({
        "is_correct": is_correct,
        "mastered": bool(mastered),
        "passed_original": passed_original,
        "passed_similar": passed_similar,
        "result": result,
        "contexts": contexts,
        "added_to_mistakes": added_to_mistakes,
        "mistake_id": mistake_info["id"] if mistake_info else None,
        "mistake_score": mistake_info["mistake_score"] if mistake_info else None,
    }, "批改完成")


@app.delete("/api/mistakes/<int:mistake_id>")
@auth_required
def delete_mistake(mistake_id):
    db = get_db()
    row = db.execute(
        "SELECT id FROM mistakes WHERE id=? AND user_id=?",
        (mistake_id, g.user["id"]),
    ).fetchone()
    if not row:
        return fail("错题不存在或无权操作", 403, 403)
    db.execute("DELETE FROM mistakes WHERE id=?", (mistake_id,))
    db.commit()
    return ok(msg="已删除")


# ========================= RAG 知识库管理（Epic-03，管理员） =========================

def _public_doc(doc: dict) -> dict:
    """对外可见的资料字段（D-02）：去掉服务器绝对路径等敏感信息。"""
    return {k: v for k, v in doc.items() if k not in ("path", "source")}


@app.get("/api/knowledge/stats")
@auth_required
def knowledge_stats():
    """知识库统计：所有登录用户可读基础统计；
    服务器目录（folder）与资料绝对路径仅管理员可见（D-02）。"""
    stats = rag_engine.stats()
    is_admin = g.user["role"] == "admin"
    payload = {
        "doc_count": stats.get("doc_count", 0),
        "chunk_count": stats.get("chunk_count", 0),
        "index_status": stats.get("index_status"),
        "llm": llm_service.llm_status(),
        "docs": stats.get("docs", []) if is_admin
        else [_public_doc(d) for d in stats.get("docs", [])],
    }
    if is_admin:
        payload["folder"] = stats.get("folder")
    return ok(payload)


@app.get("/api/knowledge/docs")
@auth_required
def knowledge_docs():
    """资料列表：管理员可读完整字段；普通用户不返回绝对路径（D-02）。"""
    docs = rag_engine.stats()["docs"]
    if g.user["role"] != "admin":
        docs = [_public_doc(d) for d in docs]
    return ok(docs)


@app.post("/api/knowledge/upload")
@admin_required
def knowledge_upload():
    """上传电子版教材/习题资料（txt/md/pdf/docx），自动切片向量化入库。"""
    files = request.files.getlist("files")
    if not files:
        return fail("请选择要上传的资料文件")
    # T-B05：上传时可携带学段 / 教材版本标签（可选），入库时打在文档与切片上
    stage = (request.form.get("stage") or "").strip()
    textbook_version = (request.form.get("textbook_version") or "").strip()
    upload_dir = os.path.join(str(config.KNOWLEDGE_DIR), "uploaded")
    os.makedirs(upload_dir, exist_ok=True)
    results = []
    for file in files:
        original = secure_filename(file.filename) or "unnamed"
        ext = os.path.splitext(original)[1].lower()
        if ext not in config.ALLOWED_DOC_EXT:
            results.append({"filename": file.filename, "ok": False,
                            "msg": "不支持的类型（支持 txt/md/pdf/docx）"})
            continue
        # 防止同名覆盖：加短 uuid
        safe_name = f"{uuid.uuid4().hex[:8]}_{original}"
        path = os.path.join(upload_dir, safe_name)
        file.save(path)
        try:
            doc = rag_engine.add_file(path, source="upload",
                                      stage=stage or None,
                                      textbook_version=textbook_version or None)
            results.append({"filename": original, "ok": True,
                            "msg": f"已入库，{doc['chunk_count']} 个切片"})
        except Exception as exc:
            msg = str(exc)
            if "相同内容的资料已存在" in msg:
                # 重复资料：清理刚保存的副本文件并提示已存在（不当作失败）
                try:
                    os.remove(path)
                except OSError:
                    pass
                results.append({"filename": original, "ok": True, "msg": msg})
            else:
                results.append({"filename": original, "ok": False, "msg": msg})
    return ok({"results": results})


@app.post("/api/knowledge/scan")
@admin_required
def knowledge_scan():
    """扫描知识库文件夹：把新放入的电子书/资料自动入库。"""
    try:
        report = rag_engine.scan_folder()
    except Exception as exc:
        return fail(f"扫描失败：{exc}")
    return ok(report)


@app.delete("/api/knowledge/<int:doc_id>")
@admin_required
def knowledge_delete(doc_id):
    rag_engine.delete_doc(doc_id)
    return ok(msg="资料及其切片已删除")


@app.post("/api/knowledge/search")
@auth_required
def knowledge_search():
    """检索测试 / 供预览 RAG 召回效果。支持学段 / 教材版本标签过滤（T-B05）。"""
    data = request.get_json(silent=True) or {}
    query = (data.get("query") or "").strip()
    if not query:
        return fail("请输入检索内容")
    return ok(rag_engine.search(
        query,
        stage=(data.get("stage") or "").strip() or None,
        textbook_version=(data.get("textbook_version") or "").strip() or None,
        doc_ids=_parse_doc_ids(data.get("doc_ids")) or None,
    ))


@app.put("/api/knowledge/<int:doc_id>/labels")
@admin_required
def knowledge_update_labels(doc_id):
    """T-B05：为已入库资料补打 / 更新学段、教材版本标签（旧数据治理）。"""
    data = request.get_json(silent=True) or {}
    try:
        doc = rag_engine.update_doc_labels(
            doc_id,
            stage=data.get("stage"),
            textbook_version=data.get("textbook_version"),
        )
    except KeyError:
        return fail("资料不存在", 404, 404)
    return ok({
        "id": doc["id"], "filename": doc["filename"],
        "stage": doc.get("stage") or None,
        "textbook_version": doc.get("textbook_version") or None,
    }, "标签已更新")


# ========================= 模型设置（管理员） =========================

@app.get("/api/settings")
@admin_required
def get_settings():
    s = config.load_settings()
    key = s.get("deepseek_api_key") or ""
    masked = (key[:6] + "****" + key[-4:]) if len(key) > 12 else ("****" if key else "")
    vlm_key = s.get("vlm_ocr_api_key") or ""
    vlm_masked = (
        (vlm_key[:4] + "****" + vlm_key[-4:]) if len(vlm_key) > 10
        else ("****" if vlm_key else "")
    )
    return ok({
        "deepseek_api_key_masked": masked,
        "deepseek_base_url": s.get("deepseek_base_url"),
        "deepseek_model": s.get("deepseek_model"),
        "chunk_size": s.get("chunk_size"),
        "chunk_overlap": s.get("chunk_overlap"),
        "top_k": s.get("top_k"),
        "min_score": s.get("min_score"),
        "ocr_model_size": s.get("ocr_model_size"),
        "ocr_ai_correct": bool(s.get("ocr_ai_correct", True)),
        "vlm_ocr_enabled": bool(s.get("vlm_ocr_enabled", False)),
        "vlm_ocr_base_url": s.get("vlm_ocr_base_url") or "",
        "vlm_ocr_model": s.get("vlm_ocr_model") or "",
        "vlm_ocr_api_key_masked": vlm_masked,
    })


@app.put("/api/settings")
@admin_required
def update_settings():
    data = request.get_json(silent=True) or {}
    patch = {}
    if data.get("deepseek_api_key"):
        patch["deepseek_api_key"] = data["deepseek_api_key"].strip()
    if data.get("deepseek_base_url"):
        patch["deepseek_base_url"] = data["deepseek_base_url"].strip()
    if data.get("deepseek_model"):
        patch["deepseek_model"] = data["deepseek_model"].strip()

    # D-01：数值型参数做范围校验，非法值拒绝并给出可读提示，避免切片步长退化为 1 或检索恒空
    def _int(key, lo, hi):
        raw = data.get(key)
        if raw is None:
            return None
        try:
            val = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"参数 {key} 必须是整数")
        if not (lo <= val <= hi):
            raise ValueError(f"参数 {key} 需在 [{lo}, {hi}] 范围内")
        return val

    def _float(key, lo, hi):
        raw = data.get(key)
        if raw is None:
            return None
        try:
            val = float(raw)
        except (TypeError, ValueError):
            raise ValueError(f"参数 {key} 必须是数字")
        if not (lo <= val <= hi):
            raise ValueError(f"参数 {key} 需在 [{lo}, {hi}] 范围内")
        return val

    try:
        chunk_size = _int("chunk_size", 50, 2000)
        chunk_overlap = _int("chunk_overlap", 0, 2000)
        top_k = _int("top_k", 1, 20)
        min_score = _float("min_score", 0.0, 1.0)
    except ValueError as exc:
        return fail(str(exc))

    if chunk_size is not None:
        patch["chunk_size"] = chunk_size
    if chunk_overlap is not None:
        effective_size = chunk_size if chunk_size is not None else int(
            config.load_settings().get("chunk_size", 500)
        )
        if chunk_overlap >= effective_size:
            return fail(f"chunk_overlap 必须小于 chunk_size（当前 chunk_size={effective_size}）")
        patch["chunk_overlap"] = chunk_overlap
    if top_k is not None:
        patch["top_k"] = top_k
    if min_score is not None:
        patch["min_score"] = min_score

    # OCR 增强配置：精度模式 / AI 公式校正 / 可选视觉大模型 OCR
    if "ocr_model_size" in data:
        size = str(data.get("ocr_model_size") or "").strip().lower()
        if size not in ("medium", "small"):
            return fail("ocr_model_size 仅支持 medium 或 small")
        patch["ocr_model_size"] = size
    if "ocr_ai_correct" in data:
        patch["ocr_ai_correct"] = bool(data.get("ocr_ai_correct"))
    if "vlm_ocr_enabled" in data:
        patch["vlm_ocr_enabled"] = bool(data.get("vlm_ocr_enabled"))
    if "vlm_ocr_base_url" in data:
        patch["vlm_ocr_base_url"] = str(data.get("vlm_ocr_base_url") or "").strip()
    if "vlm_ocr_model" in data:
        patch["vlm_ocr_model"] = str(data.get("vlm_ocr_model") or "").strip()
    if data.get("vlm_ocr_api_key"):
        patch["vlm_ocr_api_key"] = str(data["vlm_ocr_api_key"]).strip()

    config.save_settings(patch)
    return ok(msg="设置已保存")


@app.get("/api/llm/status")
@auth_required
def llm_status_api():
    return ok(llm_service.llm_status())


@app.get("/api/stats/dashboard")
@admin_required
def stats_dashboard():
    """管理员数据看板：聚合用户、批改记录、错题与知识库统计。"""
    db = get_db()
    user_count = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    record_count = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    mistake_count = db.execute("SELECT COUNT(*) FROM mistakes").fetchone()[0]
    mastered_count = db.execute(
        "SELECT COUNT(*) FROM mistakes WHERE mastered=1"
    ).fetchone()[0]
    mastery_rate = round(mastered_count / mistake_count * 100, 1) if mistake_count else 0

    scores = [
        r[0] for r in db.execute(
            "SELECT score FROM records WHERE score IS NOT NULL AND score != ''"
        ).fetchall()
    ]
    avg_score = None
    if scores:
        nums = []
        for score in scores:
            try:
                nums.append(float(str(score)))
            except (TypeError, ValueError):
                continue
        if nums:
            avg_score = round(sum(nums) / len(nums), 1)

    record_subjects = db.execute(
        "SELECT subject, COUNT(*) AS cnt FROM records"
        " WHERE subject IS NOT NULL AND subject != ''"
        " GROUP BY subject ORDER BY cnt DESC, subject"
    ).fetchall()
    mistake_subjects = db.execute(
        "SELECT subject, COUNT(*) AS cnt FROM mistakes"
        " WHERE subject IS NOT NULL AND subject != ''"
        " GROUP BY subject ORDER BY cnt DESC, subject"
    ).fetchall()

    today = datetime.date.today()
    recent_7d = []
    for i in range(6, -1, -1):
        day = today - datetime.timedelta(days=i)
        key = day.strftime("%Y-%m-%d")
        count = db.execute(
            "SELECT COUNT(*) FROM records WHERE created_at LIKE ?", (key + "%",)
        ).fetchone()[0]
        recent_7d.append({"date": day.strftime("%m-%d"), "count": count})

    knowledge = rag_engine.stats()
    return ok({
        "user_count": user_count,
        "record_count": record_count,
        "mistake_count": mistake_count,
        "mastered_count": mastered_count,
        "mastery_rate": mastery_rate,
        "avg_score": avg_score,
        "knowledge_doc_count": knowledge.get("doc_count", 0),
        "knowledge_chunk_count": knowledge.get("chunk_count", 0),
        "record_subjects": [
            {"subject": r["subject"], "count": r["cnt"]} for r in record_subjects
        ],
        "mistake_subjects": [
            {"subject": r["subject"], "count": r["cnt"]} for r in mistake_subjects
        ],
        "recent_7d": recent_7d,
    })


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=5000, debug=False)
