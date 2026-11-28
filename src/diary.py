"""日記（日中に書きためる断片）の追記と、日報ファイル内の `## 日記` セクションの扱い。

日記の断片は日報と同じファイル（daily/YYYY/MM/YYYY-MM-DD.md）の末尾の `## 日記` セクションに
`- HH:MM 本文` の形で追記する。日報（上のセクション）は 1 日 1 回この断片から作り直し、
`## 日記` セクションは原文のまま残す。

日記チャンネルへの投稿は受付ごとにここで追記するだけで、Claude は呼ばない（コスト削減）。
"""

import html
import re
from datetime import date, datetime

import config
import github_client

HEADING = "## 日記"
_HEADING_LINE = re.compile(r"^## 日記\s*$", re.MULTILINE)
_NEXT_SECTION = re.compile(r"^#{1,2} ", re.MULTILINE)
_ENTRY = re.compile(r"^- \d{1,2}:\d{2} ", re.MULTILINE)
_MENTION = re.compile(r"<@[A-Z0-9]+>")
_LINK = re.compile(r"<((?:https?|mailto):[^|>]+)(?:\|([^>]+))?>")


def clean_slack_text(text: str) -> str:
    """Slack の書式（メンション・リンク・HTML エスケープ）を Markdown で読める形に直す。"""
    text = _MENTION.sub("", text)
    text = _LINK.sub(lambda m: f"[{m.group(2)}]({m.group(1)})" if m.group(2) else m.group(1), text)
    return html.unescape(text).strip()


def entry(at: datetime, text: str) -> str:
    """`- 14:20 本文` の 1 項目にする。複数行の投稿は 2 行目以降を字下げしてリストの中に収める。"""
    lines = [line.rstrip() for line in text.strip().splitlines()]
    body = "\n".join([lines[0]] + [f"  {line}" if line else "" for line in lines[1:]])
    return f"- {at:%H:%M} {body}"


def split(content: str) -> tuple[str, str]:
    """ファイルを（`## 日記` より前の部分, `## 日記` セクション）に分ける。セクションがなければ後者は空文字。"""
    match = _HEADING_LINE.search(content)
    if not match:
        return content.rstrip(), ""
    nxt = _NEXT_SECTION.search(content, match.end())
    end = nxt.start() if nxt else len(content)
    before = (content[: match.start()] + (content[end:] if nxt else "")).rstrip()
    return before, content[match.start() : end].rstrip()


def entries(section: str) -> list[str]:
    """`## 日記` セクションから断片を取り出す（各要素は `HH:MM 本文`）。"""
    body = _HEADING_LINE.sub("", section, count=1)
    starts = [m.start() for m in _ENTRY.finditer(body)]
    items = [body[s:e].strip() for s, e in zip(starts, starts[1:] + [len(body)])]
    return [re.sub(r"\n  ", "\n", item[2:]) for item in items]


def append_entry(content: str | None, day: date, line: str) -> str:
    """ファイルの `## 日記` セクションの末尾に 1 項目を足した全文を返す。ファイルやセクションがなければ作る。"""
    if not content or not content.strip():
        return f"# 日報 {day.isoformat()}\n\n{HEADING}\n{line}\n"
    before, section = split(content)
    section = f"{section}\n{line}" if section else f"{HEADING}\n{line}"
    return f"{before}\n\n{section}\n"


def with_report(content: str | None, report: str) -> str:
    """日報本文を差し替え、`## 日記` セクションはそのまま末尾に残した全文を返す。"""
    # Claude が日記セクションまで書いてしまっても、原文の方を残す
    report_part, _ = split(report)
    _, section = split(content or "")
    return f"{report_part}\n\n{section}\n" if section else f"{report_part}\n"


def read_section(day: date) -> str:
    """その日のファイルの `## 日記` セクション（なければ空文字）。"""
    try:
        content = github_client.read_file(github_client.daily_report_path(day), max_chars=1_000_000)
    except FileNotFoundError:
        return ""
    return split(content)[1]


def record(text: str, ts: str, day: date | None = None) -> str:
    """投稿を日記に追記する。日付は投稿時刻（JST）の日付で、day を渡せばそちらに入れる。ファイルの URL を返す。"""
    at = datetime.fromtimestamp(float(ts), config.TZ)
    day = day or at.date()
    line = entry(at, text)
    return github_client.update_file(
        github_client.daily_report_path(day),
        lambda content: append_entry(content, day, line),
        f"日記 {day.isoformat()} {at:%H:%M}",
    )
