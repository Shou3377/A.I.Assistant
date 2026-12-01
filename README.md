# A.I.Assistant — 個人用AI秘書 Slack Bot

Slack で話しかけると Claude が返事をする、自分専用の AI 秘書です。
Google カレンダーの ToDo と GitHub の Issue を管理し、朝と夜には自分から声をかけてくれます。
行動を後押しする秘書と、情報系の大学生向けの学習の先生を兼ねています。

## できること

| 機能 | 内容 |
|---|---|
| 会話 | DM、またはチャンネルで `@Iza` とメンションすると返事をする（スレッド内で話しかけたときだけスレッドで返信） |
| ToDo | Google カレンダーの「ToDo」カレンダーに追加・完了・日付変更・削除。例：「明日までにレポート提出をToDoに入れて」 |
| 予定 | 普段使っているカレンダーの予定を読む・追加・変更・削除する（任意）。例：「金曜15時から1時間、ゼミの打ち合わせ入れて」 |
| 日課 | 毎日・曜日指定で続けたいことを登録し、連続達成日数を数える。チャットで「AtCoderやった」と言うか、夜の振り返りに書くと記録される。例：「平日は英単語を日課にして」 |
| GitHub | 秘書用リポジトリの Issue の確認・作成・クローズ、日報 Markdown のコミット、ファイル（過去の日報やメモ）の閲覧。例：「今週の日報を読んで振り返りして」 |
| 朝 7:30 | 今日の予定・ToDo・日課と連続日数・昨日の日報の「明日やること」・期限が近い Issue・今日の学習テーマを投稿（投稿チャンネルを設定していればそのチャンネル、なければ DM） |
| 日記 | 日記チャンネル（任意）に投稿すると、その日の日報ファイル末尾の `## 日記` に `- 14:20 本文` の形で追記し、✅ リアクションを付ける（返信なし・Claude は呼ばない） |
| 夜 22:00 | 振り返りを促す投稿（朝と同じ投稿先）。スレッドで返信すると日記に追記し、その日の日記と ToDo の状況から日報を作って GitHub にコミットし、未完了の ToDo を翌日に移す |
| 朝 5:00 | 前日の日記から日報を作る（振り返りに返信しなかった日や、日報を作った後に日記を書き足した日だけ。断片が増えていなければ何もしない） |
| 12・18・20時 | 今日の未完了 ToDo の一覧（件名・労力・メモの「締切:」行）と持ち越し分を DM に送る（Claude は使わない）。時刻は secretary.md のフロントマター `todo_list_hours` で変更できる。未完了がなければ送らず、その日に完了したものがあれば「今日のToDoは全部終わったよ」を 1 回だけ送る |
| Gmail 通知 | 受信トレイの「メイン」タブの未読メールを 5 分おきに #gmail-notify へ投稿（差出人・件名・本文の冒頭 200 文字・Gmail へのリンク）。Lambda ではなく Google Apps Script で動く（任意、手順 9） |
| 日曜 21:00 | 1週間分の Claude API 料金の目安（用途別・モデル別、先週との比較、月額の見込み）を DM に投稿 |

## 仕組み

```
Slack ──(Events API)──► Lambda Function URL
                          │ ① 署名検証 → 重複チェック → 自分自身を非同期で呼ぶ → すぐ 200 を返す（3秒ルール対策）
                          ▼
                        Lambda（ワーカー）
                          │ ② DynamoDB から直近の会話を取得
                          │ ③ Claude を呼ぶ（tool use でカレンダー / GitHub を操作）
                          │ ④ Slack に返信し、会話を DynamoDB に保存
EventBridge Scheduler ──► Lambda（07:30 朝 / 22:00 夜、Asia/Tokyo）

秘密情報（APIキー・トークンなど）はすべて SSM Parameter Store に保存
```

- **Lambda は1つ**で、受付・ワーカー・定時ジョブの3役を担当します（`src/app.py`）。
- **ToDo** は「ToDo」カレンダー上の終日予定です。完了すると件名の先頭に `✅` が付きます。
  前日以前の未完了 ToDo は、朝のブリーフィングのときに今日へ自動で持ち越します。
- **Issue の期限**：GitHub の Issue には期限欄がないので、本文に `due: 2026-11-20` のような行を書く決まりにしています（秘書経由で作れば自動で入ります）。
- **日報**はリポジトリの `daily/YYYY/MM/YYYY-MM-DD.md` に保存されます。
- **自分以外のユーザーには反応しません**（SSM に登録したユーザーID のみ）。

### ファイル構成

```
template.yaml           AWS SAM テンプレート（Lambda / Function URL / DynamoDB / Scheduler）
slack-manifest.yaml     Slack アプリ作成用マニフェスト
events/                 定時ジョブの手動テスト用イベント
src/
  app.py                エントリポイント（受付 / ワーカー / 定時ジョブの振り分け）
  llm.py                Claude 呼び出しと tool use ループ
  tools.py              Claude に渡すツールの定義と実行
  prompts.py            ツールの使い方・朝/夜/日報のプロンプト ← 好みに合わせて編集してOK
  instructions.py       秘書用リポジトリの secretary.md（キャラクター・返答スタイル）と manuals/ の読み込み
  jobs.py               朝のブリーフィング・夜の振り返り・日報作成・週次料金レポート
  usage.py              Claude API の使用量の記録と料金計算
  google_calendar.py    Google Calendar API
  github_client.py      GitHub API
  slack_api.py          Slack API と署名検証
  store.py              DynamoDB（会話履歴・状態）
  config.py             SSM からの設定読み込み
gas/gmail-notify/       Gmail の新着を #gmail-notify に通知する Google Apps Script（clasp で管理）
```

---

# セットアップ手順

全体で 1〜2 時間ほどかかります。途中で控える値がたくさん出てくるので、**メモ帳を開いておく**と楽です。
最後の手順 5 で、控えた値を SSM Parameter Store に登録します。

| 控える値 | 取得する手順 |
|---|---|
| Slack Bot Token（`xoxb-...`） | 1 |
| Slack Signing Secret | 1 |
| 自分の Slack メンバーID（`U...`） | 1 |
| Google サービスアカウントの JSON 鍵ファイル | 2 |
| ToDo カレンダーのカレンダーID | 2 |
| （任意）予定カレンダーのカレンダーID | 2 |
| GitHub PAT（`github_pat_...`） | 3 |
| GitHub リポジトリ名（`ユーザー名/リポジトリ名`） | 3 |
| Anthropic API キー（`sk-ant-...`） | 4 |

## 0. 事前準備（ツールのインストール）

Windows を想定しています（Mac でもほぼ同じです）。

1. **AWS アカウント**を作成します。
2. **AWS CLI v2** をインストールします：https://docs.aws.amazon.com/ja_jp/cli/latest/userguide/getting-started-install.html
3. **AWS SAM CLI** をインストールします（最新版にしてください）：https://docs.aws.amazon.com/ja_jp/serverless-application-model/latest/developerguide/install-sam-cli.html
4. **Python 3.12** をインストールします：https://www.python.org/downloads/
   - `sam build` は Lambda と同じバージョンの Python を使います。3.13 や 3.14 しか入っていないとビルドに失敗します。
   - Docker Desktop が入っていれば、Python 3.12 の代わりに `sam build --use-container` も使えます。
5. AWS CLI の認証を設定します。IAM ユーザー（または IAM Identity Center）を作って、次を実行します。
   ```powershell
   aws configure
   # Default region name には ap-northeast-1（東京）を入力
   ```
   確認：`aws sts get-caller-identity` でアカウント情報が出れば OK です。

## 1. Slack アプリを作る

1. Slack で個人用のワークスペースを用意します（https://slack.com/get-started で無料で作れます）。
2. https://api.slack.com/apps を開き、**Create New App** → **From a manifest** を選びます。
3. ワークスペースを選び、このリポジトリの `slack-manifest.yaml` の中身を貼り付けて（YAML タブ）作成します。
4. 左メニューの **Basic Information** → **App Credentials** にある **Signing Secret** を控えます。
5. 左メニューの **Install App** → **Install to Workspace** → 許可します。
   表示された **Bot User OAuth Token**（`xoxb-` で始まる）を控えます。
6. **自分のメンバーID**を控えます：Slack で自分のアイコン → **プロフィール** → **︙** → **メンバーIDをコピー**（`U` で始まる文字列）。

> Event Subscriptions（Slack からイベントを受け取る URL）は、デプロイして URL が決まってから設定します（手順 7）。

## 2. Google カレンダーとサービスアカウントを設定する

サービスアカウントは「ロボット用の Google アカウント」です。自分のカレンダーをこのアカウントに共有すると、Bot がそのカレンダーを読み書きできるようになります。

### 2-1. サービスアカウントを作る

1. https://console.cloud.google.com/ を開き、上部のプロジェクト選択から **新しいプロジェクト** を作ります（名前は `ai-secretary` など）。
2. **API とサービス** → **ライブラリ** で「Google Calendar API」を検索し、**有効にする** を押します。
3. **IAM と管理** → **サービス アカウント** → **サービス アカウントを作成**。
   名前を入力して作成します（ロールの付与は不要なので、そのまま「完了」で OK）。
4. 作成したサービスアカウントの **メールアドレス**（`xxx@プロジェクト名.iam.gserviceaccount.com`）を控えます。
5. そのサービスアカウントを開き、**鍵** タブ → **鍵を追加** → **新しい鍵を作成** → **JSON** を選びます。
   JSON ファイルがダウンロードされます。**これはパスワードと同じなので、Git にコミットしたり人に渡したりしないでください。**

### 2-2. 「ToDo」カレンダーを作って共有する

1. https://calendar.google.com/ を開き、左の **他のカレンダー** の **＋** → **新しいカレンダーを作成** で、名前「ToDo」のカレンダーを作ります。
2. 作成した「ToDo」カレンダーの **設定と共有** を開きます。
3. **特定のユーザーまたはグループと共有する** → **ユーザーやグループを追加** で、サービスアカウントのメールアドレスを入力します。
   権限は **予定の変更** を選びます。
4. 同じ画面の下の方にある **カレンダーの統合** → **カレンダー ID**（`...@group.calendar.google.com`）を控えます。

### 2-3. （任意）普段の予定カレンダーを共有する

朝のブリーフィングに授業やバイトなどの予定も入れたい場合や、Iza に予定を登録してもらいたい場合は、メインのカレンダーも同じ方法でサービスアカウントに共有します。
権限は **予定の変更** にします（読むだけでよければ **予定の表示（すべての予定の詳細）** でも動きますが、予定の追加・変更・削除はできません）。メインカレンダーのカレンダーID は、通常は自分の Gmail アドレスです。

## 3. GitHub リポジトリと fine-grained PAT を用意する

1. GitHub で秘書用のリポジトリを作ります（例：`secretary`、**Private** 推奨、「Add a README file」にチェック）。
2. https://github.com/settings/personal-access-tokens/new を開きます（Settings → Developer settings → Personal access tokens → **Fine-grained tokens**）。
3. 次のように設定して **Generate token** を押します。
   - **Token name**：`ai-secretary`
   - **Expiration**：お好みで（期限が切れたら作り直して、手順 5 で値を更新します）
   - **Repository access**：**Only select repositories** → 手順 1 のリポジトリだけを選ぶ
   - **Permissions** → **Repository permissions**：
     - **Contents**：Read and write（日報のコミットに使用）
     - **Issues**：Read and write
     - **Metadata**：Read-only（自動で付きます）
4. 表示されたトークン（`github_pat_...`）を控えます。この画面を閉じると二度と表示されません。
5. リポジトリ名を `ユーザー名/リポジトリ名` の形式で控えます（例：`Shou3377/secretary`）。

## 4. Anthropic API キーを発行する

1. https://console.anthropic.com/ にログインします。
2. **Billing** でクレジットを購入します（API は従量課金です）。
3. **API Keys** → **Create Key** でキーを作り、`sk-ant-...` を控えます。

## 5. 秘密情報を SSM Parameter Store に登録する

控えた値を、暗号化された `SecureString` として登録します。PowerShell で次を実行してください（`"..."` を自分の値に置き換えます）。

```powershell
$region = "ap-northeast-1"
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/anthropic_api_key     --value "sk-ant-..."
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/slack_bot_token       --value "xoxb-..."
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/slack_signing_secret  --value "Signing Secretの値"
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/slack_owner_user_id   --value "U0123456789"
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/google_todo_calendar_id --value "xxxx@group.calendar.google.com"
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/github_token          --value "github_pat_..."
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/github_repo           --value "ユーザー名/secretary"

# サービスアカウントの JSON はファイルから読み込む（パスはダウンロードした場所に合わせる）
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/google_service_account_json --value file://C:/Users/あなた/Downloads/xxxx.json

# （任意）予定カレンダー
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/google_schedule_calendar_id --value "you@gmail.com"

# （任意）朝のブリーフィング・夜の振り返りを投稿するチャンネル（未設定なら DM）。手順 8 も参照
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/slack_post_channel_id --value "C0123456789"

# （任意）日記チャンネル（未設定なら日記機能は使わない）。手順 8 も参照
aws ssm put-parameter --region $region --type SecureString --name /ai-secretary/slack_diary_channel_id --value "C0123456789"
```

- 登録できたかの確認：`aws ssm get-parameters-by-path --region ap-northeast-1 --path /ai-secretary --query "Parameters[].Name"`
- 値を更新するときは、同じコマンドに `--overwrite` を付けます。Bot は読み込んだ値をしばらく覚えているので、すぐ反映したいときは次のコマンドで Bot を起動し直します（コードを変えていないと `sam deploy` では反映されません）。
  ```powershell
  aws lambda update-function-configuration --function-name ai-secretary-secretary --description "restart $(Get-Date -Format s)"
  ```
- 登録が済んだら、ダウンロードした JSON 鍵ファイルは削除して構いません。

## 6. デプロイする

このリポジトリのフォルダで次を実行します。

```powershell
sam build
sam deploy --guided
```

`--guided` ではいくつか質問されます。

| 質問 | 入力例 |
|---|---|
| Stack Name | `ai-secretary` |
| AWS Region | `ap-northeast-1` |
| Parameter SsmPrefix / Model / HistoryLimit | そのまま Enter（デフォルト） |
| Confirm changes before deploy | `y` |
| Allow SAM CLI IAM role creation | `y` |
| **SecretaryFunction Function Url has no authentication. Is this okay?** | `y`（Slack の署名検証で守っています） |
| Save arguments to configuration file | `y`（2回目以降は `sam build; sam deploy` だけで OK） |

完了すると **Outputs** に `SlackEventsUrl`（`https://xxxx.lambda-url.ap-northeast-1.on.aws/`）が表示されるので控えます。

## 7. Slack の Event Subscriptions を設定する

1. https://api.slack.com/apps → 作ったアプリ → **Event Subscriptions** を開き、**Enable Events** をオンにします。
2. **Request URL** に `SlackEventsUrl` を貼り付けます。数秒で **Verified ✓** になれば成功です。
3. **Subscribe to bot events** → **Add Bot User Event** で次の2つを追加します。
   - `message.im`（DM を受け取る）
   - `app_mention`（メンションを受け取る）
   - （任意）`message.channels`：投稿チャンネルを設定したとき、振り返りスレッドに `@Iza` なしで返信できるようになります。
     あわせて **OAuth & Permissions** の Bot Token Scopes に `channels:history` を追加します。振り返りスレッドと日記チャンネル以外の発言には反応しません。
   - （日記を使うとき）日記チャンネルが公開なら `message.channels`、プライベートなら `message.groups`（Bot Token Scopes に `groups:history`）。
     ✅ リアクションを付けるため、Bot Token Scopes に `reactions:write` も追加します。
4. **Save Changes** を押します。画面上部に再インストールを求めるバナーが出たら、**reinstall your app** から再インストールします。

## 8. 動かしてみる

- Slack の左メニュー **App** から「AI秘書」を開き、DM で「こんにちは」と送ってみます。「💭 考え中…」が返答に変われば成功です。
- 「明日の15時までに課題提出ってToDoに入れて」「今週のToDoは？」「二分探索を教えて」などを試してみてください。
- チャンネルで使うときは、そのチャンネルに `/invite @Iza` してからメンションします。
- 朝・夜の投稿をチャンネル（例：#general）にしたいときは、そのチャンネルに `/invite @Iza` し、
  チャンネル名をクリックして一番下に出る **チャンネル ID**（`C...`）を `slack_post_channel_id` に登録します（手順 5）。
  チャンネルの投稿は他のメンバーにも見えるので、ToDo や日報の内容が見えても困らないチャンネルを選んでください。

- 日記を使うときは、日記用のチャンネル（プライベート推奨）を作って `/invite @Iza` し、チャンネル ID を `slack_diary_channel_id` に登録します（手順 5）。
  投稿はすべて日記として扱い、返信はしません。受け付けると ✅、失敗すると ❌ のリアクションが付きます。日付の区切りは日本時間の 0 時です。

定時ジョブは、時間を待たずに手動で実行して試せます。

```powershell
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/morning.json
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/evening.json
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/weekly_cost.json
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/daily_report.json
sam remote invoke SecretaryFunction --stack-name ai-secretary --event-file events/todo_list.json   # todo_list_hours 以外の時刻に実行すると何もしない
```

夜の投稿にスレッドで返信すると、返信が日記に追記されて日報がコミットされ、未完了の ToDo が翌日に移ります。スレッドの外に書いたことは通常の依頼として扱われます。
返信待ちの状態は翌日の昼 12 時ごろまで続きます。

## 9. （任意）Gmail の新着を Slack に通知する

Gmail の確認は Lambda ではなく Google Apps Script（GAS）で行い、Iza のボットトークンで投稿します。
GAS が自動で用意する Google Cloud プロジェクトを使うので、OAuth 同意画面の「テスト」状態でリフレッシュトークンが 7 日で切れる問題が起きません。
**プロジェクトの設定で自分の GCP プロジェクトに切り替えないでください**（切り替えると同意画面の制限を受けます）。

1. Slack で通知先のチャンネル（例：#gmail-notify）に `/invite @Iza` します。Bot Token Scopes の `chat:write` が必要です（マニフェストに入っています）。
2. clasp をインストールしてログインします。https://script.google.com/home/usersettings で **Google Apps Script API** をオンにしておきます。
   ```powershell
   npm install -g @google/clasp
   clasp login
   ```
3. スクリプトを作ってコードを送ります。`clasp create` は手元の `appsscript.json` を上書きするので、`git checkout` で戻してから push します。
   ```powershell
   cd gas/gmail-notify
   clasp create --type standalone --title "gmail-notify" --rootDir .
   git checkout appsscript.json
   clasp push -f
   ```
   `.clasp.json`（scriptId）はコミットしない設定にしています。別の PC では `clasp clone <scriptId> --rootDir .` で取ってきます。
4. `clasp open-script`（古い clasp なら `clasp open`）でエディタを開き、**プロジェクトの設定** → **スクリプト プロパティ** に次を追加します。
   | プロパティ | 値 |
   |---|---|
   | `SLACK_BOT_TOKEN` | Iza の Bot User OAuth Token（`xoxb-...`。SSM の `slack_bot_token` と同じ） |
   | `SLACK_CHANNEL_ID` | （任意）投稿先のチャンネル ID。省略時は `C0CMV4J2ZHC`（#gmail-notify） |
   | `GMAIL_QUERY` | （任意）対象メールの Gmail 検索式。省略時は `in:inbox category:primary is:unread` |
   | `SNIPPET_LENGTH` | （任意）本文の冒頭を何文字載せるか。省略時は 200、`0` で載せない |
5. エディタで関数 `testPost` を選んで実行し、権限を承認します。「このアプリは Google で確認されていません」と出たら **詳細** → **gmail-notify（安全ではないページ）に移動** で進みます（自分のスクリプトなので問題ありません）。
   チャンネルにテスト投稿が出れば OK です。`not_in_channel` エラーなら手順 1 の招待を確認します。
6. 関数 `setup` を実行します。`notified` ラベルと 5 分おきのトリガーを作り、いま溜まっている未読は通知せずに通知済みとして記録します。止めるときは `teardown` を実行します。

- 通知したメールのスレッドには Gmail の `notified` ラベルが付きます。二重通知の防止はメッセージ単位で行うので、通知済みスレッドへの返信もちゃんと届きます。
- 通知前に既読にしたメールは通知されません。
- 投稿にはメッセージのメタデータ（`event_type: gmail_message`、Gmail のメッセージ ID など）を付けています。Iza がこの投稿を処理する機能を足すときに使えます。
- 実行が失敗し続けると、Google から失敗通知のメールが届きます。実行ログはエディタの **実行数** で見られます。

## ログの見方・困ったとき

```powershell
sam logs --stack-name ai-secretary --tail
```

| 症状 | 確認すること |
|---|---|
| Request URL が Verified にならない | `sam logs` を確認。`SSM parameters missing` と出ていたら手順 5 の登録漏れ。`invalid signature` なら Signing Secret の値が違う |
| URL にアクセスすると `403 Forbidden` | SAM CLI が古い可能性があります。最新版に更新して再デプロイしてください |
| DM しても反応しない | `slack_owner_user_id` が自分のメンバーID か確認。App Home の Messages タブが有効か、`message.im` を登録したか確認 |
| 「Sending messages to this app has been turned off」と表示される | アプリ設定の **App Home** → **Show Tabs** → **Messages Tab** をオンにし、「Allow users to send Slash commands and messages from the messages tab」にチェック |
| ToDo の操作で 404 / 403 エラー | カレンダーをサービスアカウントに **予定の変更** 権限で共有したか、カレンダーID が正しいか確認 |
| GitHub で 403 / 404 エラー | PAT の対象リポジトリと権限（Contents / Issues の Read and write）、`github_repo` の表記を確認 |
| `sam build` で Python のバージョンエラー | Python 3.12 をインストールするか、`sam build --use-container` を使う |

## カスタマイズ

- **秘書のキャラクターや学習の方向性**：`src/prompts.py` を編集して `sam build; sam deploy` します。
- **通知の時刻**：`template.yaml` の `ScheduleExpression`（`cron(分 時 日 月 曜日 年)`、時刻は日本時間）を変えます。
- **ToDo 一覧を送る時刻**：秘書用リポジトリの `secretary.md` のフロントマターに `todo_list_hours: [12, 18, 20]` のように時（日本時間、0〜23）を書きます（最大 1 時間で反映、デプロイ不要）。書かなければ 12・18・20 時、`[]` なら送りません。
- **Claude に渡す会話の件数**：`sam deploy --parameter-overrides HistoryLimit=30`
- **Claude のモデル**：会話・朝のブリーフィング・日報作成のすべてで同じモデルを使います（ToDo 一覧は Claude を使いません）。
  秘書用リポジトリの `secretary.md` の先頭に次のように書くとそのモデルになり（最大 1 時間で反映、デプロイ不要）、書かなければ `Model`（デフォルト `claude-haiku-5-5`）です。
  使えるのは `src/usage.py` の料金表にあるモデルだけです。
  ```markdown
  ---
  model: claude-sonnet-5-5
  ---
  ```
  `Model` 自体を変えるときは `samconfig.toml` の `parameter_overrides` の `Model` を書き換えて `sam deploy` します（例：もっと質を上げたいなら `claude-opus-5-5`）。

## 料金の目安

個人利用なら AWS 側（Lambda / DynamoDB / Scheduler / SSM 標準パラメータ）はほぼ無料枠に収まります。
主な費用は Anthropic API の従量課金です。毎週日曜 21:00 に、その週の料金の目安が DM で届きます。
これは `src/usage.py` の料金表から計算した目安なので、正確な金額は https://console.anthropic.com/ の Usage で確認してください。
料金が改定されたときや、別のモデルを使うときは `src/usage.py` の `PRICES` を更新します。

## セキュリティについて

- 秘密情報はコードに書かず、すべて SSM Parameter Store（SecureString）から読み込みます。
- Slack からのリクエストは署名（HMAC-SHA256）とタイムスタンプで検証し、5 分以上前のリクエストは拒否します。
- Bot は SSM に登録したオーナー以外のメッセージを無視します。カレンダーと GitHub を操作できる Bot なので、この設定は外さないでください。
- GitHub PAT は秘書用リポジトリだけに権限を絞っています。
