"""DynamoDB アクセス。1 テーブルに会話履歴・重複排除・状態をまとめて保存する。

キー設計:
  CONV#<会話キー>  / <epoch_ms>#<role>   会話履歴（30 日で失効）
  EVENT#<event_id> / -                   Slack イベントの重複排除（1 日で失効）
  STATE            / REFLECTION          夜の振り返りの返信待ち状態
  THEME            / <YYYY-MM-DD>        出題した学習テーマ（60 日で失効）
  USAGE            / <ISO 日時>#<id>      Claude API の使用量（90 日で失効）
  ROUTINE          / <routine_id>         日課の定義（名前・曜日）
  ROUTINELOG#<id>  / <YYYY-MM-DD>         日課を達成した日（連続日数の計算用）
  CARRIED          / <YYYY-MM-DD>         その日に持ち越してきた ToDo の id（7 日で失効）
  TODOLIST         / <YYYY-MM-DD>         「今日のToDoは全部終わったよ」を送った日（2 日で失効）
  REPORT           / <YYYY-MM-DD>         日報を作ったときの日記の断片数と翌日に移した ToDo（30 日で失効）
"""

import time

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

import config

DAY = 24 * 60 * 60

_table = boto3.resource("dynamodb").Table(config.TABLE_NAME)


def _ttl(days: int) -> int:
    return int(time.time()) + days * DAY


def claim_event(event_id: str) -> bool:
    """初めて見るイベントなら True。Slack の再送やタイミング差による二重処理を防ぐ。"""
    try:
        _table.put_item(
            Item={"pk": f"EVENT#{event_id}", "sk": "-", "ttl": _ttl(1)},
            ConditionExpression="attribute_not_exists(pk)",
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def append_message(conv_key: str, role: str, text: str) -> None:
    _table.put_item(
        Item={
            "pk": f"CONV#{conv_key}",
            "sk": f"{time.time_ns() // 1_000_000:015d}#{role}",
            "role": role,
            "text": text,
            "ttl": _ttl(30),
        }
    )


def get_history(conv_key: str, limit: int = config.HISTORY_LIMIT) -> list[dict]:
    """直近 limit 件を Messages API の形式で返す（user 始まり・役割が交互になるよう整える）。"""
    res = _table.query(
        KeyConditionExpression=Key("pk").eq(f"CONV#{conv_key}"),
        ScanIndexForward=False,
        Limit=limit,
    )
    items = list(reversed(res["Items"]))
    messages: list[dict] = []
    for item in items:
        if not messages and item["role"] != "user":
            continue
        if messages and messages[-1]["role"] == item["role"]:
            messages[-1]["content"] += "\n\n" + item["text"]
        else:
            messages.append({"role": item["role"], "content": item["text"]})
    return messages


def set_reflection_pending(date: str, channel: str, ts: str) -> None:
    # 22:00 から翌日 12:00 まで、振り返りメッセージ（ts）へのスレッド返信を振り返りとして扱う
    expires = int(time.time()) + 14 * 60 * 60
    _table.put_item(
        Item={"pk": "STATE", "sk": "REFLECTION", "date": date, "channel": channel, "ts": ts, "ttl": expires}
    )


def get_reflection_pending() -> dict | None:
    item = _table.get_item(Key={"pk": "STATE", "sk": "REFLECTION"}).get("Item")
    # TTL による削除は遅れることがあるので自前でも期限を確認する
    if item and int(item["ttl"]) > time.time():
        return item
    return None


def clear_reflection_pending() -> None:
    _table.delete_item(Key={"pk": "STATE", "sk": "REFLECTION"})


def save_theme(date: str, theme: str) -> None:
    _table.put_item(Item={"pk": "THEME", "sk": date, "theme": theme, "ttl": _ttl(60)})


def recent_themes(limit: int = 14) -> list[str]:
    res = _table.query(KeyConditionExpression=Key("pk").eq("THEME"), ScanIndexForward=False, Limit=limit)
    return [item["theme"] for item in res["Items"]]


def put_usage(at: str, record_id: str, fields: dict) -> None:
    _table.put_item(Item={"pk": "USAGE", "sk": f"{at}#{record_id}", **fields, "ttl": _ttl(90)})


def usage_between(start: str, end: str) -> list[dict]:
    items: list[dict] = []
    kwargs = {"KeyConditionExpression": Key("pk").eq("USAGE") & Key("sk").between(start, end)}
    while True:
        res = _table.query(**kwargs)
        items.extend(res["Items"])
        if "LastEvaluatedKey" not in res:
            return items
        kwargs["ExclusiveStartKey"] = res["LastEvaluatedKey"]


# ---------- 日課 ----------


def _routine(item: dict) -> dict:
    # DynamoDB の数値は Decimal で返るので int に直す
    return {"id": item["sk"], "name": item["name"], "days": [int(d) for d in item["days"]], "created": item["created"]}


def put_routine(routine_id: str, name: str, days: list[int], created: str) -> None:
    _table.put_item(Item={"pk": "ROUTINE", "sk": routine_id, "name": name, "days": days, "created": created})


def get_routine(routine_id: str) -> dict | None:
    item = _table.get_item(Key={"pk": "ROUTINE", "sk": routine_id}).get("Item")
    return _routine(item) if item else None


def list_routines() -> list[dict]:
    res = _table.query(KeyConditionExpression=Key("pk").eq("ROUTINE"))
    return sorted((_routine(i) for i in res["Items"]), key=lambda r: r["created"])


def delete_routine(routine_id: str) -> None:
    _table.delete_item(Key={"pk": "ROUTINE", "sk": routine_id})
    with _table.batch_writer() as batch:
        for day in routine_done_dates(routine_id):
            batch.delete_item(Key={"pk": f"ROUTINELOG#{routine_id}", "sk": day})


def set_routine_done(routine_id: str, day: str, done: bool) -> None:
    key = {"pk": f"ROUTINELOG#{routine_id}", "sk": day}
    if done:
        _table.put_item(Item=key)
    else:
        _table.delete_item(Key=key)


def routine_done_dates(routine_id: str, since: str = "0000-00-00") -> set[str]:
    dates: set[str] = set()
    kwargs = {"KeyConditionExpression": Key("pk").eq(f"ROUTINELOG#{routine_id}") & Key("sk").gte(since)}
    while True:
        res = _table.query(**kwargs)
        dates.update(item["sk"] for item in res["Items"])
        if "LastEvaluatedKey" not in res:
            return dates
        kwargs["ExclusiveStartKey"] = res["LastEvaluatedKey"]


# ---------- ToDo 一覧 ----------


def add_carried_todos(date: str, todo_ids: list[str]) -> None:
    """date の日に持ち越してきた ToDo の id を追加する（朝の持ち越しと日報作成時の翌日移動から呼ぶ）。"""
    if not todo_ids:
        return
    _table.update_item(
        Key={"pk": "CARRIED", "sk": date},
        UpdateExpression="ADD ids :ids SET #ttl = :ttl",
        ExpressionAttributeNames={"#ttl": "ttl"},
        ExpressionAttributeValues={":ids": set(todo_ids), ":ttl": _ttl(7)},
    )


def carried_todo_ids(date: str) -> set[str]:
    item = _table.get_item(Key={"pk": "CARRIED", "sk": date}).get("Item")
    return set(item["ids"]) if item else set()


def mark_all_done_notified(date: str) -> bool:
    """その日はじめてなら記録して True、すでに送っていれば False。"""
    try:
        _table.put_item(
            Item={"pk": "TODOLIST", "sk": date, "ttl": _ttl(2)},
            ConditionExpression="attribute_not_exists(pk)",
        )
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


# ---------- 日報 ----------


def save_report_state(date: str, fragments: int, moved: list[str]) -> None:
    _table.put_item(Item={"pk": "REPORT", "sk": date, "fragments": fragments, "moved": moved, "ttl": _ttl(30)})


def get_report_state(date: str) -> dict | None:
    return _table.get_item(Key={"pk": "REPORT", "sk": date}).get("Item")
