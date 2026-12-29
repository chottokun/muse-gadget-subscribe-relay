# muse-gadget-subscribe-relay

Always-on chat subscription inside an existing musegadget daemon process,
a filesystem watcher that wakes a local agent, and the reply relay back
into the chat.

## What this is

The subscription runs in the same process / same session as the existing
device daemon: no new auth, no credential duplication. Confirmed messages
(`delta.message_done` / `message.assistant`, commentary excluded) for the
configured session ids are recorded in SQLite, deduped by `message_id`.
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
  No auto-resend; send outcome unknown stays unknown.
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
| `test_subscribe.py`, `test_watcher.py` | synthetic tests |

Not in git: `config.json` (session ids), `local_config.json`, `data/`
(DB, queues, ledgers, state), backups, credentials. See `.gitignore`.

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

## Tests

```
python3 test_subscribe.py
python3 test_watcher.py
./watcher.py --once --dry-run
```
