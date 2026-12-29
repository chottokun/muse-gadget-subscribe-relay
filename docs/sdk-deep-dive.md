# Muse Gadget SDK Deep Dive (Linux)

[English](sdk-deep-dive.md) | [日本語](sdk-deep-dive.ja.md)

This document is a technical deep dive into how this repository uses the
[Muse Gadget SDK (Linux)](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
to provide always-on chat subscription, filesystem-driven wake handling, and
marker-guarded reply relay.

> **Epistemic convention:** Statements are labeled to distinguish their source:
> - **[SDK-doc / upstream]** — Documented in the upstream Muse Gadget SDK, its
>   official portal/terms, or the referenced architecture article.
> - **[Repo-observed]** — Directly implemented or observed in this repository's
>   source files (`musegadget_subscribe.py`, `watcher.py`,
>   `reply_relay_watcher.py`, `hermes/subscribe_wake_check.py`,
>   `relay/agent_reply_relay.py`, `install.sh`, `rollback.sh`).

---

## Official Links & References

- **Muse Gadget SDK (Linux):** <https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux>
- **SDK Tokens / Portal:** <https://gadgets.muse.ai>
- **SDK Terms:** <https://gadgets.muse.ai/sdk-terms>
- **Design Reference Article:** [Meta Muse bidirectional architecture (nuits_jp, Zenn)](https://zenn.dev/nuits_jp/articles/2026-12-29-meta-muse-bidirectional-architecture)

---

## 1. Requirement: Not Standalone

- **[SDK-doc / upstream]** The Muse Gadget SDK (Linux) provides the
  `musegadget` device daemon that pairs a Linux host with a Muse VM. Initial
  pairing uses **Bluetooth LE (BLE)** and requires an **SDK token** obtained
  from <https://gadgets.muse.ai> under the [SDK terms](https://gadgets.muse.ai/sdk-terms).
- **[Repo-observed]** This repository is **not standalone**. It cannot
  authenticate, pair, or open a session to a Muse VM on its own. It assumes:
  - A **Linux** host with **Python** (CI tests syntax and synthetic tests on
    Python 3.11–3.13; the repo badge targets 3.12).
  - **Bluetooth LE** available during initial pairing with the Muse device
    daemon.
  - The upstream `musegadget` daemon already installed (expected at
    `/opt/musegadget/venv/bin/python` in `install.sh`), paired with an SDK
    token, and managed as a `systemd` service (`musegadget.service`).
  - Local `systemd` user units (optional, examples under `systemd/`) for
    running `watcher.py` and `reply_relay_watcher.py`.

---

## 2. Architecture Overview

- **[SDK-doc / upstream]** The Linux daemon maintains a **single outbound
  encrypted Noise session** to the Muse VM, carrying **multiplexed streams**
  over that connection.
- **[SDK-doc / upstream]** Over that multiplexed transport, the SDK speaks to
  Link HTTP endpoints for:
  - **Control** operations (session/device lifecycle and RPCs)
  - **`/chat/stream`** — outbound message send / streaming turns
  - **`/chat/subscribe`** — inbound NDJSON event stream subscription
- **[Repo-observed]** This repository intentionally preserves **send/subscribe
  separation**:
  - **Subscribe (inbound):** `musegadget_subscribe.py` consumes
    `session.subscribe_chat(session_id, opened=...)` inside the daemon process
    and appends confirmed assistant messages to SQLite (`data/subscribe.db`).
  - **Send (outbound):** `reply_relay_watcher.py` never calls
    `subscribe_chat`; it sends a JSON line
    (`{"message": ..., "session_id": ...}`) to the daemon's local Unix domain
    socket (`/run/musegadget/musegadget.sock`).
  - **Optional polling backstop:** `relay/agent_reply_relay.py` provides a
    polling helper (`check` / `commit` / `seed-except-latest`) for relaying
    Discord channel replies without coupling into the daemon internals.

```text
                       ┌────────────────────── Muse VM ──────────────────────┐
                       │   Control   |   /chat/stream   |   /chat/subscribe  │
                       └──────────────────────────▲──────────────────────────┘
                                                  │
                              Single outbound encrypted Noise session
                                    (multiplexed streams)
                                                  │
┌─────────────────────────────────────────────────▼──────────────────────────────────┐
│ musegadget.service (single process, single credential store)                       │
│   musegadget_subscribe.py (SubscribeService subclasses musegadget.service.Service) │
│     • session.run(stop)                                                            │
│     • _subscribe_loop(session, sid, store, run_task)  [up to 8 sessions]           │
│     • service.serve_local(config.socket_path())  ──► /run/musegadget/musegadget.sock
└───────────────┬────────────────────────────────────────────────▲───────────────────┘
                │ SQLite WAL (synchronous=FULL)                  │ JSON line send
                ▼                                                │ (marker-prefixed)
        data/subscribe.db                                reply_relay_watcher.py
                │ inotify (parent dir, 100ms debounce)           ▲
                │ + startup & 60s reconcile                      │ inotify (300ms) + 30s
                ▼                                                │
           watcher.py                                   agent cron output dir
                │ export queue (wake session only)               ▲
                ▼                                                │
  hermes/subscribe_wake_check.py ──► local agent ────────────────┘
         (static gate, at-most-once)
```

---

## 3. Why Subscribe Runs Inside the Existing Daemon Process

### In-process extension mechanism
- **[Repo-observed]** `musegadget_subscribe.py` defines `make_service_class()`
  which subclasses `musegadget.service.Service` (`SubscribeService`) and
  overrides `async def serve(self, session, vm, stop)`:
  - If no `session_ids` are configured, it falls back directly to
    `await session.run(stop)`.
  - Otherwise, it starts `run_task = asyncio.ensure_future(session.run(stop))`
    and spawns one `asyncio` task per configured session ID running
    `_subscribe_loop(session, sid, store, run_task)` in the **same event
    loop**.
  - When `run_task` exits, all subscription tasks are cancelled and gathered
    before `store.write_state({"stopped": True})` runs.
- **[Repo-observed]** `main()` loads identity (`identity.load_or_create()`),
  executor (`Executor(account, commands.load(config.commands_dir()))`), and
  optional `sdk_token` (`config.sdk_token()`), binds the local Unix socket via
  `await service.serve_local(config.socket_path())`, registers `SIGTERM` /
  `SIGINT` handlers calling `service.stop`, and awaits `service.run()`.
  This keeps outbound socket sending and inbound subscription in the exact same
  daemon instance.

### Single-process credential ownership
- **[SDK-doc / upstream]** Refresh tokens used by the Muse Gadget pairing are
  **single-use**.
- **[Repo-observed]** Because duplicating the credential store or launching a
  second process against the same credentials risks consuming a refresh token
  out of sync and **invalidating pairing**, this repository never runs a
  separate subscribing process. The `install.sh` script replaces `ExecStart` on
  `musegadget.service` via a systemd drop-in so only one process owns the
  device identity, pairing state, and credentials.

---

## 4. Event Model & Stream Limits

### Filtering, extraction, and deduplication
- **[Repo-observed]** `extract_message(event)` in `musegadget_subscribe.py`
  applies strict filtering:
  - Requires `event.get("type") == "event"`.
  - Accepts only `event.get("event")` in
    `("delta.message_done", "message.assistant")`. Intermediate streaming
    deltas (such as `delta.text_append`) and status events (`agent.status`) are
    ignored.
  - Excludes commentary turns where `payload.get("kind") == "commentary"` or
    `payload.get("channel") == "commentary"`.
  - Extracts `message_id` from `payload.message_id`, `event.message_id`, or
    `payload.id`. Requires a non-empty string with length `<= 512`.
  - Extracts text from `payload.text`, `payload.display_text`, or
    `payload.content`.
  - **Fallback extraction:** if none of those fields are non-empty strings, it
    dynamically imports `musegadget.muse_turn.transcript_text` and attempts
    `transcript_text(payload.get("transcript"), message_id)` and then
    `transcript_text(payload, message_id)`. Errors are caught and fall back to
    an empty string.
  - Truncates stored text to `65536` characters (`text[:65536]`).
- **[Repo-observed]** Session filtering and limits:
  - `load_session_ids()` validates each ID with `r"[A-Za-z0-9-]{1,64}\Z"` and
    caps the list at **8 sessions** (`[:8]`).
  - Inside `_subscribe_loop`, if an event carries a non-empty `session_id` that
    does not match the loop's subscribed `session_id`, it is dropped.
  - Deduplication is enforced at the SQLite layer using `message_id TEXT
    PRIMARY KEY` and `INSERT OR IGNORE`.

### Reconnect behavior
- **[Repo-observed]** Each per-session `_subscribe_loop` runs while
  `not run_task.done()`:
  - Passes a fresh `opened = asyncio.Event()` to
    `session.subscribe_chat(session_id, opened=opened)`.
  - If the async iterator finishes normally (`stream ended`), or raises any
    `Exception` other than `asyncio.CancelledError`, it logs a warning and
    retries after an exponential backoff starting at **5 seconds**, doubling on
    each failure up to a cap of **60 seconds** (`min(delay * 2, 60.0)`).
  - Note: in the current implementation, `delay` is not reset upon receiving a
    message, so after repeated reconnects it stays at the 60s ceiling until
    daemon restart.

### Documented / observed limits (no history API)
- **[Repo-observed]** **No history, cursor, or replay API is exposed to this
  code.** `musegadget_subscribe.py` only observes live events yielded by
  `session.subscribe_chat(session_id, opened=opened)`.
- **[Repo-observed]** Consequently, **gaps during disconnects cannot be proven
  or backfilled from subscribe alone.** This repository does **not** implement
  a history API and does not claim one exists. Downstream components mitigate
  accidental backfill wakes (not missed-message recovery) using the 600s
  freshness guard, seed-on-first-run behavior, and separate durable ledgers.

---

## 5. Downstream Pipeline

### Durable storage (`musegadget_subscribe.py`)
- **[Repo-observed]** SQLite database `data/subscribe.db` is configured with:
  - `PRAGMA journal_mode=WAL`
  - `PRAGMA synchronous=FULL`
  - Schema: `messages(message_id TEXT PRIMARY KEY, session_id TEXT, text TEXT, captured_at REAL, source TEXT)`
  - Live events are written with `source="live"`.
- **[Repo-observed]** Counters (`captured`, `duplicates`, `updated_at`, plus
  optional `session_ids` or `stopped`) are written atomically to
  `data/state.json` via `state.json.tmp` + `os.replace`.

### Wake detection (`watcher.py`)
- **[Repo-observed]** `watcher.py` treats filesystem events as **wake hints**,
  never as the source of truth:
  - Uses `libc` `inotify` (`inotify_init1(O_NONBLOCK)`,
    `inotify_add_watch` on `subscribe.db`'s **parent directory** with
    `IN_MODIFY | IN_CREATE | IN_MOVED_TO`, covering SQLite WAL sibling files).
  - Debounces notifications by **100 ms** and drains pending events.
  - Runs a **confirm query** (`reconcile()`): opens `subscribe.db` read-only
    (`file:...?mode=ro`, `uri=True`, `busy_timeout=2000`) and selects rows
    with `captured_at >= now - freshness` (default **600 seconds**).
  - Runs immediately on startup and as a **60-second safety net** whenever 60s
    elapse without a reconcile.
- **[Repo-observed]** Filtering and ledger:
  - Filters to configured `session_ids`, `source == "live"`, unseen
    `message_id`, and excludes text whose `lstrip()` starts with the relay
    loop-guard marker (default `[agent-reply-relay]`).
  - Persists up to the last **5,000** seen `message_id`s atomically to
    `data/watcher_ledger.json` (mode `0600`).
  - Appends accepted records with `flush()` + `os.fsync()` to
    `data/watcher_queue.jsonl` (mode `0600`), and optionally to
    `--export-queue` filtered by `--wake-session`.

### At-most-once wake gate (`hermes/subscribe_wake_check.py`)
- **[Repo-observed]** Prints unconsumed JSONL records from `queue.jsonl` along
  with `{"wakeAgent": bool}`. Consumption is recorded explicitly via
  `--mark <message_id>` in `wake_consumed.txt` so each message triggers at most
  one wake.

### Reply relay (`reply_relay_watcher.py` & `relay/agent_reply_relay.py`)
- **[Repo-observed]** `reply_relay_watcher.py` watches the agent cron output
  directory with `inotify` (300 ms debounce), startup reconcile, and a **30s**
  safety net:
  - Extracts the body after `^## Response` (skips `wakeAgent=false`, empty
    bodies, and `[SILENT]`).
  - Seeds existing `*.md` files on first run (no backfill) and applies a 600s
    freshness guard.
  - Deduplicates by filename (`data/reply_relay_ledger.json`) and response
    SHA-256 hash (`data/reply_relay_hashes.json`, last 500 retained).
  - Sends a **JSON line** (`{"message": ..., "session_id": ...}`) to
    `/run/musegadget/musegadget.sock` with a 90s socket timeout.
  - **Loop marker:** prefixes every relayed message with the configured
    `marker` (default `[agent-reply-relay]`) so `watcher.py` ignores it.
    Keep the marker identical across `watcher.py`, `reply_relay_watcher.py`,
    and `relay/agent_reply_relay.py`.
  - Retries failed sends (including socket exceptions where outcome may be
    unknown) up to **3 times** before marking the file `failed`.
- **[Repo-observed]** `relay/agent_reply_relay.py` provides an optional polling
  backstop for Discord channel replies with explicit `check` / `commit` /
  `seed-except-latest` commands.

### No auto-execution
- **[Repo-observed]** None of the stages auto-execute commands or auto-reply
  directly from inbound chat traffic. `musegadget_subscribe.py` only stores
  messages, `watcher.py` only queues them, and `hermes/subscribe_wake_check.py`
  is a static gate.

---

## 6. Security & Operations

- **Root daemon + `MUSEGADGET_RUN_AS` [Repo-observed]:** When `musegadget.service`
  runs as `root` (`os.geteuid() == 0`), `musegadget_subscribe.py` **requires**
  `MUSEGADGET_RUN_AS` (set to `${SUDO_USER:-}` by `install.sh`) and looks up
  the target account via `Account.lookup(run_as)` for the SDK `Executor`.
- **Data directory ownership & permissions [Repo-observed]:** When `owner` is
  passed to `Store`, it `chown`s `data_dir` and `subscribe.db` to that user
  and sets `subscribe.db` to mode `0600`. Watcher and relay ledgers/queues are
  also written with mode `0600`, and example user units set `UMask=0077`.
- **Config gitignored [Repo-observed]:** `config.json`, `local_config.json`,
  `data/`, backups (`backup-*/`, `*.bak*`), and secret/key/token patterns are
  listed in `.gitignore`. `tools/check_public.py` scans tracked files for home
  paths, UUIDs, and long numeric IDs in CI.
- **Install drop-in & rollback [Repo-observed]:**
  - `sudo ./install.sh` backs up `/etc/systemd/system/musegadget.service` and
    existing drop-in listings into a timestamped `backup-<ts>/` folder, copies
    `musegadget_subscribe.py` to `/opt/musegadget/subscribe/` (mode `0644`),
    writes `/etc/systemd/system/musegadget.service.d/subscribe.conf` overriding
    `ExecStart` with explicit `MUSEGADGET_SUBSCRIBE_CONFIG`,
    `MUSEGADGET_SUBSCRIBE_DIR`, and `MUSEGADGET_RUN_AS`, reloads systemd, and
    restarts `musegadget.service`.
  - `sudo ./rollback.sh` removes `subscribe.conf`, runs
    `systemctl daemon-reload`, and restarts `musegadget.service`.
- **Tokens, terms, and trust boundary [SDK-doc / upstream]:**
  - SDK tokens are obtained from <https://gadgets.muse.ai> and governed by
    <https://gadgets.muse.ai/sdk-terms>.
  - **Community-device caveat:** Community/custom SDK integrations do not carry
    manufacturer verification.
  - **Account privilege:** The Muse VM / daemon executor operates with the
    access of the account under which it is installed and run
    (`MUSEGADGET_RUN_AS` when the daemon starts as root).

---

## 7. Version Sensitivity & Testing

- **[SDK-doc / upstream] / [Repo-observed]** The Muse Gadget SDK is young, and
  this repository imports several **internal / non-frozen APIs**:
  - `musegadget.service.Service` and the `serve(self, session, vm, stop)`
    signature
  - `session.subscribe_chat(session_id, opened=...)`
  - `musegadget.muse_turn.transcript_text`
  - `musegadget.commands`, `musegadget.config`, `musegadget.identity`,
    `musegadget.executor` (`Account`, `Executor`)
  - `service.serve_local(config.socket_path())` and the Unix socket JSON-line
    protocol
- **Operational advice:** Pin your installed SDK version when possible and
  re-check these imports, method signatures, and event payload shapes on every
  SDK upgrade.
- **[Repo-observed] Synthetic tests:** `test_subscribe.py` and
  `test_watcher.py` are **synthetic unit tests** using temporary SQLite
  databases and crafted event dictionaries. They do **not** test a live
  `musegadget` daemon, BLE pairing, Noise transport, or live
  `session.subscribe_chat` responses.
