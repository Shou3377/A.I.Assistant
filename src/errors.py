"""Slack に出すエラー文の組み立て。受付モードからも読めるよう標準ライブラリだけで書く。"""


def describe(e: BaseException) -> str:
    """例外を 1 行で表し、直し方が分かるものは一言添える。"""
    text = f"`{type(e).__name__}: {e}`"
    if type(e).__name__ == "AuthenticationError" and type(e).__module__.startswith("anthropic"):
        text += "\nClaude の API キーが無効になっているようです。SSM の anthropic_api_key を確認してください。"
    return text


def reply_for(e: BaseException) -> str:
    """会話の途中で失敗したときの返答。ToDo の登録などが済んでいれば、それを先に伝える（llm.PartialFailure）。"""
    done = getattr(e, "done", None)
    cause = getattr(e, "cause", None) or e
    if done:
        lines = ["次の操作は済んでいます。そのあと返答を作るところでエラーになりました。"]
        lines += [f"- {d}" for d in done]
        lines += ["", f"エラー: {describe(cause)}"]
        return "\n".join(lines)
    return f"エラーが発生しました: {describe(cause)}"
