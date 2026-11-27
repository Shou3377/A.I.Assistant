"""日課（毎日・曜日指定で繰り返すこと）の管理と、連続達成日数（ストリーク）の計算。

連続日数は「その日課をやる曜日」だけを数える。やらない曜日は連続を切らさない。
今日の分は、まだ達成していなくても連続は途切れない（達成した時点で +1）。
"""

import uuid
from datetime import date, timedelta

import config
import store

WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAY_JP = "月火水木金土日"
EVERY_DAY = list(range(7))
STREAK_LOOKBACK_DAYS = 400


def days_label(days: list[int]) -> str:
    days = sorted(days)
    if days == EVERY_DAY:
        return "毎日"
    if days == [0, 1, 2, 3, 4]:
        return "平日"
    if days == [5, 6]:
        return "土日"
    return "・".join(WEEKDAY_JP[d] for d in days)


def _normalize_days(days: list[int] | None) -> list[int]:
    days = sorted(set(days if days is not None else EVERY_DAY))
    if not days or any(d not in EVERY_DAY for d in days):
        raise ValueError("曜日を1つ以上指定してください")
    return days


def _get(routine_id: str) -> dict:
    routine = store.get_routine(routine_id)
    if routine is None:
        raise ValueError(f"日課が見つかりません: {routine_id}（list_routines で id を確認してください）")
    return routine


def streak(routine: dict, today: date, done_dates: set[str] | None = None) -> int:
    """today 時点の連続達成日数。"""
    if done_dates is None:
        since = (today - timedelta(days=STREAK_LOOKBACK_DAYS)).isoformat()
        done_dates = store.routine_done_dates(routine["id"], since)
    days = set(routine["days"])
    d = today
    if d.isoformat() not in done_dates:
        d -= timedelta(days=1)  # 今日まだやっていないだけなら連続は切れない
    count = 0
    for _ in range(STREAK_LOOKBACK_DAYS):
        if d.weekday() not in days:
            d -= timedelta(days=1)
            continue
        if d.isoformat() not in done_dates:
            break
        count += 1
        d -= timedelta(days=1)
    return count


def _view(routine: dict, day: date) -> dict:
    since = (day - timedelta(days=STREAK_LOOKBACK_DAYS)).isoformat()
    done_dates = store.routine_done_dates(routine["id"], since)
    return {
        "id": routine["id"],
        "name": routine["name"],
        "days": days_label(routine["days"]),
        "scheduled_on_day": day.weekday() in routine["days"],
        "done_on_day": day.isoformat() in done_dates,
        "streak": streak(routine, day, done_dates),
    }


def status(day: date | None = None, scheduled_only: bool = False) -> list[dict]:
    """全日課（scheduled_only なら day にやる日課だけ）の、その日の達成状況と連続日数。"""
    day = day or config.now().date()
    views = [_view(r, day) for r in store.list_routines()]
    return [v for v in views if v["scheduled_on_day"]] if scheduled_only else views


def add(name: str, days: list[int] | None = None) -> dict:
    routine_id = uuid.uuid4().hex[:8]
    store.put_routine(routine_id, name, _normalize_days(days), config.now().date().isoformat())
    return _view(_get(routine_id), config.now().date())


def update(routine_id: str, name: str | None = None, days: list[int] | None = None) -> dict:
    routine = _get(routine_id)
    store.put_routine(
        routine_id,
        name or routine["name"],
        _normalize_days(days) if days is not None else routine["days"],
        routine["created"],
    )
    return _view(_get(routine_id), config.now().date())


def delete(routine_id: str) -> None:
    _get(routine_id)
    store.delete_routine(routine_id)


def check(routine_id: str, day: date | None = None, done: bool = True) -> dict:
    day = day or config.now().date()
    store.set_routine_done(_get(routine_id)["id"], day.isoformat(), done)
    return _view(_get(routine_id), day)


def streak_line(views: list[dict]) -> str:
    """Slack に添える一行。例: AtCoder 12日連続（達成） / 筋トレ（未達成）"""
    parts = []
    for v in views:
        if v["done_on_day"]:
            parts.append(f"{v['name']} {v['streak']}日連続（達成）")
        else:
            parts.append(f"{v['name']}（未達成" + (f"、{v['streak']}日連続中）" if v["streak"] else "）"))
    return " / ".join(parts)
