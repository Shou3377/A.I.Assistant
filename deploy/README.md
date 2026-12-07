# GitHub Actions で自動デプロイする

main にマージ（または push）されると、GitHub Actions が `sam build` と `sam deploy` を実行します（`.github/workflows/deploy.yml`）。
PC がなくても、スマホから PR をマージするだけでデプロイまで終わります。

- 対象：`src/`・`template.yaml`・`samconfig.toml`・ワークフロー自体が変わったときだけ動きます。README などの変更では動きません。
- 手動実行：GitHub の **Actions** → **Deploy** → **Run workflow**（ブランチは `main`）。
- 結果：**Actions** 画面で見られます。失敗するとオーナーの Slack DM に、コミット名とログの URL が届きます（AWS へのログイン自体に失敗したときは届かないので、GitHub からのメール通知で気づけます）。
- 認証：AWS の長期アクセスキーは GitHub に置きません。OIDC で、`main` ブランチで動くワークフローだけが一時的な認証情報を受け取れます。

## 初回だけ行う準備

### 1. AWS に GitHub Actions 用の IAM ロールを作る

`deploy/github-actions-role.yaml` を CloudFormation で作成します。どちらか好きな方で。

**A. AWS コンソールで（スマホのブラウザでも可）**

1. 先に **IAM** → **ID プロバイダ** を開き、`token.actions.githubusercontent.com` が既にあるか確認します（あれば手順 5 で `CreateOidcProvider` を `false` に）。
2. リージョンを **アジアパシフィック (シドニー) ap-southeast-2** にして **CloudFormation** → **スタックの作成** → **新しいリソースを使用（標準）**。
3. **テンプレートファイルのアップロード** で `deploy/github-actions-role.yaml` を選びます（スマホなら GitHub の Raw 画面からファイルを保存しておく）。
4. スタック名：`ai-secretary-github-deploy`
5. パラメータは基本そのまま。OIDC プロバイダが既にある場合だけ `CreateOidcProvider` を `false`。
6. 最後の画面で「AWS CloudFormation によって IAM リソースがカスタム名で作成される場合があることを承認します」にチェックして **送信**。
7. 完了したら **出力** タブの `RoleArn`（`arn:aws:iam::123456789012:role/ai-secretary-github-deploy`）を控えます。

**B. PC のコマンドで**

```sh
aws cloudformation deploy \
  --region ap-southeast-2 \
  --stack-name ai-secretary-github-deploy \
  --template-file deploy/github-actions-role.yaml \
  --capabilities CAPABILITY_NAMED_IAM
# OIDC プロバイダが既にあるときは末尾に --parameter-overrides CreateOidcProvider=false

aws cloudformation describe-stacks --region ap-southeast-2 \
  --stack-name ai-secretary-github-deploy \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text
```

### 2. GitHub にロールの ARN を登録する

リポジトリの **Settings** → **Secrets and variables** → **Actions** → **Variables** タブ → **New repository variable**

| Name | Value |
|---|---|
| `AWS_DEPLOY_ROLE_ARN` | 手順 1 で控えた `RoleArn` |

ARN は秘密情報ではないので Secrets ではなく Variables で構いません。

### 3. 動作確認

**Actions** → **Deploy** → **Run workflow** で一度実行し、緑になれば完了です。変更がなければ「No changes to deploy」で成功します。

## ロールの権限について

ロールが触れるのは、`ai-secretary` スタックとその中のリソース（名前が `ai-secretary-` で始まる Lambda・DynamoDB・IAM ロールと、EventBridge Scheduler のスケジュール）、SAM の成果物用 S3 バケット、失敗通知用の SSM パラメータ 2 つ（`slack_bot_token` と `slack_owner_user_id`）だけです。

`template.yaml` に新しい種類の AWS リソース（SQS や S3 バケットなど）を足すと、権限不足でデプロイが失敗します。そのときは `deploy/github-actions-role.yaml` に権限を足し、手順 1 と同じスタックを更新してください（ロールは自分自身の権限を変えられないようにしてあるので、更新はコンソールか PC から行います）。

## ロールのテンプレートを更新するとき

CloudFormation → `ai-secretary-github-deploy` を選ぶ → **更新** → **既存テンプレートを置き換える** → 新しい `deploy/github-actions-role.yaml` をアップロード → パラメータはそのまま進めて送信。

## うまくいかないとき

| 症状 | 確認すること |
|---|---|
| `Could not assume role` / `Not authorized to perform sts:AssumeRoleWithWebIdentity` | Variables の `AWS_DEPLOY_ROLE_ARN` が正しいか。`main` 以外のブランチから手動実行していないか。リポジトリを作り直した・名前を変えたときは、テンプレートの `GitHubOwnerId` / `GitHubRepoId`（`gh api repos/<owner>/<name>` の `owner.id` と `id`）を合わせる |
| `AccessDenied`（`cloudformation` / `iam` / `lambda` など） | 上の「ロールの権限について」。エラーに出ている操作をロールに足す |
| `Credentials could not be loaded` | ワークフローの `permissions: id-token: write` が消えていないか |
