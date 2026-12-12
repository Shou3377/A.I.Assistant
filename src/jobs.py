"""定時ジョブ（朝のブリーフィング・夜の振り返り・翌朝の日報作成など）と、振り返りへの返信の処理。"""

import re
import traceback
from datetime import date, timedelta

import config
import diary
import errors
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
    if isinstance(carried, list):
        _safe("持ち越しの記録", store.add_carried_todos, today.isoformat(), [t["id"] for t in carried])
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


# 今日の ToDo 一覧（todo_list）。LLM は使わずにコードで組み立てる

STALE_LOOKBACK_DAYS = 14
# ToDo のメモに「締切: 12/3 17:00」のような行があれば一覧に併記する
DEADLINE_PATTERN = re.compile(r"^\s*(?:締切|締め切り|期限)\s*[:：]\s*(.+?)\s*$", re.MULTILINE)
ALL_DONE_MESSAGE = "今日のToDoは全部終わったよ"


def _md(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.month}/{d.day}"


def _todo_line(todo: dict, today: date) -> str:
    line = f"- {todo['title']}"
    if todo["effort"]:
        line += f"（労力：{todo['effort']}）"
    extras = []
    match = DEADLINE_PATTERN.search(todo["notes"])
    if match:
        extras.append(f"締切：{match.group(1)}")
    if todo["date"] < today.isoformat():
        extras.append(f"{_md(todo['date'])}から")
    if extras:
        line += " " + "、".join(extras)
    return line


def build_todo_list(today: date) -> str | None:
    """今日の未完了 ToDo の一覧。未完了がなければ、今日1件でも完了していれば ALL_DONE_MESSAGE、なければ None。"""
    todos_today = google_calendar.list_todos(today, today)
    # 朝の持ち越しが失敗した日などに、前日以前のまま残っている未完了 ToDo
    stale = google_calendar.list_todos(
        today - timedelta(days=STALE_LOOKBACK_DAYS), today - timedelta(days=1), include_done=False
    )
    carried_ids = _safe("持ち越しの記録", store.carried_todo_ids, today.isoformat())
    if not isinstance(carried_ids, set):
        carried_ids = set()

    undone = [t for t in todos_today if not t["done"]]
    fresh = [t for t in undone if t["id"] not in carried_ids]
    carried = sorted(stale, key=lambda t: t["date"]) + [t for t in undone if t["id"] in carried_ids]
    if not fresh and not carried:
        return ALL_DONE_MESSAGE if any(t["done"] for t in todos_today) else None

    lines = [f"**今日のToDo（残り{len(fresh) + len(carried)}件）**"]
    lines += [_todo_line(t, today) for t in fresh] or ["- なし"]
    if carried:
        lines += ["", "**持ち越し**"] + [_todo_line(t, today) for t in carried]
    return "\n".join(lines)


def todo_list() -> None:
    """毎時起動し、secretary.md の todo_list_hours に入っている時だけ今日の未完了 ToDo の一覧を DM に送る。"""
    now = config.now()
    if now.hour not in instructions.todo_list_hours():
        return
    today = now.date()
    text = build_todo_list(today)
    if text is None:
        return
    # 「全部終わったよ」は 1 日 1 回だけ（その後の時刻に何度も送らない）
    if text == ALL_DONE_MESSAGE and not store.mark_all_done_notified(today.isoformat()):
        return
    channel = slack_api.open_owner_dm()
    slack_api.post_message(channel, text)
    # 返信したときに Iza が何の話か分かるよう、DM の会話履歴にも残す
    store.append_message(channel, "assistant", text)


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
    store.add_carried_todos(tomorrow.isoformat(), [t["id"] for t in undone])
    known = {r["id"] for r in todays_routines}
    for routine_id in set(result["routines_done"]) & known:
        routines.check(routine_id, day)
    return url, result, todays_routines


def handle_reflection(pending: dict, reflection_text: str, ts: str) -> str:
    """振り返りの返信をその日の日記に追記してから日報を作る。返信文を返す。"""
    day = date.fromisoformat(pending["date"])
    diary.record(diary.clean_slack_text(reflection_text), ts, day)
    try:
        url, result, todays_routines = build_daily_report(day)
    except Exception as e:
        traceback.print_exc()
        # 日記はもう保存できているので、失敗したのは日報づくりだけだと分かるように返す。
        # 振り返り待ちの状態は残すので、このスレッドにもう一度返信すれば作り直す
        return (
            "日記には記録しました。ただ、日報を作る途中でエラーになりました。\n"
            f"エラー: {errors.describe(e)}\n"
            "翌朝5:00の定時処理でもう一度作ります（このスレッドにもう一度返信しても作り直します）。"
        )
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
