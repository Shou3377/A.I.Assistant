"""定時ジョブ（朝のブリーフィング・夜の振り返り・翌朝の日報作成など）と、振り返りへの返信の処理。"""

from datetime import date, timedelta

import config
import diary
import github_client
import google_calendar
import instructions
import llm
import prompts
import routines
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
    "properties": {
        "report": {"type": "string"},
        "reply": {"type": "string"},
        "routines_done": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["report", "reply", "routines_done"],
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


def _routines_for_morning(today: date) -> list[dict]:
    return [{"name": r["name"], "streak": r["streak"]} for r in routines.status(today, scheduled_only=True)]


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
        "routines_today": _safe("日課", _routines_for_morning, today),
    }
    result = llm.generate_json("morning", prompts.MORNING_INSTRUCTIONS, data, MORNING_SCHEMA)
    slack_api.post_message(slack_api.post_channel(), result["message"])
    store.save_theme(today.isoformat(), result["learning_theme"])


NUDGE_LOOKAHEAD_DAYS = 7

NUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "send": {"type": "boolean"},
        "message": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["send", "message", "reason"],
    "additionalProperties": False,
}


def nudge() -> None:
    """ToDo のたまり具合と労力を見て、必要なときだけオーナーに DM で声をかける。"""
    now = config.now()
    today = now.date()
    upcoming = google_calendar.list_todos(today, today + timedelta(days=NUDGE_LOOKAHEAD_DAYS), include_done=False)
    if not upcoming:  # 未完了の ToDo がなければ Claude を呼ばずに終わる
        return
    data = {
        "now": f"{now:%Y-%m-%d (%a) %H:%M}",
        "todos_today": [t for t in upcoming if t["date"] == today.isoformat()],
        "todos_done_today": [t["title"] for t in google_calendar.list_todos(today, today) if t["done"]],
        "todos_next_days": [t for t in upcoming if t["date"] != today.isoformat()],
        "schedule_today": _safe("予定", google_calendar.list_schedule, today, today),
        "issues_due_soon": _safe("Issue", github_client.issues_due_within, today, ISSUE_DUE_DAYS),
        "routines_not_done_today": _safe("日課", _routines_not_done, today),
        "nudges_sent_today": _safe("声かけ履歴", store.nudges_since, today.isoformat()),
    }
    result = llm.generate_json("nudge", prompts.NUDGE_INSTRUCTIONS, data, NUDGE_SCHEMA)
    print(f"nudge send={result['send']} reason={result['reason']}")
    if not result["send"] or not result["message"].strip():
        return
    channel = slack_api.open_owner_dm()
    slack_api.post_message(channel, result["message"])
    store.save_nudge(now.isoformat(), result["message"])
    # 返信したときに Iza が何の話か分かるよう、DM の会話履歴にも残す
    store.append_message(channel, "assistant", result["message"])


def _routines_not_done(today: date) -> list[str]:
    return [r["name"] for r in routines.status(today, scheduled_only=True) if not r["done_on_day"]]


def weekly_cost() -> None:
    slack_api.post_message(slack_api.open_owner_dm(), usage.weekly_report())


def evening() -> None:
    today = config.now().date()
    channel = slack_api.post_channel()
    text = prompts.REFLECTION_PROMPT
    try:
        todays = routines.status(today, scheduled_only=True)
        if todays:
            text += f"\n今日の日課: {routines.streak_line(todays)}\n（やった日課も書いてくれたら記録しておきます）"
    except Exception as e:  # 日課の取得に失敗しても振り返りの投稿は止めない
        print(f"routines failed: {e!r}")
    ts = slack_api.post_message(channel, text)
    store.set_reflection_pending(today.isoformat(), channel, ts)


def build_daily_report(day: date) -> tuple[str, dict, list[dict]]:
    """その日の `## 日記` の断片と ToDo の状況から日報を作ってコミットし、未完了 ToDo を翌日に回す。

    （ファイルの URL, Claude の出力, その日の日課）を返す。`## 日記` セクションは原文のまま残す。
    """
    tomorrow = day + timedelta(days=1)
    fragments = diary.entries(diary.read_section(day))
    todos = google_calendar.list_todos(day, day)
    undone = [t for t in todos if not t["done"]]
    # 作り直すとき、前回の作成時に翌日へ移した ToDo はもうその日にないので、前回の記録から補う
    previous = store.get_report_state(day.isoformat()) or {}
    done_titles = [t["title"] for t in todos if t["done"]]
    moved_titles = list(dict.fromkeys(list(previous.get("moved", [])) + [t["title"] for t in undone]))
    moved_titles = [t for t in moved_titles if t not in done_titles]
    todays_routines = routines.status(day, scheduled_only=True)

    result = llm.generate_json(
        "report",
        prompts.REPORT_INSTRUCTIONS.format(manual=instructions.daily_report_manual() or prompts.FALLBACK_DAILY_MANUAL),
        {
            "date": day.isoformat(),
            "diary": fragments,
            "todos_done": done_titles,
            "todos_moving_to_tomorrow": moved_titles,
            "routines": [{"id": r["id"], "name": r["name"], "already_done": r["done_on_day"]} for r in todays_routines],
        },
        REPORT_SCHEMA,
    )
    # 整形中に日記が追記されても消えないよう、コミット直前のファイルの日記セクションと組み合わせる
    url = github_client.update_file(
        github_client.daily_report_path(day),
        lambda current: diary.with_report(current, result["report"]),
        f"日報 {day.isoformat()}",
    )
    store.save_report_state(day.isoformat(), len(fragments), moved_titles)
    for todo in undone:
        google_calendar.move_todo(todo["id"], tomorrow)
    known = {r["id"] for r in todays_routines}
    for routine_id in set(result["routines_done"]) & known:
        routines.check(routine_id, day)
    return url, result, todays_routines


def handle_reflection(pending: dict, reflection_text: str, ts: str) -> str:
    """振り返りの返信をその日の日記に追記してから日報を作る。返信文を返す。"""
    day = date.fromisoformat(pending["date"])
    diary.record(diary.clean_slack_text(reflection_text), ts, day)
    url, result, todays_routines = build_daily_report(day)
    store.clear_reflection_pending()

    reply = f"{result['reply']}\n\n日報: {url}"
    if todays_routines:
        reply += f"\n{routines.streak_line(routines.status(day, scheduled_only=True))}"
    return reply


def daily_report() -> None:
    """翌朝の定時実行。前日の日記から日報を作る（振り返りに返信しなかった日や、日報作成後に日記を書き足した日のため）。

    日記の断片がない日と、前回の日報作成から断片が増えていない日は Claude を呼ばない。
    """
    day = config.now().date() - timedelta(days=1)
    count = len(diary.entries(diary.read_section(day)))
    previous = store.get_report_state(day.isoformat())
    if count == 0 or (previous and int(previous["fragments"]) >= count):
        return
    url, _, _ = build_daily_report(day)
    print(f"daily report committed: {url}")
