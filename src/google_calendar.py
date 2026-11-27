"""Google Calendar 連携。サービスアカウントに共有されたカレンダーを REST API で操作する。

ToDo は「ToDo」カレンダー上の終日予定として表現し、完了したものは件名の先頭に ✅ を付ける。
予定は予定カレンダー（google_schedule_calendar_id）に読み書きする。
"""

import json
import re
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

import config

API = "https://www.googleapis.com/calendar/v3/calendars/{cal}/events"
SCOPES = ["https://www.googleapis.com/auth/calendar"]
DONE_MARK = "✅ "
# ToDo の労力は、説明欄の「労力: 大」のような行で表す（カレンダーアプリから手で書いてもよい）
EFFORTS = ("小", "中", "大")
EFFORT_PATTERN = re.compile(r"^労力[:：]\s*(小|中|大)\s*$\n?", re.MULTILINE)


@lru_cache(maxsize=1)
def _session() -> AuthorizedSession:
    info = json.loads(config.secret("google_service_account_json"))
    creds = service_account.Credentials.from_service_account_info(info, scopes=SCOPES)
    return AuthorizedSession(creds)


def _url(calendar_id: str, event_id: str = "") -> str:
    url = API.format(cal=quote(calendar_id, safe=""))
    return f"{url}/{quote(event_id, safe='')}" if event_id else url


def _request(method: str, url: str, **kwargs) -> dict:
    res = _session().request(method, url, timeout=15, **kwargs)
    res.raise_for_status()
    return res.json() if res.content else {}


def _list_events(calendar_id: str, start: date, end: date) -> list[dict]:
    """start〜end（両端含む）に重なる予定を開始時刻順に返す。"""
    params = {
        "timeMin": datetime.combine(start, time.min, config.TZ).isoformat(),
        "timeMax": datetime.combine(end + timedelta(days=1), time.min, config.TZ).isoformat(),
        "singleEvents": "true",
        "orderBy": "startTime",
        "timeZone": str(config.TZ),
        "maxResults": 250,
    }
    items: list[dict] = []
    while True:
        body = _request("GET", _url(calendar_id), params=params)
        items.extend(body.get("items", []))
        if not body.get("nextPageToken"):
            return items
        params["pageToken"] = body["nextPageToken"]


# ---------- ToDo ----------


def _todo_calendar() -> str:
    return config.secret("google_todo_calendar_id")


def _to_todo(event: dict) -> dict:
    summary = event.get("summary", "")
    done = summary.startswith(DONE_MARK)
    notes = event.get("description", "")
    match = EFFORT_PATTERN.search(notes)
    return {
        "id": event["id"],
        "title": summary[len(DONE_MARK) :] if done else summary,
        "date": event["start"].get("date") or event["start"]["dateTime"][:10],
        "done": done,
        "effort": match.group(1) if match else None,  # 小 / 中 / 大。未設定なら None
        "notes": EFFORT_PATTERN.sub("", notes).strip(),
    }


def _description(notes: str, effort: str | None) -> str:
    if effort is not None and effort not in EFFORTS:
        raise ValueError(f"effort は {' / '.join(EFFORTS)} のどれかにしてください")
    return f"労力: {effort}\n{notes}".strip() if effort else notes


def _all_day(d: date) -> dict:
    return {"start": {"date": d.isoformat()}, "end": {"date": (d + timedelta(days=1)).isoformat()}}


def list_todos(start: date, end: date, include_done: bool = True) -> list[dict]:
    todos = [_to_todo(e) for e in _list_events(_todo_calendar(), start, end)]
    # 期間の前日から続く終日予定などが混ざらないよう日付で絞り込む
    todos = [t for t in todos if start.isoformat() <= t["date"] <= end.isoformat()]
    return todos if include_done else [t for t in todos if not t["done"]]


def add_todo(title: str, due: date, notes: str = "", effort: str | None = None) -> dict:
    body = {"summary": title, "description": _description(notes, effort), **_all_day(due), "transparency": "transparent"}
    return _to_todo(_request("POST", _url(_todo_calendar()), json=body))


def set_todo_done(todo_id: str, done: bool = True) -> dict:
    event = _request("GET", _url(_todo_calendar(), todo_id))
    title = _to_todo(event)["title"]
    summary = DONE_MARK + title if done else title
    return _to_todo(_request("PATCH", _url(_todo_calendar(), todo_id), json={"summary": summary}))


def update_todo(
    todo_id: str, title: str | None = None, notes: str | None = None, effort: str | None = None
) -> dict:
    """ToDo のタイトル・メモ・労力を変更する。完了マーク（✅ ）と、指定しなかった項目はそのまま保つ。"""
    url = _url(_todo_calendar(), todo_id)
    body: dict = {}
    current = _to_todo(_request("GET", url)) if (notes is not None or effort is not None) else None
    if current is not None:
        body["description"] = _description(
            current["notes"] if notes is None else notes, current["effort"] if effort is None else effort
        )
    if title is not None:
        title = title.strip()
        while title.startswith(DONE_MARK.strip()):  # 新しいタイトルに完了マークが混ざっていても二重にしない
            title = title[len(DONE_MARK.strip()) :].lstrip()
        if not title:
            raise ValueError("title が空です")
        done = _to_todo(_request("GET", url))["done"]
        body["summary"] = (DONE_MARK if done else "") + title
    if not body:
        raise ValueError("title・notes・effort のどれかを指定してください")
    return _to_todo(_request("PATCH", url, json=body))


def move_todo(todo_id: str, new_date: date) -> dict:
    return _to_todo(_request("PATCH", _url(_todo_calendar(), todo_id), json=_all_day(new_date)))


def delete_todo(todo_id: str) -> None:
    _request("DELETE", _url(_todo_calendar(), todo_id))


def roll_over_undone(before: date, to: date, lookback_days: int = 14) -> list[dict]:
    """before より前の未完了 ToDo をすべて to の日付へ移動し、移動したものを返す。"""
    stale = list_todos(before - timedelta(days=lookback_days), before - timedelta(days=1), include_done=False)
    return [move_todo(t["id"], to) for t in stale]


# ---------- 予定 ----------

DEFAULT_EVENT_MINUTES = 60
MAX_REMINDERS = 5  # Google Calendar の上限
MAX_REMINDER_MINUTES = 40320  # 4 週間

# 通知の指定。int は開始の何分前か、datetime はその日時に通知
Reminder = int | datetime


def _schedule_calendar() -> str:
    calendar_id = config.optional("google_schedule_calendar_id")
    if not calendar_id:
        raise RuntimeError("予定カレンダーが設定されていません（SSM の google_schedule_calendar_id）")
    return calendar_id


def _to_event(e: dict) -> dict:
    """API の予定を扱いやすい形にする。終日予定の end は「その日を含む」最終日に直す。"""
    all_day = "date" in e["start"]
    if all_day:
        end = (date.fromisoformat(e["end"]["date"]) - timedelta(days=1)).isoformat()
    else:
        end = e["end"]["dateTime"]
    return {
        "id": e["id"],
        "title": e.get("summary", "(無題)"),
        "start": e["start"].get("date") or e["start"]["dateTime"],
        "end": end,
        "all_day": all_day,
        "location": e.get("location", ""),
        "description": e.get("description", ""),
        "reminders": _reminder_view(e.get("reminders")),
    }


def _reminder_view(reminders: dict | None) -> list[int] | str:
    """通知を「開始の何分前か」のリストで返す。カレンダーの既定のままなら "default"。"""
    if not reminders or reminders.get("useDefault", True):
        return "default"
    return sorted(o["minutes"] for o in reminders.get("overrides", []))


def _start_datetime(start: date | datetime) -> datetime:
    """通知の計算の基準。終日予定はその日の 0:00（日本時間）。"""
    return start if isinstance(start, datetime) else datetime.combine(start, time.min, config.TZ)


def _reminders_body(reminders: list[Reminder], start: date | datetime) -> dict:
    """API の reminders を作る。空リストなら通知なし。"""
    if len(reminders) > MAX_REMINDERS:
        raise ValueError(f"通知は {MAX_REMINDERS} 件までです")
    base = _start_datetime(start)
    overrides = []
    for r in reminders:
        minutes = r if isinstance(r, int) else int((base - r).total_seconds() // 60)
        if not 0 <= minutes <= MAX_REMINDER_MINUTES:
            raise ValueError(f"通知は予定の開始前 4 週間以内にしてください（{r} は範囲外）")
        overrides.append({"method": "popup", "minutes": minutes})
    return {"useDefault": False, "overrides": overrides}


def _parse_when(value: str) -> date | datetime:
    return date.fromisoformat(value) if len(value) == 10 else datetime.fromisoformat(value)


def _event_times(start: date | datetime, end: date | datetime | None) -> dict:
    """API の start・end を作る。date なら終日予定（end はその日を含む）、datetime なら時刻指定。"""
    if isinstance(start, datetime):
        if end is None:
            end = start + timedelta(minutes=DEFAULT_EVENT_MINUTES)
        if not isinstance(end, datetime):
            raise ValueError("時刻指定の予定は end も時刻付きで指定してください")
        if end <= start:
            raise ValueError("end は start より後にしてください")
        tz = str(config.TZ)
        return {
            "start": {"dateTime": start.isoformat(), "timeZone": tz},
            "end": {"dateTime": end.isoformat(), "timeZone": tz},
        }
    if isinstance(end, datetime):
        raise ValueError("終日予定は end も日付だけで指定してください")
    end = end or start
    if end < start:
        raise ValueError("end は start 以降の日付にしてください")
    # 終日予定の end は API 上は翌日（その日を含まない）
    return {"start": {"date": start.isoformat()}, "end": {"date": (end + timedelta(days=1)).isoformat()}}


def list_schedule(start: date, end: date) -> list[dict]:
    calendar_id = config.optional("google_schedule_calendar_id")
    if not calendar_id:
        return []
    return [_to_event(e) for e in _list_events(calendar_id, start, end)]


def add_event(
    title: str,
    start: date | datetime,
    end: date | datetime | None = None,
    location: str = "",
    description: str = "",
    reminders: list[Reminder] | None = None,
) -> dict:
    """reminders が None ならカレンダーの既定の通知、空リストなら通知なし。"""
    body = {"summary": title, "location": location, "description": description, **_event_times(start, end)}
    if reminders is not None:
        body["reminders"] = _reminders_body(reminders, start)
    return _to_event(_request("POST", _url(_schedule_calendar()), json=body))


def update_event(
    event_id: str,
    title: str | None = None,
    start: date | datetime | None = None,
    end: date | datetime | None = None,
    location: str | None = None,
    description: str | None = None,
    reminders: list[Reminder] | None = None,
) -> dict:
    """指定した項目だけ変更する。start だけ変えたときは元の長さのまま移動する。

    reminders が None なら通知は変えない（分数で保存されるので、予定を動かすと通知も一緒にずれる）。
    """
    url = _url(_schedule_calendar(), event_id)
    body: dict = {}
    if title is not None:
        body["summary"] = title
    if location is not None:
        body["location"] = location
    if description is not None:
        body["description"] = description
    if start is not None or end is not None or reminders is not None:
        current = _to_event(_request("GET", url))
        cur_start, cur_end = _parse_when(current["start"]), _parse_when(current["end"])
        if start is None and end is None:
            new_start = cur_start
        else:
            if start is None:
                start = cur_start
            elif end is None and isinstance(start, datetime) == isinstance(cur_start, datetime):
                end = start + (cur_end - cur_start)
            body.update(_event_times(start, end))
            new_start = start
        if reminders is not None:
            body["reminders"] = _reminders_body(reminders, new_start)
    return _to_event(_request("PATCH", url, json=body))


def delete_event(event_id: str) -> None:
    _request("DELETE", _url(_schedule_calendar(), event_id))
