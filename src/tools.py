"""Claude に公開するツールの定義と実行。"""

import json
from datetime import date, datetime

import config
import github_client
import google_calendar
import instructions
import routines

_DATE = {"type": "string", "description": "YYYY-MM-DD 形式の日付"}
_WHEN = {"type": "string", "description": "時刻指定は YYYY-MM-DDTHH:MM（日本時間）、終日予定は YYYY-MM-DD"}
_REMINDERS = {
    "type": "array",
    "maxItems": 5,
    "items": {
        "type": "object",
        "properties": {
            "at": {"type": "string", "description": "通知する日時 YYYY-MM-DDTHH:MM（日本時間）"},
            "minutes_before": {"type": "integer", "description": "予定の開始の何分前に通知するか（終日予定はその日の0:00が基準）"},
        },
    },
    "description": "通知（ポップアップ）。at か minutes_before のどちらかで指定する。"
    "manage_event.md の「前日21:00に通知」は at に前日の 21:00 を入れる。"
    "省略するとカレンダーの既定の通知（update_event では変更なし）、空配列なら通知なし。",
}
_WEEKDAYS = {
    "type": "array",
    "items": {"type": "string", "enum": routines.WEEKDAY_KEYS},
    "description": "やる曜日。毎日なら7つすべて、平日なら mon〜fri",
}

TOOLS = [
    {
        "name": "list_todos",
        "description": "Googleカレンダーの「ToDo」カレンダーから、期間内のToDoを取得する。done=true は完了済み。",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": _DATE,
                "end_date": {**_DATE, "description": "YYYY-MM-DD 形式（この日を含む）"},
                "include_done": {"type": "boolean", "description": "完了済みも含めるか。省略時 true"},
            },
            "required": ["start_date", "end_date"],
        },
    },
    {
        "name": "add_todo",
        "description": "ToDoを指定日に追加する。日付の指定がなければ今日にする。",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "date": _DATE,
                "notes": {"type": "string", "description": "補足メモ（任意）"},
                "effort": {
                    "type": "string",
                    "enum": ["小", "中", "大"],
                    "description": "労力の目安。小=30分以内、中=1〜2時間、大=半日以上や何日かかかるもの",
                },
            },
            "required": ["title", "date"],
        },
    },
    {
        "name": "complete_todo",
        "description": "ToDoを完了にする（done=false で未完了に戻す）。todo_id は list_todos で得たもの。",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": "string"}, "done": {"type": "boolean"}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "update_todo",
        "description": "ToDoのタイトルやメモを変更する（指定した項目だけ変わる）。完了済みなら完了のまま。"
        "日付の変更は move_todo を使う。削除して作り直さないこと。todo_id は list_todos で得たもの。",
        "input_schema": {
            "type": "object",
            "properties": {
                "todo_id": {"type": "string"},
                "title": {"type": "string", "description": "新しいタイトル（完了マークは付けない）"},
                "notes": {"type": "string", "description": "新しいメモ。空文字で消す"},
                "effort": {
                    "type": "string",
                    "enum": ["小", "中", "大"],
                    "description": "労力の目安。小=30分以内、中=1〜2時間、大=半日以上や何日かかかるもの",
                },
            },
            "required": ["todo_id"],
        },
    },
    {
        "name": "move_todo",
        "description": "ToDoの日付を変更する。",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": "string"}, "new_date": _DATE},
            "required": ["todo_id", "new_date"],
        },
    },
    {
        "name": "delete_todo",
        "description": "ToDoを削除する。取り消せないので、ユーザーが削除を明示したときだけ使う。",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": "string"}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "list_schedule",
        "description": "ユーザーの予定カレンダーから期間内の予定（授業・バイトなど）を取得する。"
        "終日予定の end はその日を含む最終日。id は update_event / delete_event に使う。",
        "input_schema": {
            "type": "object",
            "properties": {"start_date": _DATE, "end_date": _DATE},
            "required": ["start_date", "end_date"],
        },
    },
    {
        "name": "add_event",
        "description": "予定カレンダーに予定（授業・バイト・約束など）を追加する。"
        "end を省略すると、時刻指定なら1時間、終日ならその日だけの予定になる。"
        "締切のある作業は予定ではなく add_todo を使う。",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": _WHEN,
                "end": {**_WHEN, "description": _WHEN["description"] + "。終日予定ではこの日を含む"},
                "location": {"type": "string"},
                "description": {"type": "string", "description": "補足メモ（任意）"},
                "reminders": _REMINDERS,
            },
            "required": ["title", "start"],
        },
    },
    {
        "name": "update_event",
        "description": "予定カレンダーの予定を変更する。指定した項目だけ変わり、start だけ指定すると元の長さのまま移動する。"
        "通知は開始の何分前かで保存されるので、日時を変えるときは reminders も指定し直す。"
        "event_id は list_schedule で得たもの。",
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "title": {"type": "string"},
                "start": _WHEN,
                "end": _WHEN,
                "location": {"type": "string"},
                "description": {"type": "string"},
                "reminders": _REMINDERS,
            },
            "required": ["event_id"],
        },
    },
    {
        "name": "delete_event",
        "description": "予定カレンダーの予定を削除する。取り消せないので、ユーザーが削除を明示したときだけ使う。",
        "input_schema": {
            "type": "object",
            "properties": {"event_id": {"type": "string"}},
            "required": ["event_id"],
        },
    },
    {
        "name": "list_routines",
        "description": "日課の一覧と、指定日（省略時は今日）の達成状況・連続達成日数（streak）を取得する。"
        "scheduled_on_day はその日にやる日課か、done_on_day はその日に達成済みか。",
        "input_schema": {"type": "object", "properties": {"date": _DATE}, "required": []},
    },
    {
        "name": "add_routine",
        "description": "日課（毎日・特定の曜日に繰り返すこと）を登録する。days を省略すると毎日。",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "短い名前（例: AtCoder1問）"}, "days": _WEEKDAYS},
            "required": ["name"],
        },
    },
    {
        "name": "update_routine",
        "description": "日課の名前や曜日を変更する。連続日数の記録は引き継がれる。",
        "input_schema": {
            "type": "object",
            "properties": {"routine_id": {"type": "string"}, "name": {"type": "string"}, "days": _WEEKDAYS},
            "required": ["routine_id"],
        },
    },
    {
        "name": "delete_routine",
        "description": "日課と、その達成記録を削除する。取り消せないので、ユーザーが削除を明示したときだけ使う。",
        "input_schema": {
            "type": "object",
            "properties": {"routine_id": {"type": "string"}},
            "required": ["routine_id"],
        },
    },
    {
        "name": "check_routine",
        "description": "日課を達成済みにする（done=false で取り消し）。date を省略すると今日。結果に連続日数が入る。",
        "input_schema": {
            "type": "object",
            "properties": {"routine_id": {"type": "string"}, "date": _DATE, "done": {"type": "boolean"}},
            "required": ["routine_id"],
        },
    },
    {
        "name": "list_issues",
        "description": "秘書用GitHubリポジトリのIssue一覧を取得する。due は本文の `due: YYYY-MM-DD` 行から読んだ期限。",
        "input_schema": {
            "type": "object",
            "properties": {
                "state": {"type": "string", "enum": ["open", "closed", "all"]},
                "labels": {"type": "array", "items": {"type": "string"}},
            },
            "required": [],
        },
    },
    {
        "name": "create_issue",
        "description": "秘書用GitHubリポジトリにIssueを作成する。期限があれば due_date に入れる。",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "body": {"type": "string", "description": "Markdown の本文"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "due_date": _DATE,
            },
            "required": ["title"],
        },
    },
    {
        "name": "close_issue",
        "description": "Issueをクローズする。任意でコメントを残す。ユーザーが完了・クローズを明示したときだけ使う。",
        "input_schema": {
            "type": "object",
            "properties": {"number": {"type": "integer"}, "comment": {"type": "string"}},
            "required": ["number"],
        },
    },
    {
        "name": "list_repo_files",
        "description": "秘書用リポジトリのフォルダの中身（ファイルとフォルダ）を一覧する。"
        "日報は daily/YYYY/MM/YYYY-MM-DD.md にある。path を省略するとリポジトリのルート。",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "フォルダのパス（例: daily/2026/11）"}},
            "required": [],
        },
    },
    {
        "name": "read_repo_file",
        "description": "秘書用リポジトリのファイルの中身を読む。過去の日報やメモの確認に使う。",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "ファイルのパス（例: daily/2026/11/2026-11-10.md）"}},
            "required": ["path"],
        },
    },
    {
        "name": "read_manual",
        "description": "秘書用リポジトリの manuals/ にある作業マニュアルを読む。"
        "ToDo・イベント・日報・本の作業の前に、secretary.md の表にある該当マニュアルを読むこと。",
        "input_schema": {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "manuals/ 直下のファイル名（例: manage_todo.md）"}},
            "required": ["name"],
        },
    },
    {
        "name": "commit_daily_report",
        "description": "日報Markdownを秘書用リポジトリの daily/YYYY/MM/YYYY-MM-DD.md にコミットする（既存なら上書き）。",
        "input_schema": {
            "type": "object",
            "properties": {"date": _DATE, "markdown": {"type": "string"}},
            "required": ["date", "markdown"],
        },
    },
]


class ToolInputError(ValueError):
    pass


def _require(args: dict, key: str, typ: type):
    value = args.get(key)
    if not isinstance(value, typ) or (typ is str and not value):
        raise ToolInputError(f"'{key}' is required and must be {typ.__name__}")
    return value


def _date(args: dict, key: str) -> date:
    try:
        return date.fromisoformat(_require(args, key, str))
    except ValueError as e:
        raise ToolInputError(f"'{key}' must be YYYY-MM-DD: {e}") from e


def _when(args: dict, key: str) -> date | datetime | None:
    """YYYY-MM-DD なら date、時刻付きなら日本時間の datetime。キーがなければ None。"""
    value = args.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ToolInputError(f"'{key}' must be a string")
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        dt = datetime.fromisoformat(value)
    except ValueError as e:
        raise ToolInputError(f"'{key}' must be YYYY-MM-DD or YYYY-MM-DDTHH:MM: {e}") from e
    return dt.replace(tzinfo=config.TZ) if dt.tzinfo is None else dt.astimezone(config.TZ)


def _reminders(args: dict) -> list[int | datetime] | None:
    value = args.get("reminders")
    if value is None:
        return None
    if not isinstance(value, list):
        raise ToolInputError("'reminders' must be a list")
    result: list[int | datetime] = []
    for item in value:
        if not isinstance(item, dict) or ("at" in item) == ("minutes_before" in item):
            raise ToolInputError("each reminder needs exactly one of 'at' or 'minutes_before'")
        if "at" in item:
            at = _when(item, "at")
            if not isinstance(at, datetime):
                raise ToolInputError("'at' must be YYYY-MM-DDTHH:MM")
            result.append(at)
        else:
            minutes = item["minutes_before"]
            if not isinstance(minutes, int) or isinstance(minutes, bool):
                raise ToolInputError("'minutes_before' must be an integer")
            result.append(minutes)
    return result


def _weekdays(args: dict) -> list[int] | None:
    value = args.get("days")
    if value is None:
        return None
    if not isinstance(value, list) or any(d not in routines.WEEKDAY_KEYS for d in value):
        raise ToolInputError(f"'days' must be a list of {routines.WEEKDAY_KEYS}")
    return [routines.WEEKDAY_KEYS.index(d) for d in value]


def _run(name: str, args: dict):
    match name:
        case "list_todos":
            return google_calendar.list_todos(
                _date(args, "start_date"), _date(args, "end_date"), args.get("include_done", True)
            )
        case "add_todo":
            return google_calendar.add_todo(
                _require(args, "title", str), _date(args, "date"), args.get("notes", ""), args.get("effort")
            )
        case "complete_todo":
            return google_calendar.set_todo_done(_require(args, "todo_id", str), args.get("done", True))
        case "update_todo":
            return google_calendar.update_todo(
                _require(args, "todo_id", str), args.get("title"), args.get("notes"), args.get("effort")
            )
        case "move_todo":
            return google_calendar.move_todo(_require(args, "todo_id", str), _date(args, "new_date"))
        case "delete_todo":
            google_calendar.delete_todo(_require(args, "todo_id", str))
            return {"deleted": True}
        case "list_schedule":
            return google_calendar.list_schedule(_date(args, "start_date"), _date(args, "end_date"))
        case "add_event":
            start = _when(args, "start")
            if start is None:
                raise ToolInputError("'start' is required")
            return google_calendar.add_event(
                _require(args, "title", str),
                start,
                _when(args, "end"),
                args.get("location", ""),
                args.get("description", ""),
                _reminders(args),
            )
        case "update_event":
            return google_calendar.update_event(
                _require(args, "event_id", str),
                args.get("title"),
                _when(args, "start"),
                _when(args, "end"),
                args.get("location"),
                args.get("description"),
                _reminders(args),
            )
        case "delete_event":
            google_calendar.delete_event(_require(args, "event_id", str))
            return {"deleted": True}
        case "list_routines":
            return routines.status(_date(args, "date") if args.get("date") else None)
        case "add_routine":
            return routines.add(_require(args, "name", str), _weekdays(args))
        case "update_routine":
            return routines.update(_require(args, "routine_id", str), args.get("name"), _weekdays(args))
        case "delete_routine":
            routines.delete(_require(args, "routine_id", str))
            return {"deleted": True}
        case "check_routine":
            day = _date(args, "date") if args.get("date") else None
            return routines.check(_require(args, "routine_id", str), day, args.get("done", True))
        case "list_issues":
            return github_client.list_issues(args.get("state", "open"), args.get("labels"))
        case "create_issue":
            due = _date(args, "due_date") if args.get("due_date") else None
            return github_client.create_issue(
                _require(args, "title", str), args.get("body", ""), args.get("labels"), due
            )
        case "close_issue":
            return github_client.close_issue(_require(args, "number", int), args.get("comment", ""))
        case "list_repo_files":
            return github_client.list_files(args.get("path", ""))
        case "read_repo_file":
            path = _require(args, "path", str)
            return {"path": path, "content": github_client.read_file(path)}
        case "read_manual":
            name = _require(args, "name", str)
            return {"name": name, "content": instructions.read_manual(name)}
        case "commit_daily_report":
            day = _date(args, "date")
            url = github_client.commit_file(
                github_client.daily_report_path(day), _require(args, "markdown", str), f"日報 {day.isoformat()}"
            )
            return {"url": url}
        case _:
            raise ToolInputError(f"unknown tool: {name}")


def execute(name: str, args: dict) -> tuple[str, bool]:
    """ツールを実行し、(結果の JSON 文字列, エラーかどうか) を返す。"""
    try:
        if not isinstance(args, dict):
            raise ToolInputError("tool input must be an object")
        return json.dumps(_run(name, args), ensure_ascii=False), False
    except Exception as e:  # エラー内容を Claude に返して、言い直しやユーザーへの説明を任せる
        print(f"tool {name} failed: {e!r}")
        return f"Error: {e}", True
