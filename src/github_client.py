"""GitHub REST API 連携（fine-grained PAT 使用）。

Issue には期限フィールドがないため、本文に `due: YYYY-MM-DD` の行を書く規約にしている。
"""

import base64
import re
import time
from datetime import date
from urllib.parse import quote

import requests

import config

API = "https://api.github.com"
DUE_PATTERN = re.compile(r"^due:\s*(\d{4}-\d{2}-\d{2})\s*$", re.MULTILINE | re.IGNORECASE)


def _request(method: str, path: str, **kwargs) -> requests.Response:
    res = requests.request(
        method,
        f"{API}/repos/{config.secret('github_repo')}{path}",
        headers={
            "Authorization": f"Bearer {config.secret('github_token')}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=15,
        **kwargs,
    )
    return res


def _to_issue(raw: dict) -> dict:
    body = raw.get("body") or ""
    match = DUE_PATTERN.search(body)
    return {
        "number": raw["number"],
        "title": raw["title"],
        "state": raw["state"],
        "labels": [label["name"] for label in raw.get("labels", [])],
        "due": match.group(1) if match else None,
        "url": raw["html_url"],
        "body": body[:1000],
    }


def list_issues(state: str = "open", labels: list[str] | None = None, limit: int = 30) -> list[dict]:
    params = {"state": state, "per_page": min(limit, 100)}
    if labels:
        params["labels"] = ",".join(labels)
    res = _request("GET", "/issues", params=params)
    res.raise_for_status()
    # /issues は Pull Request も返すので除外する
    return [_to_issue(i) for i in res.json() if "pull_request" not in i]


def issues_due_within(today: date, days: int) -> list[dict]:
    """期限が days 日以内（期限切れを含む）のオープンな Issue を期限順に返す。"""
    issues = [i for i in list_issues(limit=100) if i["due"]]
    soon = [i for i in issues if (date.fromisoformat(i["due"]) - today).days <= days]
    return sorted(soon, key=lambda i: i["due"])


def create_issue(title: str, body: str = "", labels: list[str] | None = None, due: date | None = None) -> dict:
    if due:
        body = f"{body}\n\ndue: {due.isoformat()}".strip()
    res = _request("POST", "/issues", json={"title": title, "body": body, "labels": labels or []})
    res.raise_for_status()
    return _to_issue(res.json())


def close_issue(number: int, comment: str = "") -> dict:
    if comment:
        _request("POST", f"/issues/{number}/comments", json={"body": comment}).raise_for_status()
    res = _request("PATCH", f"/issues/{number}", json={"state": "closed"})
    res.raise_for_status()
    return _to_issue(res.json())


def _contents(path: str) -> str:
    return "/contents/" + quote(path.strip("/"))


def _get_contents(path: str):
    res = _request("GET", _contents(path))
    if res.status_code == 404:
        raise FileNotFoundError(f"not found in repository: {path or '/'}")
    res.raise_for_status()
    return res.json()


def list_files(path: str = "") -> list[dict]:
    """ディレクトリ直下のファイルとフォルダを返す（path が空ならリポジトリのルート）。"""
    data = _get_contents(path)
    entries = data if isinstance(data, list) else [data]
    return [{"name": e["name"], "path": e["path"], "type": e["type"]} for e in entries]


def read_file(path: str, max_chars: int = 20000) -> str:
    data = _get_contents(path)
    if isinstance(data, list) or data.get("type") != "file":
        raise IsADirectoryError(f"not a file: {path}")
    # 1MB を超えるファイルは contents API が中身を返さない
    if data.get("encoding") != "base64" or not data.get("content"):
        raise ValueError(f"file is too large to read: {path}")
    text = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
    if len(text) > max_chars:
        return text[:max_chars] + f"\n\n…（長いため先頭 {max_chars} 文字のみ）"
    return text


def _committed_url(path: str, content: str) -> str | None:
    """PUT が 5xx でも実際にはコミットできていることがあるので、読み直して中身が一致すればその URL を返す。"""
    time.sleep(1)
    try:
        res = _request("GET", _contents(path))
        if res.status_code != 200:
            return None
        data = res.json()
        if base64.b64decode(data["content"]).decode("utf-8", errors="replace") == content:
            return data["html_url"]
    except Exception as e:
        print(f"re-read after {path} PUT failed: {e!r}")
    return None


def commit_file(path: str, content: str, message: str) -> str:
    """ファイルを作成または上書きしてコミットし、ファイルの URL を返す。"""
    existing = _request("GET", _contents(path))
    payload = {"message": message, "content": base64.b64encode(content.encode()).decode()}
    if existing.status_code == 200:
        payload["sha"] = existing.json()["sha"]
    elif existing.status_code != 404:
        existing.raise_for_status()
    res = _request("PUT", _contents(path), json=payload)
    if res.status_code >= 500 and (url := _committed_url(path, content)):
        return url
    res.raise_for_status()
    return res.json()["content"]["html_url"]


def update_file(path: str, transform, message: str, attempts: int = 3) -> str:
    """今の中身（ファイルがなければ None）を transform に渡し、その戻り値でコミットする。ファイルの URL を返す。

    日記を続けて投稿したときなど、同時に同じファイルを書き換えて競合したら読み直してやり直す。
    """
    for attempt in range(attempts):
        existing = _request("GET", _contents(path))
        payload = {"message": message}
        current = None
        if existing.status_code == 200:
            data = existing.json()
            payload["sha"] = data["sha"]
            current = base64.b64decode(data["content"]).decode("utf-8", errors="replace")
        elif existing.status_code != 404:
            existing.raise_for_status()
        content = transform(current)
        payload["content"] = base64.b64encode(content.encode()).decode()
        res = _request("PUT", _contents(path), json=payload)
        # 409: sha が古い（他の処理が先に更新した） / 422: 新規作成のつもりが先に作られていた
        if res.status_code in (409, 422) and attempt < attempts - 1:
            continue
        if res.status_code >= 500 and (url := _committed_url(path, content)):
            return url
        res.raise_for_status()
        return res.json()["content"]["html_url"]
    raise RuntimeError("unreachable")


def daily_report_path(day: date) -> str:
    return f"daily/{day:%Y}/{day:%m}/{day.isoformat()}.md"
