"""Claude API の使用量の記録と、週次の料金レポート。

料金は下の表から計算した目安。正確な金額は Anthropic Console の Usage で確認する。
"""

import uuid
from collections import defaultdict
from datetime import datetime, timedelta

import config
import store

# 100 万トークンあたりの米ドル（入力, 出力）。キャッシュ書き込みは入力の 1.25 倍
PRICES = {
    "claude-fable-5-1": (10.00, 50.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
# キャッシュ読み込みの入力単価に対する倍率（表にないモデルは 0.1 倍）
CACHE_READ_RATE = {"claude-fable-5-1": 0.025, "claude-opus-5-5": 0.05}
CACHE_WRITE_RATE = 1.25
# Haiku 5.5 はプロンプトが 10 万トークンを超えると単価が上がる
HAIKU_LONG_PROMPT = 100_000
HAIKU_LONG_PRICES = (0.50, 2.50)

# nudge は以前の LLM による声かけ（今は使っていない。過去 90 日の記録が残っている間の表示用）
PURPOSE_LABELS = {"chat": "会話", "morning": "朝のブリーフィング", "report": "日報作成", "nudge": "声かけ（旧）"}


def record(purpose: str, response) -> None:
    """API の応答から使用量を記録する。記録に失敗しても本処理は止めない。"""
    try:
        u = response.usage
        store.put_usage(
            config.now().isoformat(),
            uuid.uuid4().hex[:8],
            {
                "purpose": purpose,
                # フォールバックが動いた場合は実際に応答したモデルになる
                "model": response.model,
                "input": u.input_tokens or 0,
                "output": u.output_tokens or 0,
                "cache_write": u.cache_creation_input_tokens or 0,
                "cache_read": u.cache_read_input_tokens or 0,
            },
        )
    except Exception as e:
        print(f"usage record failed: {e!r}")


def cost_usd(item: dict) -> float:
    model = item["model"]
    input_price, output_price = PRICES.get(model, PRICES["claude-opus-5-5"])
    prompt_tokens = int(item["input"]) + int(item["cache_write"]) + int(item["cache_read"])
    if model == "claude-haiku-5-5" and prompt_tokens > HAIKU_LONG_PROMPT:
        input_price, output_price = HAIKU_LONG_PRICES
    cache_read_price = input_price * CACHE_READ_RATE.get(model, 0.1)
    return (
        int(item["input"]) * input_price
        + int(item["cache_write"]) * input_price * CACHE_WRITE_RATE
        + int(item["cache_read"]) * cache_read_price
        + int(item["output"]) * output_price
    ) / 1_000_000


def _usd(cost: float) -> str:
    return "<$0.01" if 0 < cost < 0.005 else f"${cost:.2f}"


def _items_between(start: datetime, end: datetime) -> list[dict]:
    return store.usage_between(start.isoformat(), end.isoformat())


def weekly_report() -> str:
    now = config.now()
    week_start = now - timedelta(days=7)
    items = _items_between(week_start, now)
    prev_total = sum(cost_usd(i) for i in _items_between(week_start - timedelta(days=7), week_start))

    total = sum(cost_usd(i) for i in items)
    by_purpose: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    by_model: dict[str, list[float]] = defaultdict(lambda: [0, 0.0])
    for item in items:
        cost = cost_usd(item)
        for bucket, key in ((by_purpose, item["purpose"]), (by_model, item["model"])):
            bucket[key][0] += 1
            bucket[key][1] += cost
    tokens = {k: sum(int(i[k]) for i in items) for k in ("input", "output", "cache_write", "cache_read")}
    prompt_total = tokens["input"] + tokens["cache_write"] + tokens["cache_read"]

    lines = [
        "## 今週の Claude API 料金（目安）",
        f"{week_start:%m/%d} 〜 {now:%m/%d}",
        "",
        f"**合計：{_usd(total)}**（API 呼び出し {len(items)} 回）",
    ]
    if prev_total:
        diff = total - prev_total
        lines.append(f"先週：{_usd(prev_total)}（{'+' if diff >= 0 else '−'}${abs(diff):.2f}）")
    lines.append(f"このペースだと 1 か月で約 {_usd(total / 7 * 30)}")

    if items:
        lines += ["", "### 用途別", "| 用途 | 回数 | 料金 |", "|---|---|---|"]
        for purpose, (count, cost) in sorted(by_purpose.items(), key=lambda kv: -kv[1][1]):
            lines.append(f"| {PURPOSE_LABELS.get(purpose, purpose)} | {count} | {_usd(cost)} |")
        lines += ["", "### モデル別", "| モデル | 回数 | 料金 |", "|---|---|---|"]
        for model, (count, cost) in sorted(by_model.items(), key=lambda kv: -kv[1][1]):
            lines.append(f"| {model} | {count} | {_usd(cost)} |")
        lines += [
            "",
            "### トークン数",
            f"- 入力：{prompt_total:,}（うちキャッシュ読み込み {tokens['cache_read']:,}）",
            f"- 出力：{tokens['output']:,}",
        ]
        if prompt_total:
            lines.append(f"- キャッシュヒット率：{tokens['cache_read'] / prompt_total:.0%}")
    lines += ["", "_正確な金額は Anthropic Console の Usage で確認できます。_"]
    return "\n".join(lines)
