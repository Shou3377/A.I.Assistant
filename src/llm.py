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

# 状態を変えるツール。これが成功した後に API エラーなどで止まったら、済んだ操作として返答に残す
WRITE_TOOL_LABELS = {
    "add_todo": "ToDoを追加",
    "complete_todo": "ToDoを完了",
    "update_todo": "ToDoを変更",
    "move_todo": "ToDoを移動",
    "delete_todo": "ToDoを削除",
    "add_event": "予定を追加",
    "update_event": "予定を変更",
    "delete_event": "予定を削除",
    "add_routine": "日課を追加",
    "update_routine": "日課を変更",
    "delete_routine": "日課を削除",
    "check_routine": "日課を記録",
    "create_issue": "Issueを作成",
    "close_issue": "Issueをクローズ",
    "commit_daily_report": "日報をコミット",
}


class PartialFailure(Exception):
    """書き込み系のツールが成功した後に、返答を作り終える前に失敗した。done は済んだ操作の説明。"""

    def __init__(self, done: list[str], cause: Exception):
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.done = done
        self.cause = cause


def _describe(name: str, args: dict, content: str) -> str:
    """済んだ操作を「ToDoを追加: 本を返す」のような 1 行にする。"""
    detail = None
    if isinstance(args, dict):
        detail = args.get("title") or args.get("name") or (f"#{args['number']}" if args.get("number") else None)
    if not detail:
        try:
            result = json.loads(content)
            if isinstance(result, dict):
                detail = result.get("title") or result.get("name")
        except ValueError:
            pass
    label = WRITE_TOOL_LABELS[name]
    return f"{label}: {detail}" if detail else label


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
    done: list[str] = []  # 成功した書き込み系ツールの説明
    try:
        return _chat_loop(messages, done)
    except Exception as e:
        # ToDo の登録などが済んだ後に止まった場合、単なるエラーと区別できるよう済んだ操作を添えて投げ直す
        if done:
            raise PartialFailure(done, e) from e
        raise


def _chat_loop(messages: list, done: list[str]) -> str:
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
                if not is_error and block.name in WRITE_TOOL_LABELS:
                    done.append(_describe(block.name, block.input, content))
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
