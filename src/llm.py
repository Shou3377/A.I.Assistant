"""Claude (Anthropic API) 呼び出し。会話の tool use ループと、JSON 形式で結果を得る単発呼び出し。"""

import json
from functools import lru_cache

import anthropic

import config
import instructions
import tools
import usage

MAX_TOOL_ROUNDS = 10
REFUSAL_MESSAGE = "ごめんなさい、その内容にはお答えできませんでした。言い方を変えてもう一度話しかけてみてください。"


@lru_cache(maxsize=1)
def _client() -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=config.secret("anthropic_api_key"), timeout=240)


# サーバー側の自動フォールバック（fallbacks: "default"）に対応しているモデル。Haiku は非対応
FALLBACK_MODELS = {"claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


def _create(
    messages: list,
    *,
    purpose: str,
    effort: str,
    tool_defs: list | None = None,
    output_format: dict | None = None,
):
    output_config = {"effort": effort}
    if output_format:
        output_config["format"] = output_format
    kwargs = {}
    if tool_defs:
        kwargs["tools"] = tool_defs
    model = instructions.model()  # secretary.md の model（なければ config.MODEL）
    if model in FALLBACK_MODELS:
        # 安全フィルタで拒否されたときは、Anthropic 推奨の別モデルでサーバー側が自動で再実行する
        kwargs["betas"] = ["server-side-fallback-2026-07-01"]
        kwargs["fallbacks"] = "default"
    response = _client().beta.messages.create(
        model=model,
        max_tokens=16000,
        system=instructions.system_prompt(),
        messages=messages,
        output_config=output_config,
        # system（secretary.md＋ツールの使い方）とツール定義は固定なので、会話の先頭部分がキャッシュされる
        cache_control={"type": "ephemeral"},
        **kwargs,
    )
    usage.record(purpose, response)
    return response


def _text(response) -> str:
    return "\n".join(b.text for b in response.content if b.type == "text").strip()


def chat(history: list[dict], user_text: str) -> str:
    """会話履歴とユーザーの発言から返答を作る。必要に応じてツールを呼ぶ。"""
    now = config.now()
    stamped = f"[現在日時: {now:%Y-%m-%d (%a) %H:%M} 日本時間]\n{user_text}"
    messages = [*history, {"role": "user", "content": stamped}]

    for _ in range(MAX_TOOL_ROUNDS):
        response = _create(
            messages, purpose="chat", effort="medium", tool_defs=tools.TOOLS
        )

        if response.stop_reason == "refusal":
            return REFUSAL_MESSAGE
        if response.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        if response.stop_reason != "tool_use":
            return _text(response) or "（返答が空でした）"

        # thinking ブロック等も含めてそのまま返す必要がある
        messages.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type == "tool_use":
                content, is_error = tools.execute(block.name, block.input)
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": content, "is_error": is_error}
                )
        messages.append({"role": "user", "content": results})

    return "ツールの呼び出しが多くなりすぎたので、いったん止めました。もう少し具体的に頼んでもらえますか？"


def generate_json(purpose: str, instructions: str, data: dict, schema: dict, effort: str = "medium") -> dict:
    """定時ジョブ用。データと指示を渡し、schema に沿った JSON を返す。purpose は料金レポートの用途名。"""
    content = f"{instructions}\n\n<data>\n{json.dumps(data, ensure_ascii=False, indent=2)}\n</data>"
    response = _create(
        [{"role": "user", "content": content}],
        purpose=purpose,
        effort=effort,
        output_format={"type": "json_schema", "schema": schema},
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined the request")
    return json.loads(_text(response))
