# muse-gadget-subscribe-relay

[![CI](https://github.com/chottokun/muse-gadget-subscribe-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/chottokun/muse-gadget-subscribe-relay/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

[English](README.md) | [日本語](README.ja.md)

既存の musegadget デーモンプロセス内での常時チャット購読、ローカル
エージェントを起こすファイルシステムウォッチャー、そしてチャットへの
返信中継です。

## 前提要件

このリポジトリは **単体では動作しません**。次が必要です:
- **[Muse Gadget SDK (Linux)](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)** —
  `musegadget` デバイスデーモンをインストール・ペアリングし、
  `systemd` サービス（`musegadget.service`）として稼働させていること。
- **Linux**、**Python**（CI は 3.11–3.13 で検証）、初回ペアリング用の
  **Bluetooth LE**。
- <https://gadgets.muse.ai> から [SDK 利用規約](https://gadgets.muse.ai/sdk-terms)
  に基づいて取得した **SDK トークン**。

アーキテクチャ、イベントモデルの限界、セキュリティ運用、SDK バージョン
依存性の詳細は [docs/sdk-deep-dive.ja.md](docs/sdk-deep-dive.ja.md) を
参照してください。

## これは何か

購読は既存デバイスデーモンと同じプロセス／同じセッションで動きます。
新規認証も認証情報の複製もありません。設定したセッションIDについて
確定発言（`delta.message_done` / `message.assistant`、commentary 除外）
だけを SQLite に記録し、`message_id` で重複排除します。購読自体から
自動実行・自動返信はしません。

```
Muse chat --subscribe--> musegadget_subscribe.py --SQLite--> data/subscribe.db
                                                              | inotify (親ディレクトリ)
                                                              v
                                                         watcher.py
                                                              | export queue (起床セッションのみ)
                                                              v
agent cron --> hermes/subscribe_wake_check.py (静的ゲート) --> agent
agent reply --(cron output / Discord)--> reply relay --> chat (マーカー付き)
```

- 検知: DB の親ディレクトリへの inotify（100ms デバウンス）＋起動時
  照合＋60秒安全網照合。inotify は起床ヒントに徹し、DB への確認
  クエリが正本です。
- 重複排除: `message_id` 台帳（watcher）、filename+sha256 台帳
  （返信中継）、at-most-once の起床消費（静的ゲート）。自動再送は
  しません。送信成否不明は不明のまま記録します。
- 鮮度ガード（600秒）と初回 seed でバックフィル起床を防ぎます。
- ループ防止: 中継文は中継マーカーで始まり、watcher はマーカー開始
  文を除外します。マーカーは watcher・返信中継・ポーリング中継で
  一致させてください。

## ファイル

| ファイル | 役割 |
|---|---|
| `musegadget_subscribe.py` | 購読デーモン（`install.sh` でデプロイコピー） |
| `watcher.py` | inotify ウォッチャー → キュー / export キュー |
| `reply_relay_watcher.py` | イベント駆動の返信中継（エージェント出力 → チャット） |
| `relay/agent_reply_relay.py` | ポーリング中継の安全網（Discord チャンネル → JSON） |
| `hermes/subscribe_wake_check.py` | エージェント cron 用の静的起床ゲート例 |
| `systemd/*.service` | user unit 例（設置前にパス／ID を調整） |
| `install.sh`, `rollback.sh`, `restart-subscribe.sh` | デーモンのデプロイ／ロールバック（sudo、所有者実行） |
| `config.example.json` | 購読セッションIDのテンプレート |
| `local_config.example.json` | ローカル中継設定のテンプレート |
| `tools/check_public.py` | 公開安全チェック（CI でも実行） |
| `test_subscribe.py`, `test_watcher.py` | 合成テスト |

Git に入れないもの: `config.json`（セッションID）、
`local_config.json`、`data/`（DB・キュー・台帳・state）、バックアップ、
認証情報。`.gitignore` を参照してください。

## 設定

- `config.json`: `{"session_ids": [...]}` — 購読するチャット。
- `local_config.json`（gitignore 対象、`local_config.example.json` 参照）:
  `marker`、`target_session_id`、`agent_cron_output_dir`。
- 環境変数による上書き: `MUSEGADGET_SUBSCRIBE_CONFIG`、
  `MUSEGADGET_SUBSCRIBE_DIR`、`MUSEGADGET_RUN_AS`（デーモン）。
  `RELAY_MARKER`、`TARGET_SESSION_ID`、`AGENT_CRON_OUTPUT_DIR`（中継）。
  `SUBSCRIBE_EXPORT_DIR`（起床ゲート）。`DISCORD_CHANNEL_ID`、
  `DISCORD_AUTHOR_ID`、`RELAY_STATE`、`DISCORD_API_SCRIPT`、
  `RELAY_EXCLUDE`（ポーリング中継）。

## デプロイ／ロールバック

- 購読デーモン: `sudo ./install.sh`（unit をバックアップし、コードを
  root 所有ディレクトリへコピーし、設定／データ／実行ユーザーを明示
  した drop-in `ExecStart` を入れて再起動）。ロールバック:
  `sudo ./rollback.sh`（drop-in 削除＋再起動）。設定変更後の再起動:
  `sudo ./restart-subscribe.sh`。
- ウォッチャー: unit 例を `~/.config/systemd/user/` に置き、パス／ID を
  調整して `systemctl --user enable --now <unit>`。
- 認証／ペアリングは既存デーモンだけが所有します。同じ認証ストアに
  対して2つ目のプロセスを決して動かさないでください。リフレッシュ
  トークンは使い捨てで、ストアの複製はペアリングを失効させます。

## 参考／設計背景

設計参考:
- [Meta Muse 双方向アーキテクチャ（nuits_jp、Zenn）](https://zenn.dev/nuits_jp/articles/2026-12-29-meta-muse-bidirectional-architecture)

このリポジトリは、その双方向アーキテクチャを次の原則で実装しています。

### 1. 送信／購読の分離
入ってくる観測と出ていく配送は別の経路です。
- **購読（入力）:** `musegadget_subscribe.py` が設定した `session_ids`
  について `session.subscribe_chat(...)` ストリームを消費し、確定発言を
  SQLite（`data/subscribe.db`）に記録します。
- **送信（出力）:** `reply_relay_watcher.py` がエージェント cron の
  出力ディレクトリを監視し、`## Response` を取り出して、既存デーモンの
  Unix ドメインソケット（`/run/musegadget/musegadget.sock`）へ JSON 行
  （`{"message": ..., "session_id": ...}`）を送ります。
  `relay/agent_reply_relay.py` は Discord 返信向けの任意のポーリング
  安全網です。
- **ループ防止:** 中継した返信は設定した中継マーカー（既定
  `[agent-reply-relay]`）で始まります。`watcher.py` はそのマーカーで
  始まる発言を飛ばし、中継返信が入力側の起床キューを再発火させない
  ようにします。

### 2. 既存デーモンプロセス内での購読
`musegadget_subscribe.py` は `musegadget.service.Service` を継承し
（`SubscribeService`）、`session.run(stop)` と同じ `asyncio` イベント
ループの中で `_subscribe_loop` タスクを回しながら、ローカル Unix
ソケット（`service.serve_local(config.socket_path())`）も提供します。
- **新規認証なし／認証所有の一本化:** `install.sh` が
  `musegadget.service` に systemd drop-in を設定し、ID・ペアリング・
  認証ストアに触るデーモンプロセスは常に1つだけです。リフレッシュ
  トークンは使い捨てなので、同じ認証情報で別プロセスを購読させると
  ペアリング失効の危険があります。

### 3. inotify は起床ヒント＋確認クエリ＋60秒安全網
`watcher.py` はファイルシステム通知を正本ではなくヒントとして扱います。
- **起床ヒント:** `subscribe.db` の親ディレクトリを監視します
  （`IN_MODIFY | IN_CREATE | IN_MOVED_TO`、SQLite WAL の兄弟ファイルも
  対象）。`libc` inotify、100ms デバウンス、イベント排出付き。
- **確認クエリ:** 起床のたびに `reconcile()` が `subscribe.db` を
  読み取り専用（`file:...?mode=ro`、`busy_timeout=2000`）で開き、
  `captured_at >= now - freshness`（既定600秒）の行を問い合わせます。
  設定 `session_ids`、`source == "live"`、未見 `message_id`、ループ
  防止マーカーで絞ります。
- **安全網:** `reconcile()` は起動直後と、照合なしで60秒経過する
  たびに走り、取りこぼしたファイルシステムイベントで配送が止まらない
  ようにします。
- `reply_relay_watcher.py` もエージェント cron 出力ディレクトリで同じ
  形を使います（inotify、300ms デバウンス、起動時照合、30秒安全網）。

### 4. 台帳分離・重複排除・at-most-once
各段階が自分の永続台帳を持ち、段階同士を疎結合に保ち、重複イベントが
連鎖しないようにします。
- **購読ストア（`data/subscribe.db`）:** SQLite `WAL` +
  `synchronous=FULL`、`message_id PRIMARY KEY` と `INSERT OR IGNORE`、
  atomic な `data/state.json` カウンタ。
- **watcher 台帳（`data/watcher_ledger.json`）:** 既見 `message_id` を
  最大5,000件 atomic に保存（mode `0600`）。受理した発言は `fsync`
  付きで `data/watcher_queue.jsonl`（と任意の `--export-queue`、
  `--wake-session` で絞り込み）へ追記します。
- **起床ゲート台帳（`wake_consumed.txt`）:**
  `hermes/subscribe_wake_check.py` は未消費分と `{"wakeAgent": bool}`
  だけを出力し、消費は `--mark <message_id>` で明示記録して
  at-most-once の起床にします。
- **返信中継台帳（`data/reply_relay_ledger.json`、
  `data/reply_relay_hashes.json`）:** 出力ファイル名と返信 SHA-256
  ハッシュ（直近500件）で重複排除。初回は既存ファイルを seed して
  バックフィルせず、600秒鮮度ガードで古いファイルを飛ばし、送信失敗は
  最大3回まで再試行してから `failed` とし、成否不明は自動再送しません。
- **ポーリング中継台帳（`relay-state.json`）:**
  `relay/agent_reply_relay.py` は `check`・`commit`・
  `seed-except-latest` を分け、呼び出し側が中継済みIDを明示コミット
  します。

### 5. 自動実行なし
どの段階も、入ってきたチャットから直接コマンド実行や返信生成をしません。
- `musegadget_subscribe.py` は確定した assistant イベント
  （`delta.message_done` / `message.assistant`、commentary 除外）を
  SQLite に記録するだけです。実行・返信・通知はしません。
- `watcher.py` は新鮮で重複排除済み・中継でない記録をキューに書く
  だけです。
- `hermes/subscribe_wake_check.py` は保留分と `wakeAgent` 状態を報告
  するだけの静的ゲートで、副作用を起こしません。

## テスト

```
python3 test_subscribe.py
python3 test_watcher.py
python3 tools/check_public.py
./watcher.py --once --dry-run
```

CI（GitHub Actions）は push / pull request ごとに Python 3.11–3.13 で
構文チェック、合成テスト、シェルスクリプトの `bash -n`、公開安全
チェックを実行します。

## ライセンス

**Apache License, Version 2.0** の下で公開されています（[LICENSE](LICENSE) を
参照）。上流の [Muse Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
と同じ Apache-2.0 に揃えることで再利用時の互換性を保ち、コントリビュータ・
利用者双方への明示的な特許許諾（patent grant）を含めています。
