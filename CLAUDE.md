# CLAUDE.md

個人用 AI 秘書 Slack Bot「Iza」。AWS SAM（Lambda + DynamoDB + EventBridge Scheduler）で動く。
セットアップ手順・機能一覧は README.md を参照。ここにはコードを触るときに知っておくべきことだけを書く。

## コマンド

```sh
sam build                 # Python 3.12 が必要（無ければ sam build --use-container）
sam deploy                # samconfig.toml の設定でデプロイ（region: ap-southeast-2, stack: ai-secretary）
sam logs --stack-name ai-secretary --tail
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/morning.json   # evening / weekly_cost / daily_report / todo_list も同様
```

main への push（PR のマージ）で GitHub Actions が `sam build` → `sam deploy` を自動実行する（`.github/workflows/deploy.yml`、OIDC ロールは `deploy/github-actions-role.yaml`、準備手順は `deploy/README.md`）。
`template.yaml` に新しい種類の AWS リソースを足すときは、デプロイ用ロールの権限も足す必要がある。

テストやリンターはない。動作確認はデプロイして Slack で話しかけるか、`sam remote invoke` で行う。

## 構成の要点

- **Lambda は 1 つで 3 役**（`src/app.py` の `handler` が振り分け）
  1. 受付：Function URL 経由の Slack イベント → 署名検証 → `store.claim_event` で重複排除 → 自分自身を非同期 invoke → 即 200
  2. ワーカー：`{"type": "slack_event"}` を受けて Claude で返答し、プレースホルダ「💭 考え中…」を書き換える
  3. 定時ジョブ：`{"job": "morning" | "evening" | "weekly_cost" | "todo_list" | "daily_report"}` → `jobs.py` の同名関数
- **受付モードでは重い import をしない**（`anthropic`, `google` など）。Slack の 3 秒ルールに間に合わせるため、`llm` / `jobs` は関数内で遅延 import している。新しい依存を追加するときもこの方針を守る。
- 自己呼び出しのため関数名は `${StackName}-secretary` に固定している（`!GetAtt` は循環参照になる）。
- 非同期実行・Scheduler ともにリトライ 0（二重返信防止）。
- オーナー（SSM の `slack_owner_user_id`）以外の発言には反応しない。

## モジュール

| ファイル | 役割 |
|---|---|
| `llm.py` | `chat()`＝tool use ループ（最大 10 ラウンド）、`generate_json()`＝定時ジョブ用の JSON schema 出力。どちらも `_create()` 経由で、使用量を `usage.record` に記録する |
| `tools.py` | Claude に渡すツール定義 `TOOLS` と `execute()`。ツールを足すときは定義と `_run` の分岐の両方を追加 |
| `instructions.py` | 秘書用リポジトリの `secretary.md` を取得してシステムプロンプトを組み立てる（コンテナ内で 1 時間キャッシュ、失敗時は `prompts.FALLBACK_CHARACTER`）。`read_manual` で `manuals/` 直下だけを読む |
| `prompts.py` | ツールの使い方（`TOOL_GUIDE`）と朝/夜/日報の定時ジョブの指示だけ。ユーザーが頻繁に手で調整するファイル |
| `jobs.py` | 朝のブリーフィング、夜の振り返り投稿、日中の ToDo 一覧、日記→日報の整形（`build_daily_report`。振り返り返信時と翌朝 5:00 の `daily_report`）＋未完了 ToDo 翌日移動、週次料金レポート |
| `diary.py` | 日記チャンネルの投稿を日報ファイル末尾の `## 日記` に追記、日記セクションの分割・差し替え |
| `store.py` | DynamoDB 単一テーブル（pk/sk）。キー設計は docstring 参照 |
| `usage.py` | 料金表 `PRICES` とコスト計算。モデルを追加・変更したら料金表も更新する |
| `errors.py` | Slack に出すエラー文。書き込み系ツールが済んだ後に失敗したら（`llm.PartialFailure`）済んだ操作を先に書く。API キー無効などは直し方を一言添える |
| `config.py` | 秘密情報は全部 SSM（`/ai-secretary/*`）から一括取得しコンテナ内でキャッシュ。環境変数でモデル等を設定 |
| `google_calendar.py` / `github_client.py` / `slack_api.py` | 外部 API の薄いラッパー（`requests` 直叩き。SDK は使っていない） |

## 決まりごと・注意点

- モデル：会話・定時ジョブ（Claude を使うもの）とも同じ 1 つ。`secretary.md` のフロントマター `model:` が最優先（`instructions.model()`、`usage.PRICES` にあるものだけ）、なければ環境変数 `MODEL`（既定 `claude-haiku-5-5`）。既定値を変えるときは `samconfig.toml` の `parameter_overrides` と `template.yaml`・`config.py` を揃える。フロントマターはシステムプロンプトには入れない。
- サーバー側フォールバック（`fallbacks: "default"`）は `llm.FALLBACK_MODELS` に含まれるモデルのみ。Haiku は非対応。
- ToDo は「ToDo」カレンダーの終日予定。完了は件名先頭の `✅ ` で表す。タイトル・メモの変更は `update_todo`（完了マークは保つ）で、削除→作り直しはしない。
- 予定の通知は `add_event` / `update_event` の `reminders`（`at`＝通知日時 か `minutes_before`）で `reminders.overrides`（popup）に変換する。
  API には「開始の何分前」で保存されるので、予定を動かすと通知も一緒にずれる。省略時は add＝カレンダー既定、update＝変更なし。
- ToDo の労力（小/中/大）は説明欄の `労力: 大` の行で表し、`_to_todo` では `effort` に分けて `notes` からは除く。`update_todo` でメモを変えても労力は保つ。
- 朝のブリーフィングと夜の振り返りの投稿先は `slack_api.post_channel()`（SSM の `slack_post_channel_id`、なければ DM）。週次料金レポートと ToDo 一覧は常に DM。
  チャンネルでは `message.channels` を購読していても、振り返りスレッドへのメンションなし返信だけを受け付ける（`app._should_handle`）。
- ToDo 一覧（`jobs.todo_list`）は毎時起動し、`secretary.md` のフロントマター `todo_list_hours`（`instructions.todo_list_hours()`、既定 [12, 18, 20]）の時だけ今日の未完了 ToDo を DM に送る。Claude は呼ばずコードで組み立てる（`build_todo_list`）。
  持ち越しは前日以前の未完了 ToDo と、`CARRIED/<date>` に記録した id（朝の持ち越し・日報作成時の翌日移動で記録）。未完了 0 件なら送らず、1 件でも完了していれば「全部終わったよ」を 1 日 1 回だけ送る。送ったものは DM の会話履歴にも残す。
- Issue の期限は本文の `due: YYYY-MM-DD` 行で表す（`github_client.DUE_PATTERN`）。
- 日報のパスは `daily/YYYY/MM/YYYY-MM-DD.md`（秘書用の別リポジトリ側）。
- 日記：日記チャンネル（SSM の `slack_diary_channel_id`）への投稿は、ワーカーで日報ファイル末尾の `## 日記` に `- HH:MM 本文` を追記して ✅ リアクションを付けるだけ（返信なし・Claude は呼ばない・会話履歴にも残さない）。日付は投稿時刻の JST。
  日報は `## 日記` の断片（振り返りへの返信も日記に追記してから使う）と ToDo から作り、`## 日記` セクションは原文のまま残す（`diary.with_report`）。
  作り直し判定と、移動済み ToDo の補完のため、作成時の断片数と翌日に移した ToDo を `REPORT/<date>` に保存している。
  同じファイルへの同時書き込みは `github_client.update_file` が読み直してリトライする。
- エラー表示：登録などが済んだ後の失敗を「エラー」だけで返さない。会話は `llm.PartialFailure` で済んだ操作を添え、振り返りは日記に記録できたことを伝える（日報は翌朝 5:00 に作り直される）。GitHub の PUT が 5xx でも読み直して中身が一致すれば成功とみなす（`github_client._committed_url`）。
- 返信スレッド：ユーザーがスレッド内で書いたときだけスレッド返信。会話キーは `channel` または `channel:thread_ts`。
- 振り返り待ち状態は 22:00 から 14 時間有効。日記への追記＋日報作成として処理するのは振り返りメッセージへのスレッド返信（`thread_ts == pending["ts"]`）だけで、スレッド外の DM は通常の `chat()` に回す（日報処理ではツールが使えないため）。
- キャラクター・口調・返答スタイル・返答テンプレートは秘書用リポジトリの `secretary.md` に一本化している。prompts.py に書かない。
  作業ごとの手順は同リポジトリの `manuals/`（日報のフォーマットは `manuals/manage_daily.md`）。
- Bot が出す文字列（固定文・プロンプト例を含む）に絵文字を入れない（secretary.md の方針）。ToDo の完了マーク `✅ ` はカレンダー上のデータなので例外。
- 返答は短く（コスト対策）。操作の報告だけにし、頼まれていない ToDo・予定の一覧を並べ直さない（secretary.md の返答テンプレート＋`TOOL_GUIDE`）。
- タイムゾーンは Asia/Tokyo（`config.now()` を使う）。深夜 0:00〜5:00 の「今日」「明日」は登録前に日付を確認させる（`prompts.TOOL_GUIDE`）。
- コメント・docstring・ユーザー向けメッセージは日本語。
- Google サービスアカウント鍵や `.env` は絶対にコミットしない。コミットするときはセキュリティ面を再確認する．