"""数据层：建表、连接、演示数据。

只依赖标准库 sqlite3，数据库文件随项目走，方便演示和复现。
"""
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# 默认把库放在项目下的 data/；Render 挂了持久盘时用环境变量 DATA_DIR 指过去
DATA_DIR = os.environ.get("DATA_DIR") or os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "app.db")


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def iso_after(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device      TEXT UNIQUE NOT NULL,
    nickname    TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id          INTEGER NOT NULL REFERENCES users(id),
    title             TEXT    NOT NULL,
    price             REAL    NOT NULL,
    reason            TEXT    NOT NULL DEFAULT '',
    alternative       TEXT    NOT NULL DEFAULT '',
    alt_price         REAL,
    use_per_month     REAL    NOT NULL DEFAULT 1,
    monthly_disposable REAL   NOT NULL DEFAULT 3000,
    desire            INTEGER NOT NULL DEFAULT 3,
    budget_ratio      REAL    NOT NULL DEFAULT 0,
    per_use_cost      REAL    NOT NULL DEFAULT 0,
    status            TEXT    NOT NULL DEFAULT 'cooling',
    ai_review         TEXT,
    ai_source         TEXT,
    answers           TEXT,
    created_at        TEXT    NOT NULL,
    published_at      TEXT,
    deadline_at       TEXT,
    closed_at         TEXT,
    decision          TEXT,
    saved_amount      REAL,
    is_demo           INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS votes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  INTEGER NOT NULL REFERENCES applications(id),
    voter_id        INTEGER NOT NULL REFERENCES users(id),
    choice          TEXT    NOT NULL,
    created_at      TEXT    NOT NULL,
    UNIQUE (application_id, voter_id)
);

CREATE TABLE IF NOT EXISTS vote_tags (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    vote_id  INTEGER NOT NULL REFERENCES votes(id),
    tag      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS comments (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  INTEGER NOT NULL REFERENCES applications(id),
    user_id         INTEGER NOT NULL REFERENCES users(id),
    content         TEXT    NOT NULL,
    created_at      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_calls (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id  INTEGER,
    provider        TEXT,
    ok              INTEGER NOT NULL DEFAULT 0,
    latency_ms      INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_votes_app ON votes(application_id);
CREATE INDEX IF NOT EXISTS idx_comments_app ON comments(application_id);
"""


def init_db(seed: bool = True) -> None:
    fresh = not os.path.exists(DB_PATH)
    conn = connect()
    conn.executescript(SCHEMA)
    conn.commit()
    if fresh and seed:
        _seed(conn)
    conn.close()


# ---------------------------------------------------------------- 演示数据

DEMO_TAGS = ["确实需要", "已有类似的", "用得很少", "价格虚高", "有更便宜的替代", "一时冲动"]


def _mk_user(conn, device, nickname, created):
    cur = conn.execute(
        "INSERT INTO users(device, nickname, created_at) VALUES (?,?,?)",
        (device, nickname, created),
    )
    return cur.lastrowid


def _mk_app(conn, owner, **kw):
    base = dict(
        alternative="", alt_price=None, answers=None, published_at=None,
        deadline_at=None, closed_at=None, decision=None, saved_amount=None, is_demo=1,
    )
    base.update(kw)
    base["budget_ratio"] = round(base["price"] / max(base["monthly_disposable"], 1), 4)
    per_use = base["price"] / max(base["use_per_month"] * 12, 1)
    base["per_use_cost"] = round(per_use, 2)
    cur = conn.execute(
        """INSERT INTO applications(owner_id, title, price, reason, alternative, alt_price,
               use_per_month, monthly_disposable, desire, budget_ratio, per_use_cost, status,
               ai_review, answers, created_at, published_at, deadline_at, closed_at,
               decision, saved_amount, is_demo)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            owner, base["title"], base["price"], base["reason"], base["alternative"],
            base["alt_price"], base["use_per_month"], base["monthly_disposable"], base["desire"],
            base["budget_ratio"], base["per_use_cost"], base["status"], base.get("ai_review"),
            base["answers"], base["created_at"], base["published_at"], base["deadline_at"],
            base["closed_at"], base["decision"], base["saved_amount"], base["is_demo"],
        ),
    )
    return cur.lastrowid


def _seed(conn):
    now = datetime.now(timezone.utc).replace(microsecond=0)
    t = lambda **kw: (now - timedelta(**kw)).isoformat()

    u_chen = _mk_user(conn, "demo-chen", "陈默", t(hours=30))
    u_man = _mk_user(conn, "demo-man", "小满", t(hours=26))
    u_ji = _mk_user(conn, "demo-ji", "阿吉", t(hours=20))
    u_lin = _mk_user(conn, "demo-lin", "林一", t(hours=18))

    # 评议中：牛仔裤
    a1 = _mk_app(
        conn, u_chen,
        title="第五条牛仔裤", price=399,
        reason="这条版型很好看，我刷到三次了，感觉穿上会显腿长。",
        alternative="同款不同色的旧款还在闲鱼上有，百来块", alt_price=139,
        use_per_month=4, monthly_disposable=2600, desire=4,
        status="reviewing", created_at=t(hours=30), published_at=t(hours=4),
        deadline_at=(now + timedelta(hours=20)).isoformat(),
        ai_review=json.dumps({
            "keep": ["版型符合你已有的穿搭习惯，不是纯跟风。", "单次使用成本不到十元，日常穿着频率撑得住。"],
            "pause": ["衣柜里已有四条牛仔裤，功能重叠明显。", "这笔钱占月可支配收入一成五，超出零花常规。"],
            "questions": ["那四条里最近一个月穿过几条？", "如果只能留一条，你会先扔哪条？", "闲鱼那条百元的，差的是版型还是标签？"],
            "experiments": ["先把旧牛仔裤按一周轮换穿一遍，看缺不缺。", "把这条放进购物车七天，不点收藏也不比价。"],
        }, ensure_ascii=False),
        ai_source="template",
    )
    _mk_vote(conn, a1, u_man, "oppose", ["已有类似的", "一时冲动"], t(hours=3))
    _mk_vote(conn, a1, u_ji, "unsure", ["价格虚高"], t(hours=2))
    _mk_vote(conn, a1, u_lin, "oppose", ["已有类似的"], t(hours=1))
    _mk_comment(conn, a1, u_man, "第四条还没穿旧吧，先穿完再说。", t(hours=3))
    _mk_comment(conn, a1, u_ji, "版型好归好，三百九买条牛仔有点上头。", t(hours=2))

    # 冷静期：键盘
    a2 = _mk_app(
        conn, u_man,
        title="客制化机械键盘套件", price=780,
        reason="想自己装一把，轴体和外壳都能换，写代码会更有手感。",
        alternative="成品键盘六百多，但没有自己装的过程", alt_price=580,
        use_per_month=30, monthly_disposable=1800, desire=5,
        status="cooling", created_at=t(hours=2),
        ai_review=json.dumps({
            "keep": ["每天打字多，输入设备确实值得投入。", "套件可换轴，长期有调整空间，不只是一次性消费。"],
            "pause": ["八百块占月可支配四成三，一次付清会挤压其他开销。", "替代方案便宜两百，功能差别主要在装配过程。"],
            "questions": ["现在是哪把键盘在用，坏在哪？", "装好之后，这把旧的打算怎么处理？", "如果装完手感不合预期，成本谁承担？"],
            "experiments": ["去线下店摸一把同结构的成品，再决定要不要自己装。", "先把旧键盘清理换键帽，用两周看还缺不缺。"],
        }, ensure_ascii=False),
        ai_source="template",
    )

    # 已决定：盲盒
    a3 = _mk_app(
        conn, u_ji,
        title="盲盒一整箱", price=468,
        reason="想凑齐这套的隐藏款，闲鱼单收太麻烦，整箱概率高。",
        alternative="单收缺少的那两个", alt_price=None,
        use_per_month=2, monthly_disposable=2000, desire=3,
        status="decided", created_at=t(hours=72), published_at=t(hours=70),
        deadline_at=t(hours=46), closed_at=t(hours=45),
        decision="drop", saved_amount=468,
        ai_review=json.dumps({
            "keep": ["单收确实费时间，整箱省事。"],
            "pause": ["整箱里重复款大概率过半，实际拿到的不是想要的那两个。"],
            "questions": ["你真正想要的是哪两个？", "剩下那些重复款打算怎么处理？"],
            "experiments": ["先只在闲鱼单收一个最想要的，看满足感够不够。"],
        }, ensure_ascii=False),
        ai_source="template",
    )
    _mk_vote(conn, a3, u_chen, "oppose", ["一时冲动", "有更便宜的替代"], t(hours=50))
    _mk_vote(conn, a3, u_lin, "oppose", ["用得很少"], t(hours=48))
    _mk_comment(conn, a3, u_chen, "整箱开出来一半是重复的，别赌。", t(hours=49))

    # 评议中：耳机
    a4 = _mk_app(
        conn, u_lin,
        title="第三副蓝牙耳机", price=299,
        reason="跑步时戴，之前那副进水了，音质也不行了。",
        alternative="抽屉里还有一副有线的，就是有线不方便", alt_price=None,
        use_per_month=12, monthly_disposable=2200, desire=3,
        status="reviewing", created_at=t(hours=20), published_at=t(hours=8),
        deadline_at=(now + timedelta(hours=16)).isoformat(),
        ai_review=json.dumps({
            "keep": ["跑步场景明确，不是纯收藏。", "每月用十二次，使用频率撑得住这个价位。"],
            "pause": ["有线的还在，先确认是不是真的不能用。", "上一副是进水坏的，新的是不是也会遇到同样的问题。"],
            "questions": ["上一副具体是哪一次进水坏的？", "有线那副最近三个月用过几次？", "如果只买到两百以内的，会差在哪？"],
            "experiments": ["先用有线那副跑三次，记录不方便的地方。", "把想买的型号放购物车七天，看还惦记不惦记。"],
        }, ensure_ascii=False),
        ai_source="template",
    )
    _mk_vote(conn, a4, u_man, "oppose", ["已有类似的"], t(hours=6))
    _mk_vote(conn, a4, u_ji, "unsure", ["用得很少"], t(hours=4))
    _mk_comment(conn, a4, u_man, "有线那副先拿出来跑两天，不行再买。", t(hours=5))

    # 评议中：胶片相机，支持方有一票
    a5 = _mk_app(
        conn, u_ji,
        title="一次性胶片相机", price=168,
        reason="夏天想拍点有颗粒感的照片，玩两次拍完就完事，不用养设备。",
        alternative="手机加滤镜，差的是冲洗的仪式感", alt_price=None,
        use_per_month=2, monthly_disposable=2000, desire=2,
        status="reviewing", created_at=t(hours=6), published_at=t(hours=3),
        deadline_at=(now + timedelta(hours=21)).isoformat(),
        ai_review=json.dumps({
            "keep": ["单价低，玩一次的成本可控，不是长期负担。"],
            "pause": ["每月两次的使用频率撑不起一次性消费的意义，更像买一次体验。"],
            "questions": ["拍完之后胶卷冲洗准备花多少？", "如果拍出来全是废片，会不会觉得亏？"],
            "experiments": ["先借朋友一台拍一卷，看看是不是真的喜欢。", "搜一下本地冲洗价格，再算总成本。"],
        }, ensure_ascii=False),
        ai_source="template",
    )
    _mk_vote(conn, a5, u_man, "support", ["确实需要"], t(hours=2))
    _mk_vote(conn, a5, u_chen, "oppose", ["用得很少"], t(hours=1))
    _mk_comment(conn, a5, u_chen, "一百六十八玩一次，先算上冲洗和废片率。", t(hours=1))

    conn.commit()


def _mk_vote(conn, app_id, user_id, choice, tags, created):
    cur = conn.execute(
        "INSERT INTO votes(application_id, voter_id, choice, created_at) VALUES (?,?,?,?)",
        (app_id, user_id, choice, created),
    )
    for tag in tags:
        conn.execute("INSERT INTO vote_tags(vote_id, tag) VALUES (?,?)", (cur.lastrowid, tag))


def _mk_comment(conn, app_id, user_id, content, created):
    conn.execute(
        "INSERT INTO comments(application_id, user_id, content, created_at) VALUES (?,?,?,?)",
        (app_id, user_id, content, created),
    )
