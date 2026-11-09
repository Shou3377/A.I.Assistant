"""Google Calendar 連携。サービスアカウントに共有されたカレンダーを REST API で操作する。

ToDo は「ToDo」カレンダー上の終日予定として表現し、完了したものは件名の先頭に ✅ を付ける。
"""

import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from urllib.parse import quote

from google.auth.transport.requests import AuthorizedSession
from google.oauth2 import service_account

import config

API = "https://www.googleapis.com/calendar/v3/calendars/{cal}/events"
SCOPES = ["https://www.googleapis.com/auth/calendar"]
DONE_MARK = "✅ "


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
    return {
        "id": event["id"],
        "title": summary[len(DONE_MARK) :] if done else summary,
        "date": event["start"].get("date") or event["start"]["dateTime"][:10],
        "done": done,
        "notes": event.get("description", ""),
    }


def _all_day(d: date) -> dict:
    return {"start": {"date": d.isoformat()}, "end": {"date": (d + timedelta(days=1)).isoformat()}}


def list_todos(start: date, end: date, include_done: bool = True) -> list[dict]:
    todos = [_to_todo(e) for e in _list_events(_todo_calendar(), start, end)]
    # 期間の前日から続く終日予定などが混ざらないよう日付で絞り込む
    todos = [t for t in todos if start.isoformat() <= t["date"] <= end.isoformat()]
    return todos if include_done else [t for t in todos if not t["done"]]


def add_todo(title: str, due: date, notes: str = "") -> dict:
    body = {"summary": title, "description": notes, **_all_day(due), "transparency": "transparent"}
    return _to_todo(_request("POST", _url(_todo_calendar()), json=body))


def set_todo_done(todo_id: str, done: bool = True) -> dict:
    event = _request("GET", _url(_todo_calendar(), todo_id))
    title = _to_todo(event)["title"]
    summary = DONE_MARK + title if done else title
    return _to_todo(_request("PATCH", _url(_todo_calendar(), todo_id), json={"summary": summary}))


def move_todo(todo_id: str, new_date: date) -> dict:
    return _to_todo(_request("PATCH", _url(_todo_calendar(), todo_id), json=_all_day(new_date)))


def delete_todo(todo_id: str) -> None:
    _request("DELETE", _url(_todo_calendar(), todo_id))


def roll_over_undone(before: date, to: date, lookback_days: int = 14) -> list[dict]:
    """before より前の未完了 ToDo をすべて to の日付へ移動し、移動したものを返す。"""
    stale = list_todos(before - timedelta(days=lookback_days), before - timedelta(days=1), include_done=False)
    return [move_todo(t["id"], to) for t in stale]


# ---------- 予定（読み取りのみ） ----------


def list_schedule(start: date, end: date) -> list[dict]:
    calendar_id = config.optional("google_schedule_calendar_id")
    if not calendar_id:
        return []
    events = []
    for e in _list_events(calendar_id, start, end):
        all_day = "date" in e["start"]
        events.append(
            {
                "title": e.get("summary", "(無題)"),
                "start": e["start"].get("date") or e["start"]["dateTime"],
                "end": e["end"].get("date") or e["end"]["dateTime"],
                "all_day": all_day,
                "location": e.get("location", ""),
            }
        )
    return events
