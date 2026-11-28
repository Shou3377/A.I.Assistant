"""Slack Web API の薄いラッパーと署名検証。受付モードでも使うので標準ライブラリのみで書く。"""

import hashlib
import hmac
import json
import time
import urllib.request

import config

SLACK_API = "https://slack.com/api/"
# Slack の markdown ブロックは 1 ブロックあたり 12,000 文字まで
MARKDOWN_BLOCK_LIMIT = 12000


def verify_signature(headers: dict[str, str], raw_body: str) -> bool:
    """https://api.slack.com/authentication/verifying-requests-from-slack"""
    timestamp = headers.get("x-slack-request-timestamp", "")
    signature = headers.get("x-slack-signature", "")
    if not timestamp.isdigit() or not signature:
        return False
    # リプレイ攻撃対策：5 分以上前のリクエストは拒否
    if abs(time.time() - int(timestamp)) > 60 * 5:
        return False
    base = f"v0:{timestamp}:{raw_body}".encode()
    expected = "v0=" + hmac.new(config.secret("slack_signing_secret").encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def _call(method: str, payload: dict) -> dict:
    req = urllib.request.Request(
        SLACK_API + method,
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Authorization": f"Bearer {config.secret('slack_bot_token')}",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as res:
        body = json.loads(res.read())
    if not body.get("ok"):
        raise RuntimeError(f"Slack {method} failed: {body.get('error')}")
    return body


def _markdown_payload(text: str) -> dict:
    # markdown ブロックなら Claude が書く普通の Markdown をそのまま表示できる
    text = text[:MARKDOWN_BLOCK_LIMIT]
    return {"text": text, "blocks": [{"type": "markdown", "text": text}]}


def post_message(channel: str, text: str, thread_ts: str | None = None) -> str:
    """メッセージを投稿し、その ts を返す。"""
    payload = {"channel": channel, **_markdown_payload(text)}
    if thread_ts:
        payload["thread_ts"] = thread_ts
    return _call("chat.postMessage", payload)["ts"]


def update_message(channel: str, ts: str, text: str) -> None:
    _call("chat.update", {"channel": channel, "ts": ts, **_markdown_payload(text)})


def add_reaction(channel: str, ts: str, name: str) -> None:
    _call("reactions.add", {"channel": channel, "timestamp": ts, "name": name})


def open_owner_dm() -> str:
    """オーナーとの DM チャンネル ID を返す（週次料金レポートなどの投稿先）。"""
    res = _call("conversations.open", {"users": config.secret("slack_owner_user_id")})
    return res["channel"]["id"]


def post_channel() -> str:
    """朝のブリーフィング・夜の振り返りの投稿先。SSM の slack_post_channel_id がなければオーナーとの DM。"""
    return config.optional("slack_post_channel_id") or open_owner_dm()


def diary_channel() -> str | None:
    """日記チャンネル（SSM の slack_diary_channel_id）。未設定なら日記機能は使わない。"""
    return config.optional("slack_diary_channel_id")
