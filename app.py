"""买前议会 · 第一版后端。

FastAPI + sqlite3。所有接口都在 /api 下，静态页挂在根路径。
"""
import json
import os
import random
import socket
import sqlite3
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import ai
import db

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REVIEW_HOURS = 24  # 评议持续时长，发起人可以提前结束

REASON_TAGS = ["确实需要", "已有类似的", "用得很少", "价格虚高", "有更便宜的替代", "一时冲动"]
VOTE_CHOICES = {"support": "支持买", "oppose": "反对", "unsure": "拿不准"}
DECISIONS = {"buy": "买了原商品", "alt": "买了更便宜的替代", "wait": "暂缓", "drop": "放弃"}

ai.load_env()
app = FastAPI(title="买前议会 v1")

# ------------------------------------------------------------------ 跨域
# 前端部署在 Netlify，接口在这个服务上，属于跨域请求。
# ALLOW_ORIGINS 用逗号分隔多个来源；默认 * 表示全部放行（演示够用，正式建议写死自己的前端域名）。
_ORIGINS = [o.strip() for o in os.environ.get("ALLOW_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ORIGINS or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ------------------------------------------------------------------ 基础工具

def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _uid(x_device: str | None) -> int:
    if not x_device:
        raise HTTPException(status_code=400, detail="缺少设备标识")
    conn = db.connect()
    try:
        row = conn.execute("SELECT id FROM users WHERE device = ?", (x_device,)).fetchone()
        if row:
            return row["id"]
        nickname = f"匿名人{random.randint(1000, 9999)}"
        try:
            cur = conn.execute(
                "INSERT INTO users(device, nickname, created_at) VALUES (?,?,?)",
                (x_device, nickname, _now()),
            )
            conn.commit()
            return cur.lastrowid
        except sqlite3.IntegrityError:
            # 并发首次访问时另一条请求已经建好了这个设备，读回即可
            row = conn.execute("SELECT id FROM users WHERE device = ?", (x_device,)).fetchone()
            if row:
                return row["id"]
            raise
    finally:
        conn.close()


def _refresh_status(conn, row):
    """到期的评议自动关闭，避免每条读取逻辑各写一遍。"""
    if row["status"] == "reviewing" and row["deadline_at"] and row["deadline_at"] <= _now():
        conn.execute(
            "UPDATE applications SET status='closed', closed_at=? WHERE id=?",
            (row["deadline_at"], row["id"]),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (row["id"],)).fetchone()
    return row


def _tallies(conn, app_id: int) -> dict:
    rows = conn.execute(
        "SELECT choice, COUNT(*) AS n FROM votes WHERE application_id=? GROUP BY choice", (app_id,)
    ).fetchall()
    out = {key: 0 for key in VOTE_CHOICES}
    for r in rows:
        if r["choice"] in out:
            out[r["choice"]] = r["n"]
    out["total"] = sum(out[key] for key in VOTE_CHOICES)
    return out


def _tags(conn, app_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT t.tag, COUNT(*) AS n FROM vote_tags t
           JOIN votes v ON v.id = t.vote_id WHERE v.application_id=?
           GROUP BY t.tag ORDER BY n DESC""",
        (app_id,),
    ).fetchall()
    return [{"tag": r["tag"], "count": r["n"]} for r in rows]


def _comments(conn, app_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT c.id, c.content, c.created_at, u.nickname FROM comments c
           JOIN users u ON u.id = c.user_id WHERE c.application_id=?
           ORDER BY c.id ASC""",
        (app_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _card(conn, row, me_id: int) -> dict:
    owner = conn.execute("SELECT nickname FROM users WHERE id=?", (row["owner_id"],)).fetchone()
    votes = _tallies(conn, row["id"])
    my_vote = conn.execute(
        "SELECT choice FROM votes WHERE application_id=? AND voter_id=?", (row["id"], me_id)
    ).fetchone()
    comments = conn.execute(
        "SELECT COUNT(*) AS n FROM comments WHERE application_id=?", (row["id"],)
    ).fetchone()
    return {
        "id": row["id"],
        "title": row["title"],
        "price": row["price"],
        "status": row["status"],
        "owner_name": owner["nickname"] if owner else "—",
        "is_owner": row["owner_id"] == me_id,
        "budget_ratio": round(float(row["budget_ratio"]) * 100, 1),
        "per_use_cost": round(float(row["per_use_cost"]), 1),
        "votes": votes,
        "comment_count": comments["n"],
        "created_at": row["created_at"],
        "published_at": row["published_at"],
        "deadline_at": row["deadline_at"],
        "decision": row["decision"],
        "saved_amount": row["saved_amount"],
        "my_vote": my_vote["choice"] if my_vote else None,
    }


def _detail(conn, row, me_id: int) -> dict:
    card = _card(conn, row, me_id)
    ai_data = json.loads(row["ai_review"]) if row["ai_review"] else None
    card.update(
        {
            "reason": row["reason"],
            "alternative": row["alternative"],
            "alt_price": row["alt_price"],
            "use_per_month": row["use_per_month"],
            "monthly_disposable": row["monthly_disposable"],
            "desire": row["desire"],
            # AI 质询只对发起人展示，其他人看不到，避免评议被带节奏
            "ai": ai_data if row["owner_id"] == me_id else None,
            "ai_source": row["ai_source"] if row["owner_id"] == me_id else None,
            "answers": json.loads(row["answers"]) if row["answers"] else None,
            "tag_summary": _tags(conn, row["id"]),
            "comments": _comments(conn, row["id"]),
            "closed_at": row["closed_at"],
        }
    )
    return card


# ------------------------------------------------------------------ 数据模型

class NicknameIn(BaseModel):
    nickname: str = Field(min_length=1, max_length=16)


class ApplicationIn(BaseModel):
    title: str = Field(min_length=1, max_length=40)
    price: float = Field(gt=0, le=1_000_000)
    reason: str = Field(min_length=4, max_length=300)
    alternative: str = Field(default="", max_length=200)
    alt_price: float | None = Field(default=None, ge=0, le=1_000_000)
    use_per_month: float = Field(gt=0, le=200)
    monthly_disposable: float = Field(gt=0, le=1_000_000)
    desire: int = Field(ge=1, le=5)


class AnswersIn(BaseModel):
    answers: list[str]


class VoteIn(BaseModel):
    choice: str
    tags: list[str] = Field(default_factory=list)


class CommentIn(BaseModel):
    content: str = Field(min_length=1, max_length=200)


class DecisionIn(BaseModel):
    decision: str
    alt_price: float | None = Field(default=None, ge=0)


# ------------------------------------------------------------------ 账号

@app.get("/api/me")
def me(x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        return {"id": row["id"], "nickname": row["nickname"], "created_at": row["created_at"]}
    finally:
        conn.close()


@app.post("/api/me")
def rename(body: NicknameIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        conn.execute("UPDATE users SET nickname=? WHERE id=?", (body.nickname.strip(), uid))
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        return {"id": row["id"], "nickname": row["nickname"]}
    finally:
        conn.close()


@app.get("/api/meta")
def meta():
    return {"tags": REASON_TAGS, "choices": VOTE_CHOICES, "decisions": DECISIONS, "review_hours": REVIEW_HOURS}


# ------------------------------------------------------------------ 申请

@app.get("/api/applications")
def list_applications(
    status: str = "all",
    x_device: str | None = Header(default=None),
):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM applications ORDER BY id DESC").fetchall()
        rows = [_refresh_status(conn, r) for r in rows]
        cards = [_card(conn, r, uid) for r in rows]
        # 只有进入评议的单子会被别人看到；冷静期中的单子只出现在发起人自己的列表里
        if status == "all":
            cards = [c for c in cards if c["status"] != "cooling" or c["is_owner"]]
        elif status == "mine":
            cards = [c for c in cards if c["is_owner"]]
        else:
            cards = [c for c in cards if c["status"] == status]
        # 评议中的排前面，其次冷静期、已截止、已决定，同状态按新到旧
        order = {"reviewing": 0, "cooling": 1, "closed": 2, "decided": 3}
        cards.sort(key=lambda c: (order.get(c["status"], 9), -c["id"]))
        return {"items": cards}
    finally:
        conn.close()


@app.post("/api/applications")
def create_application(body: ApplicationIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    data = body.model_dump()
    data["budget_ratio"] = data["price"] / data["monthly_disposable"]
    data["per_use_cost"] = data["price"] / (data["use_per_month"] * 12)
    review, source, err = ai.generate(data)
    conn = db.connect()
    try:
        cur = conn.execute(
            """INSERT INTO applications(owner_id, title, price, reason, alternative, alt_price,
                   use_per_month, monthly_disposable, desire, budget_ratio, per_use_cost,
                   status, ai_review, ai_source, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,'cooling',?,?,?)""",
            (
                uid, data["title"].strip(), data["price"], data["reason"].strip(),
                data["alternative"].strip(), data["alt_price"], data["use_per_month"],
                data["monthly_disposable"], data["desire"], round(data["budget_ratio"], 4),
                round(data["per_use_cost"], 2), json.dumps(review, ensure_ascii=False),
                source, _now(),
            ),
        )
        app_id = cur.lastrowid
        conn.execute(
            "INSERT INTO ai_calls(application_id, provider, ok, latency_ms, error, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (app_id, source, 1 if source == "llm" else 0,
             data.get("_ai_latency_ms", 0), err[:120] if err else None, _now()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.get("/api/applications/{app_id}")
def get_application(app_id: int, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        row = _refresh_status(conn, row)
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.post("/api/applications/{app_id}/answers")
def publish(app_id: int, body: AnswersIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        if row["owner_id"] != uid:
            raise HTTPException(status_code=403, detail="只有发起人可以发布")
        if row["status"] != "cooling":
            raise HTTPException(status_code=409, detail="这条申请已经不在冷静期")
        answers = [a.strip() for a in body.answers if a and a.strip()]
        if len(answers) < 3:
            raise HTTPException(status_code=400, detail="三个追问都要答一句，才算想清楚")
        conn.execute(
            """UPDATE applications SET answers=?, status='reviewing', published_at=?,
                   deadline_at=? WHERE id=?""",
            (json.dumps(answers, ensure_ascii=False), _now(),
             db.iso_after(REVIEW_HOURS), app_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.post("/api/applications/{app_id}/votes")
def vote(app_id: int, body: VoteIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    if body.choice not in VOTE_CHOICES:
        raise HTTPException(status_code=400, detail="投票选项不对")
    tags = [t for t in body.tags if t in REASON_TAGS][:3]
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        row = _refresh_status(conn, row)
        if row["owner_id"] == uid:
            raise HTTPException(status_code=403, detail="发起人不能给自己的申请投票")
        if row["status"] != "reviewing":
            raise HTTPException(status_code=409, detail="评议已经结束")
        try:
            cur = conn.execute(
                "INSERT INTO votes(application_id, voter_id, choice, created_at) VALUES (?,?,?,?)",
                (app_id, uid, body.choice, _now()),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(status_code=409, detail="你已经投过这一单了，一人一票")
        for tag in tags:
            conn.execute("INSERT INTO vote_tags(vote_id, tag) VALUES (?,?)", (cur.lastrowid, tag))
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.post("/api/applications/{app_id}/comments")
def comment(app_id: int, body: CommentIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        row = _refresh_status(conn, row)
        if row["status"] == "cooling":
            raise HTTPException(status_code=409, detail="这条申请还在冷静期，没开放评议")
        conn.execute(
            "INSERT INTO comments(application_id, user_id, content, created_at) VALUES (?,?,?,?)",
            (app_id, uid, body.content.strip(), _now()),
        )
        conn.commit()
        return {"ok": True}
    finally:
        conn.close()


@app.post("/api/applications/{app_id}/close")
def close(app_id: int, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        if row["owner_id"] != uid:
            raise HTTPException(status_code=403, detail="只有发起人可以结束评议")
        if row["status"] != "reviewing":
            raise HTTPException(status_code=409, detail="当前不在评议中")
        conn.execute(
            "UPDATE applications SET status='closed', closed_at=? WHERE id=?", (_now(), app_id)
        )
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.post("/api/applications/{app_id}/decision")
def decide(app_id: int, body: DecisionIn, x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    if body.decision not in DECISIONS:
        raise HTTPException(status_code=400, detail="结果选项不对")
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="申请的这条不存在")
        if row["owner_id"] != uid:
            raise HTTPException(status_code=403, detail="只有发起人可以做决定")
        row = _refresh_status(conn, row)
        if row["status"] != "closed":
            raise HTTPException(status_code=409, detail="评议还没结束")
        saved = 0.0
        if body.decision == "drop":
            saved = float(row["price"])
        elif body.decision == "alt":
            alt_price = body.alt_price if body.alt_price is not None else row["alt_price"]
            if alt_price is None:
                raise HTTPException(status_code=400, detail="买替代品要填实际花的钱")
            saved = max(float(row["price"]) - float(alt_price), 0.0)
        conn.execute(
            "UPDATE applications SET status='decided', decision=?, saved_amount=? WHERE id=?",
            (body.decision, round(saved, 2), app_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        return _detail(conn, row, uid)
    finally:
        conn.close()


@app.get("/api/stats")
def stats(x_device: str | None = Header(default=None)):
    uid = _uid(x_device)
    conn = db.connect()
    try:
        submitted = conn.execute(
            "SELECT COUNT(*) n FROM applications WHERE owner_id=?", (uid,)
        ).fetchone()["n"]
        saved = conn.execute(
            "SELECT COALESCE(SUM(saved_amount),0) s FROM applications WHERE owner_id=?", (uid,)
        ).fetchone()["s"]
        dropped = conn.execute(
            "SELECT COUNT(*) n FROM applications WHERE owner_id=? AND decision IN ('drop','alt')",
            (uid,),
        ).fetchone()["n"]
        voted = conn.execute("SELECT COUNT(*) n FROM votes WHERE voter_id=?", (uid,)).fetchone()["n"]
        comments = conn.execute("SELECT COUNT(*) n FROM comments WHERE user_id=?", (uid,)).fetchone()["n"]
        return {
            "submitted": submitted,
            "saved": round(saved, 2),
            "dropped": dropped,
            "voted": voted,
            "commented": comments,
        }
    finally:
        conn.close()


# ------------------------------------------------------------------ 静态页

@app.exception_handler(HTTPException)
def http_error(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})


@app.on_event("startup")
def _startup():
    db.init_db()
    ip = "127.0.0.1"
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    port = os.environ.get("PORT", "8000")
    print(f"\n  本机打开： http://127.0.0.1:{port}")
    print(f"  手机扫码： http://{ip}:{port}\n")


# 本地一体化运行时挂着前端页面；只部署后端时可没有 static 目录，跳过即可
_STATIC_DIR = os.path.join(BASE_DIR, "static")
if os.path.isdir(_STATIC_DIR):
    app.mount("/", StaticFiles(directory=_STATIC_DIR, html=True), name="static")
