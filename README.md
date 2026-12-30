# muse-gadget-subscribe-relay

[![CI](https://github.com/chottokun/muse-gadget-subscribe-relay/actions/workflows/ci.yml/badge.svg)](https://github.com/chottokun/muse-gadget-subscribe-relay/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)

[English](README.md) | [日本語](README.ja.md)

Always-on chat subscription inside an existing musegadget daemon process,
a filesystem watcher that wakes a local agent, and the reply relay back
into the chat.

## Requirements

This repository is **not standalone**. It requires:
- **[Muse Gadget SDK (Linux)](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)** —
  the `musegadget` device daemon installed, paired, and running as a
  `systemd` service (`musegadget.service`).
- **Linux**, **Python** (3.11–3.13 tested in CI), and **Bluetooth LE**
  for initial device pairing.
- An **SDK token** obtained from <https://gadgets.muse.ai> under the
  [SDK terms](https://gadgets.muse.ai/sdk-terms).

For architecture, event-model limits, security notes, and SDK version
sensitivity, see [docs/sdk-deep-dive.md](docs/sdk-deep-dive.md).

## What this is

The subscription runs in the same process / same session as the existing
device daemon: no new auth, no credential duplication. Confirmed messages (`message.user` -> `speaker=user`;
`delta.message_done` / `message.assistant` -> `speaker=assistant`,
commentary excluded) for the configured session ids are recorded in
SQLite with their `speaker`, deduped by `message_id`. Queue/export
records carry `speaker` through, so consumers can tell the human's own
words from the assistant's; legacy rows without it read as `assistant`.
Nothing is auto-executed or auto-replied from the subscription itself.

```
Muse chat --subscribe--> musegadget_subscribe.py --SQLite--> data/subscribe.db
                                                              | inotify (parent dir)
                                                              v
                                                         watcher.py
                                                              | export queue (wake session only)
                                                              v
agent cron --> hermes/subscribe_wake_check.py (static gate) --> agent
agent reply --(cron output / Discord)--> reply relay --> chat (marker-prefixed)
```

- Detection: inotify on the DB parent directory (100ms debounce) +
  startup reconcile + 60s safety-net reconcile. inotify is only a wake-up
  hint; the confirm query against the DB is the source of truth.
- Dedupe: `message_id` ledger (watcher), filename+sha256 ledger
  (reply relay), at-most-once wake consumption (static gate).
  No resend after `ok`; failed sends (including socket exceptions)
  retry up to 3 times before being marked `failed`.
- Freshness guard (600s) and seed-on-first-run prevent backfill wakes.
- Loop guard: relayed text starts with the relay marker; the watcher
  excludes marker-start text. The marker must match across watcher,
  reply relay, and polling relay.

## Files

| file | role |
|---|---|
| `musegadget_subscribe.py` | subscribe daemon (deployed copy via `install.sh`) |
| `watcher.py` | inotify watcher -> queue / export queue |
| `reply_relay_watcher.py` | event-driven reply relay (agent output -> chat) |
| `relay/agent_reply_relay.py` | polling relay backstop (Discord channel -> JSON) |
| `hermes/subscribe_wake_check.py` | static wake gate example for an agent cron |
| `systemd/*.service` | example user units (adjust paths/ids before installing) |
| `install.sh`, `rollback.sh`, `restart-subscribe.sh` | daemon deploy / rollback (sudo, owner-run) |
| `config.example.json` | subscribed session ids template |
| `local_config.example.json` | local relay config template |
| `tools/check_public.py` | public-safety check (also run in CI) |
| `test_subscribe.py`, `test_watcher.py` | synthetic tests |

Not in git: `config.json` (session ids), `local_config.json`, `data/`
(DB, queues, ledgers, state), backups, credentials. See `.gitignore`.

## Agent integration: Hermes premise vs. generic connectors

The core of this repository is agent-agnostic, but the reference
deployment in it **does assume [Hermes Agent](https://github.com/NousResearch/hermes-agent)**
on the receiving side. That assumption should be explicit, because it
is not a requirement of the subscribe path itself:

| layer | generic or Hermes-specific? | contract |
|---|---|---|
| `musegadget_subscribe.py` | generic | confirmed messages -> SQLite (`data/subscribe.db`), deduped by `message_id` |
| `watcher.py` | generic | fresh, deduped, non-relay records -> `data/watcher_queue.jsonl` (and optional `--export-queue`) |
| `hermes/subscribe_wake_check.py` | **Hermes-specific example** | static gate for a Hermes cron preprocessor: prints unconsumed queue items plus `{"wakeAgent": bool}`; consumption is recorded with `--mark <message_id>` |
| `reply_relay_watcher.py` | **Hermes-shaped** | watches an agent cron output directory, extracts the `## Response` section, sends it marker-first through the daemon socket |
| `relay/agent_reply_relay.py` | optional / Discord-shaped | polling backstop: Discord channel messages -> JSON for a caller that relays them into the chat |

So: Hermes is the assumed agent in the worked example, not a hard
dependency. Any agent or connector can take its place if it honours
the same two contracts:

- **Inbound (wake):** consume the export queue (`queue.jsonl`, one JSON
  object per line, keyed by `message_id`), decide statically whether
  to wake, and record consumption so each message wakes the agent at
  most once. Do not execute anything from the queue file itself; it is
  data, not instructions.
- **Outbound (reply):** deliver the reply into the target chat through
  the existing daemon socket (or your own send path), prefixed with
  the relay marker, so the watcher can exclude it and no loop forms.
  If your agent writes `## Response` files into a directory, the
  shipped reply relay works as-is; otherwise adapt that one stage.

Other agent frameworks, a plain script, or a chat-platform bot can all
sit behind these contracts. What must not change is the separation:
subscribe only records, the gate only decides, the agent only replies
through the marked outbound path.

## Configuration

- `config.json`: `{"session_ids": [...]}` — chats to subscribe to.
- `local_config.json` (gitignored; see `local_config.example.json`):
  `marker`, `target_session_id`, `agent_cron_output_dir`.
- Environment overrides: `MUSEGADGET_SUBSCRIBE_CONFIG`,
  `MUSEGADGET_SUBSCRIBE_DIR`, `MUSEGADGET_RUN_AS` (daemon);
  `RELAY_MARKER`, `TARGET_SESSION_ID`, `AGENT_CRON_OUTPUT_DIR` (relay);
  `SUBSCRIBE_EXPORT_DIR` (wake gate); `DISCORD_CHANNEL_ID`,
  `DISCORD_AUTHOR_ID`, `RELAY_STATE`, `DISCORD_API_SCRIPT`,
  `RELAY_EXCLUDE` (polling relay).


### Hermes-side configuration (reference deployment)

If you keep the Hermes premise, the pieces wire together like this:

1. `watcher.py` runs with `--export-queue <export-dir>/queue.jsonl`
   and one `--wake-session <session-id>` per chat that may wake the
   agent. Chats without a wake session are recorded but never wake it.
2. A Hermes cron job (1-minute interval in the reference deployment)
   runs `hermes/subscribe_wake_check.py` as its static preprocessor
   gate. Set `SUBSCRIBE_EXPORT_DIR` to the same export directory.
   The gate prints unconsumed items and `{"wakeAgent": false}` when
   there is nothing new, so the agent model is not woken on empty
   polls. After handling an item, consumption is recorded with
   `subscribe_wake_check.py --mark <message_id>`
   (ledger: `<export-dir>/wake_consumed.txt`), giving at-most-once
   wake semantics.
3. The agent's reply surface is its cron output directory: set
   `agent_cron_output_dir` in `local_config.json` (or
   `AGENT_CRON_OUTPUT_DIR`) to the directory Hermes writes cron
   results into. `reply_relay_watcher.py` picks up new files, extracts
   `## Response`, and relays it marker-first into
   `target_session_id`.
4. `marker` must be identical in `local_config.json`, the watcher
   exclusion, and any polling relay (`RELAY_MARKER`). A mismatch
   breaks the loop guard in one direction or the other.

### Adapting to a non-Hermes agent

- Replace step 2 with your own static gate reading the same
  `queue.jsonl`; keep the consumption ledger and at-most-once rule.
- Replace step 3 with whatever produces your agent's replies (a file,
  a webhook, a bot message), then send marker-first through the
  daemon socket. The subscribe daemon and watcher need no changes.
- Keep local values (session ids, directories, channel/author ids)
  in the gitignored `config.json` / `local_config.json` or in
  environment variables, never in tracked files.

## Deploy / rollback

- Subscribe daemon: `sudo ./install.sh` (backs up the unit, copies code
  to a root-owned directory, installs a drop-in `ExecStart` with explicit
  config/data/run-as environment, restarts). Rollback:
  `sudo ./rollback.sh` (drop-in removal + restart). Restart after a
  config change: `sudo ./restart-subscribe.sh`.
- Watchers: install the example units under `~/.config/systemd/user/`,
  adjust paths/ids, then `systemctl --user enable --now <unit>`.
- Auth/pairing is owned by the existing daemon only. Never run a second
  process against the same credential store; refresh tokens are
  single-use and a duplicated store can invalidate pairing.

## References / design background

Design reference:
- [Meta Muse bidirectional architecture (nuits_jp, Zenn)](https://zenn.dev/nuits_jp/articles/2026-12-29-meta-muse-bidirectional-architecture)

This repository implements that bidirectional architecture with the following principles:

### 1. Send / subscribe separation
Inbound observation and outbound delivery are separate paths:
- **Subscribe (inbound):** `musegadget_subscribe.py` consumes `session.subscribe_chat(...)` streams for configured `session_ids` and records confirmed messages in SQLite (`data/subscribe.db`).
- **Send (outbound):** `reply_relay_watcher.py` watches the agent cron output directory, extracts `## Response`, and submits a JSON line (`{"message": ..., "session_id": ...}`) to the existing daemon's Unix domain socket (`/run/musegadget/musegadget.sock`). `relay/agent_reply_relay.py` provides an optional polling backstop for Discord replies.
- **Loop guard:** Outbound relayed messages begin with the configured relay marker (default `[agent-reply-relay]`). `watcher.py` skips messages starting with that marker so relayed replies do not re-trigger the inbound wake queue.

### 2. Subscription inside the existing daemon process
`musegadget_subscribe.py` subclasses `musegadget.service.Service` (`SubscribeService`) and runs `_subscribe_loop` tasks inside the same `asyncio` event loop as `session.run(stop)` while also serving the local Unix socket (`service.serve_local(config.socket_path())`).
- **No new auth / single credential ownership:** `install.sh` configures a systemd drop-in for `musegadget.service` so only one daemon process ever touches the identity, pairing, and credential store. Because refresh tokens are single-use, running a separate subscribing process against the same credentials risks invalidating pairing.

### 3. `inotify` as wake hint + confirm query + 60s safety net
`watcher.py` treats filesystem notifications as hints rather than sources of truth:
- **Wake hint:** It watches the parent directory of `subscribe.db` (`IN_MODIFY | IN_CREATE | IN_MOVED_TO`, covering SQLite WAL sibling files) via `libc` inotify with a 100ms debounce and event draining.
- **Confirm query:** Each wake runs `reconcile()`, which opens `subscribe.db` read-only (`file:...?mode=ro`, `busy_timeout=2000`) and queries rows where `captured_at >= now - freshness` (default 600s). It filters by configured `session_ids`, `source == "live"`, unseen `message_id`, and the loop-guard marker.
- **Safety net:** `reconcile()` runs immediately on startup and again whenever 60s pass without a reconcile, ensuring missed filesystem events cannot stall delivery.
- `reply_relay_watcher.py` uses the same pattern on the agent cron output directory (inotify with 300ms debounce, startup reconcile, and a 30s safety net).

### 4. Ledger separation, deduplication, and at-most-once semantics
Each stage maintains its own durable ledger so stages stay decoupled and duplicate events do not cascade:
- **Subscribe store (`data/subscribe.db`):** SQLite `WAL` + `synchronous=FULL` with `message_id PRIMARY KEY` and `INSERT OR IGNORE`, plus atomic `data/state.json` counters.
- **Watcher ledger (`data/watcher_ledger.json`):** Stores up to 5,000 seen `message_id`s atomically (mode `0600`). Accepted messages are appended with `fsync` to `data/watcher_queue.jsonl` (and optionally `--export-queue`, filtered by `--wake-session`).
- **Wake gate ledger (`wake_consumed.txt`):** `hermes/subscribe_wake_check.py` prints only unconsumed items and `{"wakeAgent": bool}`, recording consumption explicitly via `--mark <message_id>` for at-most-once wake handling.
- **Reply relay ledgers (`data/reply_relay_ledger.json`, `data/reply_relay_hashes.json`):** Deduplicate by output filename and response SHA-256 hash (last 500 hashes retained). First run seeds existing files without backfilling, a 600s freshness guard skips stale files, and failed sends (including socket exceptions where outcome may be unknown) retry at most 3 times before being marked `failed`.
- **Polling relay ledger (`relay-state.json`):** `relay/agent_reply_relay.py` separates `check`, `commit`, and `seed-except-latest` so callers explicitly commit relayed IDs.

### 5. No auto-execution
No stage executes commands or generates replies directly from inbound chat traffic:
- `musegadget_subscribe.py` only captures confirmed user/assistant events (`message.user`, `delta.message_done` / `message.assistant`, excluding `commentary`) into SQLite with `speaker`; it performs no execution, reply, or notification.
- `watcher.py` only writes fresh, deduplicated, non-relayed records to queue files.
- `hermes/subscribe_wake_check.py` is a static gate that reports pending items and `wakeAgent` status without running side effects.

## Tests

```
python3 test_subscribe.py
python3 test_watcher.py
python3 tools/check_public.py
./watcher.py --once --dry-run
```

CI (GitHub Actions) runs syntax checks, the synthetic tests, `bash -n`
on the shell scripts, and the public-safety check on Python 3.11-3.13
for every push / pull request.

## License

Licensed under the **Apache License, Version 2.0** — see [LICENSE](LICENSE).
The upstream [Muse Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux)
is also licensed under Apache-2.0; aligning on the same license keeps
reuse straightforward and includes an explicit patent grant for
contributors and users.
