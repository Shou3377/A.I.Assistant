"""秘書用リポジトリにある指示ファイル（secretary.md と manuals/）の読み込み。

secretary.md はシステムプロンプトの先頭に入れる。キャラクター・口調・返答スタイルはこのファイルで決まる。
取得結果はコンテナ内でキャッシュし、REFRESH_SECONDS ごとに取り直す（内容が同じならプロンプトキャッシュも効いたまま）。
取得に失敗したときは prompts.FALLBACK_CHARACTER で動き続ける。
"""

import re
import time

import github_client
import prompts

SECRETARY_PATH = "secretary.md"
MANUAL_DIR = "manuals"
REFRESH_SECONDS = 60 * 60  # 取得に成功したら 1 時間は使い回す
RETRY_SECONDS = 5 * 60  # 失敗したら 5 分は最低限のプロンプトで動く
MANUAL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]*(\.md)?$")

_cache: dict = {"prompt": None, "expires": 0.0}


def _load_secretary_md() -> str | None:
    try:
        return github_client.read_file(SECRETARY_PATH).strip()
    except Exception as e:  # ネットワークやトークンの問題でも会話は止めない
        print(f"{SECRETARY_PATH} の取得に失敗: {e!r}")
        return None


def system_prompt() -> str:
    """secretary.md ＋ ツールの使い方。llm._create から毎回呼ばれる。"""
    now = time.time()
    if _cache["prompt"] is None or now >= _cache["expires"]:
        secretary = _load_secretary_md()
        if secretary:
            _cache["prompt"] = f"{secretary}\n\n{prompts.TOOL_GUIDE}"
            _cache["expires"] = now + REFRESH_SECONDS
        else:
            # 前回取れた内容があればそちらを使い続ける
            if _cache["prompt"] is None:
                _cache["prompt"] = f"{prompts.FALLBACK_CHARACTER}\n\n{prompts.TOOL_GUIDE}"
            _cache["expires"] = now + RETRY_SECONDS
    return _cache["prompt"]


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
