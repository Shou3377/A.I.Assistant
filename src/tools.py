"""Claude に公開するツールの定義と実行。"""

import json
from datetime import date

import github_client
import google_calendar

_DATE = {"type": "string", "description": "YYYY-MM-DD 形式の日付"}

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
        "description": "ユーザーの予定カレンダーから期間内の予定（授業・バイトなど）を取得する。読み取り専用。",
        "input_schema": {
            "type": "object",
            "properties": {"start_date": _DATE, "end_date": _DATE},
            "required": ["start_date", "end_date"],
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


def _run(name: str, args: dict):
    match name:
        case "list_todos":
            return google_calendar.list_todos(
                _date(args, "start_date"), _date(args, "end_date"), args.get("include_done", True)
            )
        case "add_todo":
            return google_calendar.add_todo(_require(args, "title", str), _date(args, "date"), args.get("notes", ""))
        case "complete_todo":
            return google_calendar.set_todo_done(_require(args, "todo_id", str), args.get("done", True))
        case "move_todo":
            return google_calendar.move_todo(_require(args, "todo_id", str), _date(args, "new_date"))
        case "delete_todo":
            google_calendar.delete_todo(_require(args, "todo_id", str))
            return {"deleted": True}
        case "list_schedule":
            return google_calendar.list_schedule(_date(args, "start_date"), _date(args, "end_date"))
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
