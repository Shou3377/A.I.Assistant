/**
 * Gmail の新着メールを Slack の #gmail-notify に通知する（Google Apps Script）。
 *
 * - 5 分おきの時間主導トリガーで checkNewMail() を実行する（setup() で作る）
 * - 対象は受信トレイの「メイン」タブの未読メール。通知した Gmail のスレッドには notified ラベルを付ける
 * - 二重通知の防止はメッセージ ID 単位で行う（スクリプトプロパティ NOTIFIED_IDS）。
 *   ラベルはスレッド単位でしか付けられず、ラベルで除外すると通知済みスレッドへの返信が届かなくなるため
 * - 投稿は Iza のボットトークンで chat.postMessage。将来 Iza がスレッド返信から元のメールを辿れるよう、
 *   メッセージのメタデータ（event_type: gmail_message）に Gmail のメッセージ ID を入れておく
 *
 * スクリプトプロパティ（プロジェクトの設定 → スクリプト プロパティ）:
 *   SLACK_BOT_TOKEN  必須。Iza のボットトークン（xoxb-...）。コードには書かない
 *   SLACK_CHANNEL_ID 任意。既定は #gmail-notify（DEFAULT_CHANNEL_ID）
 *   GMAIL_QUERY      任意。対象メールの Gmail 検索式。既定は DEFAULT_QUERY
 *   SNIPPET_LENGTH   任意。本文の冒頭を何文字まで載せるか。既定 200、0 なら載せない
 *   NOTIFIED_IDS     自動で管理する。通知済みのメッセージ ID と通知時刻（手で編集しない）
 */

const DEFAULT_CHANNEL_ID = 'C0CMV4J2ZHC'; // #gmail-notify
const DEFAULT_QUERY = 'in:inbox category:primary is:unread';
const DEFAULT_SNIPPET_LENGTH = 200;
const LABEL_NAME = 'notified';
const TRIGGER_MINUTES = 5;
// 検索する期間。トリガーが止まっていた間のメールも拾えるよう、間隔よりかなり長めにとる
const LOOKBACK_DAYS = 2;
// 通知済み ID を覚えておく日数（LOOKBACK_DAYS より長くする）
const KEEP_DAYS = 4;
// 1 回の実行で通知する上限。残りは次の実行に回す（GAS の実行時間・Slack のレート制限対策）
const MAX_PER_RUN = 20;
const SLACK_API = 'https://slack.com/api/';

/** トリガーから呼ばれる本体。 */
function checkNewMail() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(0)) return; // 前の実行がまだ終わっていなければ何もしない
  try {
    const config = loadConfig_();
    const notified = loadNotified_();
    const label = GmailApp.getUserLabelByName(LABEL_NAME) || GmailApp.createLabel(LABEL_NAME);

    const messages = findNewMessages_(config.query, notified).slice(0, MAX_PER_RUN);
    for (const { message, thread } of messages) {
      postToSlack_(config, message);
      // 投稿できたものだけ記録する。途中で失敗したら、残りは次の実行で再送する
      notified[message.getId()] = nowSec_();
      saveNotified_(notified);
      thread.addLabel(label);
    }
  } finally {
    lock.releaseLock();
  }
}

/** 初回に 1 度だけ手で実行する：設定の確認・ラベルとトリガーの作成・既存の未読メールを通知済み扱いにする。 */
function setup() {
  const config = loadConfig_(); // SLACK_BOT_TOKEN がなければここで止める
  if (!GmailApp.getUserLabelByName(LABEL_NAME)) GmailApp.createLabel(LABEL_NAME);

  // いま溜まっている未読を一気に流さないよう、通知せずに記録だけする
  const notified = loadNotified_();
  const existing = findNewMessages_(config.query, notified);
  existing.forEach(({ message }) => (notified[message.getId()] = nowSec_()));
  saveNotified_(notified);

  const exists = ScriptApp.getProjectTriggers().some((t) => t.getHandlerFunction() === 'checkNewMail');
  if (!exists) {
    ScriptApp.newTrigger('checkNewMail').timeBased().everyMinutes(TRIGGER_MINUTES).create();
  }
  console.log(`セットアップ完了: 既存の未読 ${existing.length} 件を通知済みにしました。トリガー: ${exists ? '既存' : '作成'}`);
}

/** 通知を止める：checkNewMail のトリガーを削除する。 */
function teardown() {
  ScriptApp.getProjectTriggers()
    .filter((t) => t.getHandlerFunction() === 'checkNewMail')
    .forEach((t) => ScriptApp.deleteTrigger(t));
  console.log('トリガーを削除しました');
}

/** 疎通確認：チャンネルにテスト投稿する（Iza の招待・chat:write の確認用）。 */
function testPost() {
  const config = loadConfig_();
  slackCall_(config.token, 'chat.postMessage', {
    channel: config.channel,
    text: 'Gmail 通知のテスト投稿です。',
  });
  console.log('投稿しました');
}

// ---------- Gmail ----------

/** 未通知の対象メッセージを古い順に返す。 */
function findNewMessages_(query, notified) {
  const since = new Date(Date.now() - LOOKBACK_DAYS * 24 * 60 * 60 * 1000);
  const threads = GmailApp.search(`${query} newer_than:${LOOKBACK_DAYS}d`, 0, 100);
  const found = [];
  for (const thread of threads) {
    for (const message of thread.getMessages()) {
      if (!message.isUnread() || message.isInTrash() || message.isInChats()) continue;
      if (message.getDate() < since || notified[message.getId()]) continue;
      found.push({ message, thread });
    }
  }
  return found.sort((a, b) => a.message.getDate() - b.message.getDate());
}

/** 本文の冒頭。改行・連続する空白は 1 つの空白にまとめ、length 文字（コードポイント単位）で切る。 */
function snippet_(message, length) {
  if (length <= 0) return '';
  const text = message.getPlainBody().slice(0, length * 4).replace(/\s+/g, ' ').trim();
  const chars = Array.from(text);
  return chars.length > length ? chars.slice(0, length).join('') + '…' : text;
}

/** "Name <addr>" を { name, address } に分ける。 */
function parseFrom_(from) {
  const match = from.match(/^\s*"?(.*?)"?\s*<([^>]+)>\s*$/);
  if (!match) return { name: '', address: from.trim() };
  return { name: match[1].trim(), address: match[2].trim() };
}

// ---------- Slack ----------

function postToSlack_(config, message) {
  const subject = message.getSubject() || '(件名なし)';
  const from = parseFrom_(message.getFrom());
  const sender = from.name ? `${from.name} <${from.address}>` : from.address;
  const url = `https://mail.google.com/mail/u/0/#all/${message.getId()}`;
  const body = snippet_(message, config.snippetLength);

  let text = `*<${url}|${escape_(subject)}>*\n${escape_(sender)}`;
  if (body) text += `\n>${escape_(body)}`;

  slackCall_(config.token, 'chat.postMessage', {
    channel: config.channel,
    text: escape_(`新着メール: ${subject}（${sender}）`), // 通知・検索用のプレーンテキスト
    blocks: [{ type: 'section', text: { type: 'mrkdwn', text } }],
    unfurl_links: false,
    unfurl_media: false,
    // Iza がこの投稿を処理するとき（例：スレッドで「ToDoにして」）に元のメールを特定するための情報
    metadata: {
      event_type: 'gmail_message',
      event_payload: {
        message_id: message.getId(),
        thread_id: message.getThread().getId(),
        from_address: from.address,
        subject: subject,
      },
    },
  });
}

function slackCall_(token, method, payload) {
  const res = UrlFetchApp.fetch(SLACK_API + method, {
    method: 'post',
    contentType: 'application/json; charset=utf-8',
    headers: { Authorization: `Bearer ${token}` },
    payload: JSON.stringify(payload),
    muteHttpExceptions: true,
  });
  const body = JSON.parse(res.getContentText() || '{}');
  if (res.getResponseCode() !== 200 || !body.ok) {
    // not_in_channel なら /invite @Iza、missing_scope なら chat:write を確認する
    throw new Error(`Slack ${method} failed: ${res.getResponseCode()} ${body.error || res.getContentText()}`);
  }
  return body;
}

/** Slack の mrkdwn で特別な意味を持つ文字をエスケープする。 */
function escape_(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

// ---------- 設定・状態 ----------

function loadConfig_() {
  const props = PropertiesService.getScriptProperties();
  const token = props.getProperty('SLACK_BOT_TOKEN');
  if (!token) throw new Error('スクリプトプロパティ SLACK_BOT_TOKEN が設定されていません');
  const length = Number(props.getProperty('SNIPPET_LENGTH') ?? DEFAULT_SNIPPET_LENGTH);
  return {
    token,
    channel: props.getProperty('SLACK_CHANNEL_ID') || DEFAULT_CHANNEL_ID,
    query: props.getProperty('GMAIL_QUERY') || DEFAULT_QUERY,
    snippetLength: Number.isFinite(length) ? length : DEFAULT_SNIPPET_LENGTH,
  };
}

function loadNotified_() {
  const raw = PropertiesService.getScriptProperties().getProperty('NOTIFIED_IDS');
  return raw ? JSON.parse(raw) : {};
}

/** 古い ID を捨ててから保存する（プロパティ 1 つあたり 9KB の上限があるため）。 */
function saveNotified_(notified) {
  const cutoff = nowSec_() - KEEP_DAYS * 24 * 60 * 60;
  const kept = {};
  Object.keys(notified)
    .filter((id) => notified[id] >= cutoff)
    .sort((a, b) => notified[b] - notified[a])
    .slice(0, 250) // 1 件あたり約 30 バイト。250 件で 8KB 弱
    .forEach((id) => (kept[id] = notified[id]));
  PropertiesService.getScriptProperties().setProperty('NOTIFIED_IDS', JSON.stringify(kept));
}

function nowSec_() {
  return Math.floor(Date.now() / 1000);
}
