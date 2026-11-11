"""定時ジョブ（朝のブリーフィング・夜の振り返り）と、振り返りへの返信の処理。"""

from datetime import date, timedelta

import config
import github_client
import google_calendar
import llm
import prompts
import slack_api
import store
import usage

ISSUE_DUE_DAYS = 3

MORNING_SCHEMA = {
    "type": "object",
    "properties": {"message": {"type": "string"}, "learning_theme": {"type": "string"}},
    "required": ["message", "learning_theme"],
    "additionalProperties": False,
}

REPORT_SCHEMA = {
    "type": "object",
    "properties": {"report": {"type": "string"}, "reply": {"type": "string"}},
    "required": ["report", "reply"],
    "additionalProperties": False,
}


def _safe(label: str, fn, *args):
    """一部の連携が失敗してもブリーフィング全体は投稿できるようにする。"""
    try:
        return fn(*args)
    except Exception as e:
        print(f"{label} failed: {e!r}")
        return {"error": f"{label} の取得に失敗しました"}


def _yesterday_report(today: date) -> str | None:
    try:
        return github_client.read_file(github_client.daily_report_path(today - timedelta(days=1)))
    except FileNotFoundError:  # 振り返りをしなかった日は日報がない
        return None


def morning() -> None:
    today = config.now().date()
    # 前日以前に完了しなかった ToDo を今日に持ち越す（夜の振り返りに返信しなかった日の取りこぼし対策）
    carried = _safe("ToDo持ち越し", google_calendar.roll_over_undone, today, today)
    data = {
        "today": f"{today.isoformat()} ({'月火水木金土日'[today.weekday()]})",
        "schedule": _safe("予定", google_calendar.list_schedule, today, today),
        "todos": _safe("ToDo", google_calendar.list_todos, today, today),
        "carried_over_todos": carried,
        "issues_due_soon": _safe("Issue", github_client.issues_due_within, today, ISSUE_DUE_DAYS),
        "yesterday_report": _safe("前日の日報", _yesterday_report, today),
        "recent_learning_themes": _safe("学習テーマ履歴", store.recent_themes),
    }
    result = llm.generate_json("morning", prompts.MORNING_INSTRUCTIONS, data, MORNING_SCHEMA)
    slack_api.post_message(slack_api.open_owner_dm(), result["message"])
    store.save_theme(today.isoformat(), result["learning_theme"])


def weekly_cost() -> None:
    slack_api.post_message(slack_api.open_owner_dm(), usage.weekly_report())


def evening() -> None:
    today = config.now().date()
    channel = slack_api.open_owner_dm()
    ts = slack_api.post_message(channel, prompts.REFLECTION_PROMPT)
    store.set_reflection_pending(today.isoformat(), channel, ts)


def handle_reflection(pending: dict, reflection_text: str) -> str:
    """振り返りの返信から日報を作ってコミットし、未完了 ToDo を翌日に回す。返信文を返す。"""
    day = date.fromisoformat(pending["date"])
    tomorrow = day + timedelta(days=1)
    todos = google_calendar.list_todos(day, day)
    undone = [t for t in todos if not t["done"]]

    result = llm.generate_json(
        "report",
        prompts.REPORT_INSTRUCTIONS,
        {
            "date": day.isoformat(),
            "reflection": reflection_text,
            "todos_done": [t["title"] for t in todos if t["done"]],
            "todos_moving_to_tomorrow": [t["title"] for t in undone],
        },
        REPORT_SCHEMA,
    )
    url = github_client.commit_file(github_client.daily_report_path(day), result["report"], f"日報 {day.isoformat()}")
    for todo in undone:
        google_calendar.move_todo(todo["id"], tomorrow)
    store.clear_reflection_pending()
    return f"{result['reply']}\n\n📝 日報: {url}"
