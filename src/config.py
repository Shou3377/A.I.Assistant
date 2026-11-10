"""設定と秘密情報の読み込み。秘密情報はすべて SSM Parameter Store から取得する。"""

import os
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

import boto3

SSM_PREFIX = os.environ.get("SSM_PREFIX", "/ai-secretary").rstrip("/")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "claude-sonnet-5-5")  # Slack での会話
JOB_MODEL = os.environ.get("JOB_MODEL", "claude-haiku-5-5")  # 定時ジョブ（形式の決まった作業）
HISTORY_LIMIT = int(os.environ.get("HISTORY_LIMIT", "20"))
TABLE_NAME = os.environ.get("TABLE_NAME", "")
TZ = ZoneInfo(os.environ.get("TZ_NAME", "Asia/Tokyo"))

# SSM に登録するパラメータ名（{SSM_PREFIX}/{name}）
REQUIRED_PARAMS = [
    "anthropic_api_key",
    "slack_bot_token",
    "slack_signing_secret",
    "slack_owner_user_id",
    "google_service_account_json",
    "google_todo_calendar_id",
    "github_token",
    "github_repo",
]
OPTIONAL_PARAMS = ["google_schedule_calendar_id"]


@lru_cache(maxsize=1)
def _load_all() -> dict[str, str]:
    """プレフィックス配下のパラメータを一括取得し、Lambda コンテナ内でキャッシュする。"""
    ssm = boto3.client("ssm")
    params: dict[str, str] = {}
    paginator = ssm.get_paginator("get_parameters_by_path")
    for page in paginator.paginate(Path=SSM_PREFIX, Recursive=True, WithDecryption=True):
        for p in page["Parameters"]:
            params[p["Name"][len(SSM_PREFIX) + 1 :]] = p["Value"]
    missing = [name for name in REQUIRED_PARAMS if name not in params]
    if missing:
        raise RuntimeError(f"SSM parameters missing under {SSM_PREFIX}: {', '.join(missing)}")
    return params


def secret(name: str) -> str:
    return _load_all()[name]


def optional(name: str) -> str | None:
    return _load_all().get(name) or None


def now() -> datetime:
    return datetime.now(TZ)
