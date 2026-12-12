"""Lambda エントリポイント。1 つの関数が 3 つのモードで動く。

1. 受付モード   : Lambda Function URL 経由の Slack イベント。署名検証して自分を非同期で呼び、即 200 を返す
2. ワーカーモード: 受付モードからの非同期呼び出し。Claude で返答を作って Slack に投稿する
3. 定時ジョブ   : EventBridge Scheduler からの {"job": "morning" | "evening" | "weekly_cost" | "todo_list" | "daily_report"}

日記チャンネル（SSM の slack_diary_channel_id）への投稿は、ワーカーモードで日報ファイルに追記するだけで Claude は呼ばない。

受付モードは Slack の 3 秒ルールに間に合わせるため、重いライブラリ（anthropic, google）を import しない。
"""

import base64
import json
import os
import re
import traceback

import boto3

import config
import errors
import slack_api
import store

MENTION = re.compile(r"<@[A-Z0-9]+>")
THINKING = "考え中…"

_lambda = boto3.client("lambda")


def handler(event, context):
    if "http" in event.get("requestContext", {}):
        return receive(event)
    if event.get("type") == "slack_event":
        return process_slack_event(event["event"])
    if event.get("job") in ("morning", "evening", "weekly_cost", "todo_list", "daily_report"):
        import jobs

        getattr(jobs, event["job"])()
        return {"ok": True}
    raise ValueError(f"unknown event: {json.dumps(event)[:200]}")


# ---------- 受付モード ----------


def _response(status: int, body: str = "", headers: dict | None = None) -> dict:
    return {"statusCode": status, "headers": headers or {"Content-Type": "text/plain"}, "body": body}


def _is_diary_channel(channel: str | None) -> bool:
    diary = slack_api.diary_channel()
    return bool(diary) and channel == diary


def _should_handle(ev: dict) -> bool:
    if ev.get("bot_id"):
        return False
    if ev.get("user") != config.secret("slack_owner_user_id"):  # 個人用なのでオーナー以外には反応しない
        return False
    # 日記チャンネルの投稿はすべて日記の断片として扱う（画像付きの投稿 file_share も本文を記録する）。
    # メンション付きの投稿は app_mention でも届くので、message の方だけ扱う
    if _is_diary_channel(ev.get("channel")):
        return ev.get("type") == "message" and ev.get("subtype") in (None, "file_share")
    if ev.get("subtype"):  # 編集・削除などは無視
        return False
    if ev.get("type") == "app_mention":
        return True
    if ev.get("type") != "message":
        return False
    if ev.get("channel_type") == "im":
        return True
    # チャンネルの普通の発言（message.channels を購読しているとき）は、夜の振り返りスレッドへの返信だけ扱う。
    # メンション付きの発言は app_mention でも届くので、二重に処理しないようここでは除く
    if ev.get("thread_ts") and not MENTION.search(ev.get("text", "")):
        return _is_reflection_thread(ev["channel"], ev["thread_ts"])
    return False


def _is_reflection_thread(channel: str, thread_ts: str | None) -> bool:
    pending = store.get_reflection_pending()
    return bool(pending) and channel == pending["channel"] and thread_ts == pending["ts"]


def receive(event: dict) -> dict:
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}

    if not slack_api.verify_signature(headers, raw):
        return _response(401, "invalid signature")

    # Slack の再送（コールドスタートで 3 秒を超えた場合など）は event_id の重複チェックで弾く
    payload = json.loads(raw)
    if payload.get("type") == "url_verification":
        return _response(200, payload["challenge"])

    ev = payload.get("event", {})
    if payload.get("type") == "event_callback" and _should_handle(ev) and store.claim_event(payload["event_id"]):
        _lambda.invoke(
            FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"],
            InvocationType="Event",
            Payload=json.dumps({"type": "slack_event", "event": ev}).encode(),
        )
    return _response(200)


# ---------- ワーカーモード ----------


def process_slack_event(ev: dict) -> dict:
    if _is_diary_channel(ev["channel"]) and not _is_reflection_thread(ev["channel"], ev.get("thread_ts")):
        return record_diary(ev)

    text = MENTION.sub("", ev.get("text", "")).strip()
    if not text:
        return {"ok": True}

    channel = ev["channel"]
    thread_ts = ev.get("thread_ts")
    # DM でもチャンネルでも、ユーザーがスレッドで書いたときだけスレッドで返す
    reply_ts = thread_ts
    conv_key = channel if reply_ts is None else f"{channel}:{reply_ts}"

    placeholder = slack_api.post_message(channel, THINKING, reply_ts)
    try:
        # 投稿先が DM でもチャンネル（#general など）でも、振り返りスレッドへの返信を日報として扱う
        pending = store.get_reflection_pending()
        # 日報として扱うのは振り返りメッセージへのスレッド返信だけ。スレッド外の発言は通常の会話（ツールあり）に回す
        if pending and channel == pending["channel"] and thread_ts == pending["ts"]:
            import jobs

            answer = jobs.handle_reflection(pending, text, ev["ts"])
        else:
            import llm

            answer = llm.chat(store.get_history(conv_key), text)
    except Exception as e:
        traceback.print_exc()
        answer = errors.reply_for(e)
        slack_api.update_message(channel, placeholder, answer)
        # ToDo の登録などが済んでいれば、次に話しかけたとき Iza が分かるよう履歴に残す
        if getattr(e, "done", None):
            _save_history(conv_key, text, answer)
        return {"ok": True}
    slack_api.update_message(channel, placeholder, answer)
    _save_history(conv_key, text, answer)
    return {"ok": True}


def _save_history(conv_key: str, text: str, answer: str) -> None:
    """会話履歴の保存。失敗しても、もう送った返答をエラー表示で上書きしない。"""
    try:
        store.append_message(conv_key, "user", text)
        store.append_message(conv_key, "assistant", answer)
    except Exception:
        traceback.print_exc()


def record_diary(ev: dict) -> dict:
    """日記チャンネルの投稿を日報ファイルの `## 日記` に追記する。返信はせず、リアクションで受け付けを伝える。"""
    import diary

    text = diary.clean_slack_text(ev.get("text", ""))
    if not text:
        return {"ok": True}
    try:
        diary.record(text, ev["ts"])
        slack_api.add_reaction(ev["channel"], ev["ts"], "white_check_mark")
    except Exception:
        traceback.print_exc()
        slack_api.add_reaction(ev["channel"], ev["ts"], "x")
    return {"ok": True}
