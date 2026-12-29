# Muse Gadget SDK ディープダイブ (Linux)

[English](sdk-deep-dive.md) | [日本語](sdk-deep-dive.ja.md)

このドキュメントは、本リポジトリが
[Muse Gadget SDK (Linux)](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
をどのように利用して、常時チャット購読・ファイルシステム駆動のトリガー制御・
マーカー付き返信中継を実現しているかを技術的に掘り下げた解説です。

> **根拠の表記:** 記述の出所を次のように区別しています。
> - **[SDK公式／上流]** — 上流の Muse Gadget SDK、公式ポータル／規約、または
>   参考設計記事に記載されている仕様。
> - **[本リポジトリ観測]** — 本リポジトリの実装コード
>   （`musegadget_subscribe.py`, `watcher.py`, `reply_relay_watcher.py`,
>   `hermes/subscribe_wake_check.py`, `relay/agent_reply_relay.py`,
>   `install.sh`, `rollback.sh`）から直接確認できる挙動。

---

## 公式リンク・参考資料

- **Muse Gadget SDK (Linux):** <https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux>
- **SDK トークン／ポータル:** <https://gadgets.muse.ai>
- **SDK 利用規約:** <https://gadgets.muse.ai/sdk-terms>
- **設計参考記事:** [Meta Muse 双方向アーキテクチャ（nuits_jp、Zenn）](https://zenn.dev/nuits_jp/articles/2026-12-29-meta-muse-bidirectional-architecture)

---

## 1. 前提要件（単体では動作しない）

- **[SDK公式／上流]** Muse Gadget SDK (Linux) は、Linux ホストを Muse VM と
  ペアリングするデバイスデーモン `musegadget` を提供します。初回ペアリングには
  **Bluetooth LE (BLE)** と、<https://gadgets.muse.ai> から
  [SDK 利用規約](https://gadgets.muse.ai/sdk-terms) に同意して取得する
  **SDK トークン** が必要です。
- **[本リポジトリ観測]** 本リポジトリは **単体では動作しません**。独自に認証・
  ペアリング・Muse VM へのセッション確立は行わず、次を前提としています。
  - **Linux** ホストと **Python**（CI では Python 3.11–3.13 で構文チェック・
    合成テストを実施、README バッジは 3.12 を表示）。
  - 初回ペアリング用の **Bluetooth LE**。
  - インストール済み・ペアリング済みで `systemd` サービス
    （`musegadget.service`）として稼働する上流 `musegadget` デーモン
    （`install.sh` では `/opt/musegadget/venv/bin/python` を想定）。
  - `watcher.py` と `reply_relay_watcher.py` を動かすための `systemd` user unit
    （任意、`systemd/` 配下に例あり）。

---

## 2. アーキテクチャ全体像

- **[SDK公式／上流]** Linux デーモンは Muse VM に対して **単一の外向き暗号化
  Noise セッション** を張り、その上で **多重化ストリーム** を運びます。
- **[SDK公式／上流]** この多重化トランスポート上で、SDK は次の Link HTTP
  エンドポイントを利用します。
  - **Control** 系（セッション／デバイスの制御・ライフサイクル）
  - **`/chat/stream`** — 送信（アウトバウンド発言／ストリーミングターン）
  - **`/chat/subscribe`** — 購読（インバウンド NDJSON イベントストリーム）
- **[本リポジトリ観測]** 本リポジトリは **送信／購読の分離** を徹底しています。
  - **購読（入力）:** `musegadget_subscribe.py` が既存デーモンプロセス内で
    `session.subscribe_chat(session_id, opened=...)` を消費し、確定した
    assistant 発言を SQLite（`data/subscribe.db`）へ記録します。
  - **送信（出力）:** `reply_relay_watcher.py` は `subscribe_chat` を呼ばず、
    デーモンのローカル Unix ドメインソケット（`/run/musegadget/musegadget.sock`）
    に JSON 行（`{"message": ..., "session_id": ...}`）を送ります。
  - **任意のポーリング安全網:** `relay/agent_reply_relay.py` は Discord
    チャンネルの返信を中継するためのポーリング補助（`check` / `commit` /
    `seed-except-latest`）を提供します。

```text
                       ┌────────────────────── Muse VM ──────────────────────┐
                       │   Control   |   /chat/stream   |   /chat/subscribe  │
                       └──────────────────────────▲──────────────────────────┘
                                                  │
                                単一の外向き暗号化 Noise セッション
                                       （多重化ストリーム）
                                                  │
┌─────────────────────────────────────────────────▼──────────────────────────────────┐
│ musegadget.service（単一プロセス・単一認証ストア）                                 │
│   musegadget_subscribe.py (SubscribeService が musegadget.service.Service を継承)  │
│     • session.run(stop)                                                            │
│     • _subscribe_loop(session, sid, store, run_task)  [最大8セッション]            │
│     • service.serve_local(config.socket_path())  ──► /run/musegadget/musegadget.sock
└───────────────┬────────────────────────────────────────────────▲───────────────────┘
                │ SQLite WAL (synchronous=FULL)                  │ JSON 行送信
                ▼                                                │ (マーカー先頭)
        data/subscribe.db                                reply_relay_watcher.py
                │ inotify (親ディレクトリ, 100ms デバウンス)     ▲
                │ + 起動時 & 60秒安全網照合                      │ inotify (300ms) + 30秒
                ▼                                                │
           watcher.py                                   agent cron 出力ディレクトリ
                │ export キュー (トリガー対象セッションのみ)             ▲
                ▼                                                │
  hermes/subscribe_wake_check.py ──► ローカルエージェント ───────┘
         （静的ゲート、at-most-once）
```

---

## 3. なぜ既存デーモンプロセス内で購読するのか

### プロセス内拡張の仕組み
- **[本リポジトリ観測]** `musegadget_subscribe.py` の `make_service_class()`
  は `musegadget.service.Service` を継承した `SubscribeService` を定義し、
  `async def serve(self, session, vm, stop)` をオーバーライドします。
  - `session_ids` が未設定ならそのまま `await session.run(stop)` を実行します。
  - 設定がある場合は `run_task = asyncio.ensure_future(session.run(stop))` を
    起動し、設定された各セッション ID ごとに
    `_subscribe_loop(session, sid, store, run_task)` タスクを **同一の
    `asyncio` イベントループ** 上で走らせます。
  - `run_task` 終了時は全購読タスクをキャンセル・回収し、
    `store.write_state({"stopped": True})` を書き出します。
- **[本リポジトリ観測]** `main()` では `identity.load_or_create()`、
  `Executor(account, commands.load(config.commands_dir()))`、任意の
  `config.sdk_token()` を読み込み、`await service.serve_local(config.socket_path())`
  でローカル Unix ソケットを開き、`SIGTERM` / `SIGINT` を `service.stop` に
  登録したうえで `await service.run()` します。これにより、外向きソケット送信と
  内向き購読が同じデーモンインスタンスに同居します。

### 認証情報の所有を単一プロセスに限定する理由
- **[SDK公式／上流]** Muse Gadget のペアリングで使われるリフレッシュトークンは
  **使い捨て（single-use）** です。
- **[本リポジトリ観測]** 認証ストアを複製したり、同じ認証情報に対して2つ目の
  プロセスを起動したりすると、リフレッシュトークンの消費が食い違って
  **ペアリング失効の危険** があります。そのため本リポジトリでは別プロセスの
  購読器を動かしません。`install.sh` は `musegadget.service` に systemd
  drop-in を入れて `ExecStart` を差し替え、デバイス ID・ペアリング状態・
  認証ストアを触るプロセスを常に1つに保ちます。

---

## 4. イベントモデルとストリームの限界

### フィルタ・抽出・重複排除
- **[本リポジトリ観測]** `musegadget_subscribe.py` の `extract_message(event)`
  は次の条件で厳格に抽出します。
  - `event.get("type") == "event"` であること。
  - `event.get("event")` が `("delta.message_done", "message.assistant")` の
    いずれかであること。途中経過（`delta.text_append`）や状態通知
    （`agent.status`）は除外されます。
  - `payload.get("kind") == "commentary"` または
    `payload.get("channel") == "commentary"` の commentary ターンは除外。
  - `message_id` は `payload.message_id`、`event.message_id`、`payload.id` の
    順に探し、空でない文字列かつ 512 文字以内を要求します。
  - 本文は `payload.text`、`payload.display_text`、`payload.content` の順に
    非空文字列を取得します。
  - **フォールバック抽出:** 上記で本文が得られない場合、
    `musegadget.muse_turn.transcript_text` を動的 import し、
    `transcript_text(payload.get("transcript"), message_id)` →
    `transcript_text(payload, message_id)` の順で試します。例外時は空文字に
    フォールバックします。
  - 保存テキストは `65536` 文字で切り詰めます（`text[:65536]`）。
- **[本リポジトリ観測]** セッション制限と重複排除:
  - `load_session_ids()` は `r"[A-Za-z0-9-]{1,64}\Z"` で検証し、最大
    **8セッション**（`[:8]`）に制限します。
  - `_subscribe_loop` 内でも、イベントに非空の `session_id` が含まれ、それが
    購読対象と一致しない場合は破棄します。
  - 重複排除は SQLite 側の `message_id TEXT PRIMARY KEY` と
    `INSERT OR IGNORE` で担保します。

### 再接続バックオフ
- **[本リポジトリ観測]** 各セッションの `_subscribe_loop` は
  `not run_task.done()` の間ループします。
  - 毎回新しい `opened = asyncio.Event()` を
    `session.subscribe_chat(session_id, opened=opened)` に渡します。
  - ストリームが正常終了（`stream ended`）した場合、または
    `asyncio.CancelledError` 以外の例外が発生した場合、警告ログを出して
    **5秒** から始まり **倍増して最大60秒**（`min(delay * 2, 60.0)`）の
    バックオフで再試行します。
  - なお現行実装ではメッセージ受信時に `delay` をリセットしないため、繰り返し
    切断した後はデーモン再起動まで 60秒間隔のままになります。

### 限界（履歴／カーソル／リプレイ API は無い）
- **[本リポジトリ観測]** **このコードから利用できる履歴取得・カーソル・リプレイ
  保証はありません。** `musegadget_subscribe.py` が受け取るのは
  `session.subscribe_chat(session_id, opened=opened)` が返すライブイベント
  だけです。
- **[本リポジトリ観測]** そのため、**切断中の取りこぼし（ギャップ）は購読
  だけでは証明もバックフィルもできません。** 本リポジトリには履歴 API は
  存在せず、存在するとも主張しません。下流の 600秒鮮度ガード・初回 seed・
  分離台帳は「取りこぼしの復元」ではなく「意図しないバックフィルによる誤起動の防止」
  のための仕組みです。

---

## 5. 下流パイプライン

### 永続ストア（`musegadget_subscribe.py`）
- **[本リポジトリ観測]** SQLite（`data/subscribe.db`）の設定:
  - `PRAGMA journal_mode=WAL`
  - `PRAGMA synchronous=FULL`
  - スキーマ: `messages(message_id TEXT PRIMARY KEY, session_id TEXT, text TEXT, captured_at REAL, source TEXT)`
  - ライブイベントは `source="live"` で記録します。
- **[本リポジトリ観測]** カウンタ（`captured`, `duplicates`, `updated_at`、
  および任意の `session_ids` / `stopped`）は `state.json.tmp` → `os.replace`
  で `data/state.json` へ atomic に書き出します。

### トリガー検知（`watcher.py`）
- **[本リポジトリ観測]** `watcher.py` はファイルシステム通知を正本ではなく
  **検知トリガー** として扱います。
  - `libc` の `inotify`（`inotify_init1(O_NONBLOCK)`）で `subscribe.db` の
    **親ディレクトリ** を監視（`IN_MODIFY | IN_CREATE | IN_MOVED_TO`、SQLite WAL
    の兄弟ファイルもカバー）。
  - 通知は **100ms デバウンス** し、溜まったイベントを排出します。
  - **確認クエリ（`reconcile()`）:** `subscribe.db` を読み取り専用
    （`file:...?mode=ro`, `uri=True`, `busy_timeout=2000`）で開き、
    `captured_at >= now - freshness`（既定 **600秒**）の行を照合します。
  - 起動直後に照合し、60秒間照合が無ければ **60秒安全網** として再照合します。
- **[本リポジトリ観測]** フィルタと台帳:
  - 設定 `session_ids`、`source == "live"`、未見 `message_id` に絞り、
    `lstrip()` が中継マーカー（既定 `[agent-reply-relay]`）で始まるテキストは
    ループ防止のため除外します。
  - 既見 `message_id` は直近 **5,000件** を `data/watcher_ledger.json`（mode
    `0600`）へ atomic に保存します。
  - 受理した行は `flush()` + `os.fsync()` 付きで `data/watcher_queue.jsonl`
    （mode `0600`）へ追記し、任意で `--export-queue`（`--wake-session` で
    絞り込み）にも追記します。

### at-most-once 実行判定ゲート（`hermes/subscribe_wake_check.py`）
- **[本リポジトリ観測]** `queue.jsonl` の未消費レコードと
  `{"wakeAgent": bool}` を出力します。消費済み記録は `--mark <message_id>` で
  `wake_consumed.txt` へ明示追記し、1メッセージあたりの実行を at-most-once に
  します。

### 返信中継（`reply_relay_watcher.py` / `relay/agent_reply_relay.py`）
- **[本リポジトリ観測]** `reply_relay_watcher.py` はエージェント cron の出力
  ディレクトリを `inotify`（300ms デバウンス）＋起動時照合＋ **30秒安全網**
  で監視します。
  - `^## Response` 以降を抽出（`wakeAgent=false`、空文、`[SILENT]` はスキップ）。
  - 初回起動時は既存 `*.md` を seed（バックフィルしない）、鮮度ガード 600秒。
  - ファイル名（`data/reply_relay_ledger.json`）と本文 SHA-256
    （`data/reply_relay_hashes.json`、直近500件）で重複排除します。
  - `/run/musegadget/musegadget.sock` に **JSON 行**
    （`{"message": ..., "session_id": ...}`）をタイムアウト 90秒で送信します。
  - **ループ防止マーカー:** 中継メッセージは設定した `marker`（既定
    `[agent-reply-relay]`）で始めます。`watcher.py`・`reply_relay_watcher.py`・
    `relay/agent_reply_relay.py` の3か所で一致させてください。
  - 送信失敗（成否不明となり得るソケット例外を含む）は最大 **3回**
    再試行し、その後 `failed` として記録します。
- **[本リポジトリ観測]** `relay/agent_reply_relay.py` は Discord チャンネル
  返信向けの任意のポーリング安全網で、`check` / `commit` / `seed-except-latest`
  を分離しています。

### 自動実行なし
- **[本リポジトリ観測]** どの段階も、入ってきたチャットから直接コマンド実行や
  自動返信はしません。`musegadget_subscribe.py` は保存のみ、`watcher.py` は
  キュー投入のみ、`hermes/subscribe_wake_check.py` は静的ゲートです。

---

## 6. セキュリティと運用

- **root デーモン + `MUSEGADGET_RUN_AS` [本リポジトリ観測]:**
  `musegadget.service` が `root`（`os.geteuid() == 0`）で起動する場合、
  `musegadget_subscribe.py` は `MUSEGADGET_RUN_AS`（`install.sh` では
  `${SUDO_USER:-}`）を必須とし、`Account.lookup(run_as)` で SDK `Executor` の
  実行アカウントを決定します。
- **データディレクトリの所有権と権限 [本リポジトリ観測]:** `Store` に
  `owner` が渡されると `data_dir` と `subscribe.db` をそのユーザー所有に
  `chown` し、`subscribe.db` を mode `0600` にします。watcher / relay の台帳・
  キューも mode `0600` で書き出し、user unit 例では `UMask=0077` を設定して
  います。
- **設定の gitignore [本リポジトリ観測]:** `config.json`、`local_config.json`、
  `data/`、バックアップ（`backup-*/`, `*.bak*`）、鍵・トークン類は
  `.gitignore` 対象です。CI では `tools/check_public.py` がホームパス・UUID・
  長い数値 ID を検査します。
- **drop-in `ExecStart` とロールバック [本リポジトリ観測]:**
  - `sudo ./install.sh` は既存の `musegadget.service` と drop-in 一覧を
    `backup-<ts>/` に退避し、`musegadget_subscribe.py` を
    `/opt/musegadget/subscribe/`（mode `0644`）へコピーし、
    `/etc/systemd/system/musegadget.service.d/subscribe.conf` を作って
    `MUSEGADGET_SUBSCRIBE_CONFIG`・`MUSEGADGET_SUBSCRIBE_DIR`・
    `MUSEGADGET_RUN_AS` を指定した `ExecStart` に差し替え、再起動します。
  - `sudo ./rollback.sh` は `subscribe.conf` を削除し、
    `systemctl daemon-reload` と `musegadget.service` の再起動を行います。
- **トークン・利用規約・信頼境界 [SDK公式／上流]:**
  - SDK トークンは <https://gadgets.muse.ai> から取得し、
    <https://gadgets.muse.ai/sdk-terms> の規約に従います。
  - **コミュニティデバイスの注意:** コミュニティ／カスタムの SDK 連携には
    メーカーによる検証保証はありません。
  - **権限範囲:** Muse VM およびデーモンの Executor は、インストール／実行
    アカウント（root 起動時は `MUSEGADGET_RUN_AS`）のアクセス権を持ちます。

---

## 7. バージョン依存性とテスト

- **[SDK公式／上流] / [本リポジトリ観測]** Muse Gadget SDK はまだ若い
  プロジェクトであり、本リポジトリは次の **内部 API** に依存しています。
  - `musegadget.service.Service` および `serve(self, session, vm, stop)` の
    シグネチャ
  - `session.subscribe_chat(session_id, opened=...)`
  - `musegadget.muse_turn.transcript_text`
  - `musegadget.commands`, `musegadget.config`, `musegadget.identity`,
    `musegadget.executor`（`Account`, `Executor`）
  - `service.serve_local(config.socket_path())` と Unix ソケットの JSON 行
    プロトコル
- **運用の推奨:** 可能であれば SDK のバージョンを固定（pin）し、アップグレード
  時はこれらの import・シグネチャ・イベント payload 構造を再確認してください。
- **[本リポジトリ観測] 合成テスト:** `test_subscribe.py` と `test_watcher.py`
  は一時的な SQLite DB と合成イベント辞書を使う **合成ユニットテスト** です。
  実環境の `musegadget` デーモン、BLE ペアリング、Noise トランスポート、
  実際の `session.subscribe_chat` 応答は検証していません。
