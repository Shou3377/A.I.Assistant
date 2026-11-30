"""秘書用リポジトリにある指示ファイル（secretary.md と manuals/）の読み込み。

secretary.md はシステムプロンプトの先頭に入れる。キャラクター・口調・返答スタイルはこのファイルで決まる。
取得結果はコンテナ内でキャッシュし、REFRESH_SECONDS ごとに取り直す（内容が同じならプロンプトキャッシュも効いたまま）。
取得に失敗したときは prompts.FALLBACK_CHARACTER で動き続ける。

先頭のフロントマターで使うモデルと ToDo 一覧を送る時刻を変えられる。フロントマターはプロンプトには入れない。

    ---
    model: claude-sonnet-5-5        # 書かなければ config.MODEL
    todo_list_hours: [12, 18, 20]   # 書かなければ DEFAULT_TODO_LIST_HOURS（JST の時。0〜23）
    ---
"""

import re
import time

import config
import github_client
import prompts
import usage

SECRETARY_PATH = "secretary.md"
MANUAL_DIR = "manuals"
REFRESH_SECONDS = 60 * 60  # 取得に成功したら 1 時間は使い回す
RETRY_SECONDS = 5 * 60  # 失敗したら 5 分は最低限のプロンプトで動く
DEFAULT_TODO_LIST_HOURS = (12, 18, 20)
MANUAL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*(\.md)?$")

FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)

_cache: dict = {"prompt": None, "model": None, "todo_list_hours": None, "expires": 0.0}


def _load_secretary_md() -> str | None:
    try:
        return github_client.read_file(SECRETARY_PATH).strip()
    except Exception as e:  # ネットワークやトークンの問題でも会話は止めない
        print(f"{SECRETARY_PATH} の取得に失敗: {e!r}")
        return None


def _split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """先頭の --- で囲まれた「key: value」行を辞書にし、残りの本文と一緒に返す。"""
    match = FRONTMATTER.match(text)
    if not match:
        return {}, text
    meta = {}
    for line in match.group(1).splitlines():
        key, sep, value = line.partition(":")
        if sep and key.strip() and not key.lstrip().startswith("#"):
            meta[key.strip().lower()] = value.split("#", 1)[0].strip().strip("\"'")
    return meta, text[match.end() :].strip()


def _model_from(meta: dict[str, str]) -> str | None:
    model = meta.get("model")
    if model and model not in usage.PRICES:
        print(f"{SECRETARY_PATH}: 料金表にないモデル {model!r} は使わず、既定の {config.MODEL} にします")
        return None
    return model or None


def _todo_list_hours_from(meta: dict[str, str]) -> tuple[int, ...] | None:
    """「[12, 18, 20]」や「12, 18, 20」を時のタプルにする。読めない値なら None（既定値を使う）。"""
    raw = meta.get("todo_list_hours")
    if raw is None:
        return None
    try:
        hours = tuple(sorted({int(h) for h in raw.strip().strip("[]").split(",") if h.strip()}))
    except ValueError:
        hours = None
    if hours is None or any(not 0 <= h <= 23 for h in hours):
        print(f"{SECRETARY_PATH}: todo_list_hours {raw!r} が読めないので既定の {list(DEFAULT_TODO_LIST_HOURS)} にします")
        return None
    return hours  # [] と書けば一覧を送らない


def _refresh() -> None:
    now = time.time()
    if _cache["prompt"] is not None and now < _cache["expires"]:
        return
    secretary = _load_secretary_md()
    if secretary:
        meta, body = _split_frontmatter(secretary)
        _cache["prompt"] = f"{body}\n\n{prompts.TOOL_GUIDE}"
        _cache["model"] = _model_from(meta)
        _cache["todo_list_hours"] = _todo_list_hours_from(meta)
        _cache["expires"] = now + REFRESH_SECONDS
    else:
        # 前回取れた内容があればそちらを使い続ける
        if _cache["prompt"] is None:
            _cache["prompt"] = f"{prompts.FALLBACK_CHARACTER}\n\n{prompts.TOOL_GUIDE}"
        _cache["expires"] = now + RETRY_SECONDS


def system_prompt() -> str:
    """secretary.md ＋ ツールの使い方。llm._create から毎回呼ばれる。"""
    _refresh()
    return _cache["prompt"]


def model() -> str:
    """使うモデル。secretary.md の model があればそれ、なければ config.MODEL。"""
    _refresh()
    return _cache["model"] or config.MODEL


def todo_list_hours() -> tuple[int, ...]:
    """今日の ToDo 一覧を送る時（JST）。secretary.md の todo_list_hours があればそれ、なければ既定値。"""
    _refresh()
    hours = _cache["todo_list_hours"]
    return DEFAULT_TODO_LIST_HOURS if hours is None else hours


def read_manual(name: str) -> str:
    """manuals/ 直下のマニュアルを読む。パスの区切りや .. を含む名前は受け付けない。"""
    name = name.strip()
    if name.startswith(f"{MANUAL_DIR}/"):
        name = name[len(MANUAL_DIR) + 1 :]
    if not MANUAL_NAME.match(name):
        raise ValueError(f"マニュアル名が不正です（manuals/ 直下のファイル名だけ指定できます）: {name}")
    if not name.endswith(".md"):
        name += ".md"
    return github_client.read_file(f"{MANUAL_DIR}/{name}")


def daily_report_manual() -> str | None:
    """日報のフォーマット（manuals/manage_daily.md）。取れなければ None。"""
    try:
        return read_manual("manage_daily.md")
    except Exception as e:
        print(f"日報マニュアルの取得に失敗: {e!r}")
        return None
