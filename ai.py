"""AI 层：反方质询的生成、校验与兜底。

约定：模型只读用户填写的字段，不查外部商品信息；输出必须是固定结构的 JSON。
任何一步不满足（没有密钥、请求失败、字段缺失、条数不够），都退回到本地模板，
页面上不会出现空白或报错。
"""
import json
import os
import time
import urllib.error
import urllib.request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

REQUIRED_KEYS = ("keep", "pause", "questions", "experiments")


def load_env() -> None:
    path = os.path.join(BASE_DIR, ".env")
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _money(x) -> str:
    try:
        return f"{float(x):.0f}"
    except (TypeError, ValueError):
        return "—"


def build_template(app: dict) -> dict:
    """没有模型可用时，用填写内容拼一份同样结构的质询。"""
    price = float(app.get("price") or 0)
    use = float(app.get("use_per_month") or 0)
    disposable = float(app.get("monthly_disposable") or 0)
    ratio = float(app.get("budget_ratio") or 0)
    desire = int(app.get("desire") or 3)
    alt = (app.get("alternative") or "").strip()
    alt_price = app.get("alt_price")
    title = (app.get("title") or "它").strip()

    keep = [
        f"你自己写的理由是「{(app.get('reason') or '想买').strip()[:28]}」，先把这条当作真实需求，不急着否定。",
        f"按每月 {use:g} 次估算，一年摊下来的单次成本约 {float(app.get('per_use_cost') or 0):.1f} 元，"
        f"{'对高频物件不算贵' if use >= 8 else '使用频率偏低，摊薄得慢'}。",
    ][:2]
    if desire >= 4:
        keep.append("购买欲给了高分，说明这不是随手一划，值得认真算一次。")
        keep = keep[-2:]

    pause = []
    if ratio >= 0.15:
        pause.append(f"这笔支出占月可支配收入 {ratio * 100:.0f}%，一次付清会挤压当月其他开销。")
    else:
        pause.append(f"虽然只占月可支配 {ratio * 100:.0f}%，但小额支出攒多了同样会失血。")
    if use < 4:
        pause.append(f"每月只用 {use:g} 次，用不到就会变成占地方的固定资产。")
    if alt:
        pause.append(f"你列的替代方案是「{alt[:26]}」，{('便宜 ' + _money(price - float(alt_price)) + ' 元，') if alt_price else ''}先确认差的那部分是不是真的需要。")
    if not pause:
        pause.append("目前没看到明显漏洞，但要确认它不和你已有的东西功能重叠。")

    questions = [
        f"过去一个月，你有几次想到{title}但没有下单？当时是因为什么停下的？",
        "如果价格明天降一半，你会立刻买吗？如果会，为什么不是现在这个价位就不能买？",
        "家里有没有和它功能重叠的东西？具体是哪一件，最近一次用它是什么时候？",
    ]
    experiments = [
        "先把它放进购物车放七天，中间不点收藏、不刷同类内容。",
        "找身边人借一个功能相近的用三天，再回来写一句感受。",
    ]
    if alt:
        experiments.append(f"先按替代方案「{alt[:22]}」的思路找一件最便宜的顶两周。")

    return {
        "keep": [s for s in keep if s][:2],
        "pause": [s for s in pause if s][:3],
        "questions": questions,
        "experiments": experiments[:3],
    }


def _validate(data) -> bool:
    if not isinstance(data, dict):
        return False
    for key in REQUIRED_KEYS:
        if key not in data or not isinstance(data[key], list):
            return False
        if not all(isinstance(x, str) and x.strip() for x in data[key]):
            return False
    if len(data["questions"]) < 3 or len(data["experiments"]) < 2:
        return False
    if max(len(x) for key in REQUIRED_KEYS for x in data[key]) > 120:
        return False
    return True


def _call_llm(app: dict):
    base = os.environ.get("AI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    key = os.environ.get("AI_API_KEY", "").strip()
    model = os.environ.get("AI_MODEL", "gpt-4o-mini")
    if not key:
        raise RuntimeError("未配置 AI_API_KEY")

    payload = {
        "model": model,
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是一个消费决策的反方质询人。只根据用户填写的申请信息工作，"
                    "不查询、不编造任何外部商品价格、参数或他人评价。语气平实，不打压，不说教。"
                    "只输出 JSON。"
                ),
            },
            {
                "role": "user",
                "content": (
                    "申请信息：\n"
                    + json.dumps(
                        {
                            k: app.get(k)
                            for k in ("title", "price", "reason", "alternative", "alt_price",
                                      "use_per_month", "monthly_disposable", "desire",
                                      "budget_ratio", "per_use_cost")
                        },
                        ensure_ascii=False,
                    )
                    + "\n\n按这个结构输出，不要额外文字：\n"
                    '{"keep":["最值得买的理由，2条"],'
                    '"pause":["最值得缓的理由，2到3条"],'
                    '"questions":["三个能具体回答的追问"],'
                    '"experiments":["两到三个可逆、低成本的验证动作"]}\n'
                    "每条不超过 40 字，问句要能落到具体物品或次数上。"
                ),
            },
        ],
    }

    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    content = body["choices"][0]["message"]["content"]
    content = content.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return json.loads(content)


def generate(app: dict) -> tuple[dict, str, str]:
    """返回 (质询内容, 来源, 错误信息)。来源为 llm 或 template。"""
    started = time.time()
    try:
        data = _call_llm(app)
        if not _validate(data):
            raise ValueError("模型返回的字段不完整")
        cleaned = {k: [x.strip() for x in data[k]] for k in REQUIRED_KEYS}
        return cleaned, "llm", ""
    except Exception as exc:  # noqa: BLE001 - 任何失败都走兜底
        return build_template(app), "template", f"{type(exc).__name__}: {exc}"[:120]
    finally:
        app["_ai_latency_ms"] = int((time.time() - started) * 1000)
