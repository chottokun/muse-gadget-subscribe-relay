#!/usr/bin/env python3
"""Always-on subscribe inside existing musegadget daemon: same process/session,
no new auth, no credential duplication. Records confirmed messages only
(message.user/delta.message_done/message.assistant) for configured
session_ids, with speaker=user|assistant, dedupe by
message_id. No auto execution/reply/notification."""
from __future__ import annotations
import asyncio, json, logging, os, pwd, re, signal, sqlite3, time
from pathlib import Path
log = logging.getLogger("musegadget.subscribe")
SESSION_RE = re.compile(r"[A-Za-z0-9-]{1,64}\Z")
DEFAULT_CONFIG = Path.home() / "muse-jobs/subscribe/config.json"
DEFAULT_DATA = Path.home() / "muse-jobs/subscribe/data"

def load_session_ids(path=None):
    path = path or Path(os.environ.get("MUSEGADGET_SUBSCRIBE_CONFIG") or DEFAULT_CONFIG)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ids = data.get("session_ids") if isinstance(data, dict) else None
    if not isinstance(ids, list):
        return []
    return [s for s in ids if isinstance(s, str) and SESSION_RE.fullmatch(s)][:8]

def extract_message(event):
    if event.get("type") != "event":
        return None
    kind = event.get("event")
    if kind == "message.user":
        speaker = "user"
    elif kind in ("delta.message_done", "message.assistant"):
        speaker = "assistant"
    else:
        return None
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    if payload.get("kind") == "commentary" or payload.get("channel") == "commentary":
        return None
    message_id = payload.get("message_id") or event.get("message_id") or payload.get("id")
    if not isinstance(message_id, str) or not message_id or len(message_id) > 512:
        return None
    session_id = payload.get("session_id") or event.get("session_id") or ""
    text = ""
    for key in ("text", "display_text", "content"):
        if isinstance(payload.get(key), str) and payload[key]:
            text = payload[key]; break
    if not text:
        try:
            from musegadget.muse_turn import transcript_text
            text = transcript_text(payload.get("transcript"), message_id) or transcript_text(payload, message_id)
        except Exception:
            text = ""
    if speaker == "user" and not text:
        return None
    return {"message_id": message_id,
            "session_id": session_id if isinstance(session_id, str) else "",
            "speaker": speaker,
            "text": text[:65536]}

class Store:
    def __init__(self, data_dir, owner=None):
        self.dir = data_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "subscribe.db"
        self.db = sqlite3.connect(self.db_path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("CREATE TABLE IF NOT EXISTS messages(message_id TEXT PRIMARY KEY, session_id TEXT, text TEXT, captured_at REAL, source TEXT, speaker TEXT DEFAULT 'assistant')")
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(messages)")]
        if "speaker" not in cols:  # migrate pre-speaker DBs; old rows were assistant-only
            self.db.execute("ALTER TABLE messages ADD COLUMN speaker TEXT DEFAULT 'assistant'")
        self.db.execute("UPDATE messages SET speaker='assistant' WHERE speaker IS NULL OR speaker=''")
        self.db.commit()
        self.captured = 0; self.duplicates = 0
        if owner:
            try:
                pw = pwd.getpwnam(owner)
                for p in (self.dir, self.db_path):
                    os.chown(p, pw.pw_uid, pw.pw_gid)
                os.chmod(self.db_path, 0o600)
            except (KeyError, OSError):
                pass
    def record(self, msg, source="live"):
        speaker = msg.get("speaker") if msg.get("speaker") in ("user", "assistant") else "assistant"
        cur = self.db.execute("INSERT OR IGNORE INTO messages(message_id,session_id,text,captured_at,source,speaker) VALUES(?,?,?,?,?,?)",
            (msg["message_id"], msg["session_id"], msg["text"], time.time(), source, speaker))
        self.db.commit()
        if cur.rowcount:
            self.captured += 1; return True
        self.duplicates += 1; return False
    def write_state(self, extra=None):
        state = {"captured": self.captured, "duplicates": self.duplicates,
                 "updated_at": time.time(), **(extra or {})}
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, self.dir / "state.json")

def make_service_class():
    from musegadget.service import Service
    class SubscribeService(Service):
        async def serve(self, session, vm, stop):
            session_ids = load_session_ids()
            if not session_ids:
                log.info("subscribe: no session_ids configured; plain serve")
                return await session.run(stop)
            data_dir = Path(os.environ.get("MUSEGADGET_SUBSCRIBE_DIR") or DEFAULT_DATA)
            store = Store(data_dir, owner=os.environ.get("MUSEGADGET_RUN_AS"))
            log.info("subscribe: always-on for %d chat(s)", len(session_ids))
            run_task = asyncio.ensure_future(session.run(stop))
            subs = [asyncio.ensure_future(self._subscribe_loop(session, sid, store, run_task)) for sid in session_ids]
            try:
                return await run_task
            finally:
                for t in subs: t.cancel()
                await asyncio.gather(*subs, return_exceptions=True)
                store.write_state({"stopped": True})
        async def _subscribe_loop(self, session, session_id, store, run_task):
            delay = 5.0
            while not run_task.done():
                try:
                    opened = asyncio.Event()
                    async for event in session.subscribe_chat(session_id, opened=opened):
                        msg = extract_message(event)
                        if msg is None: continue
                        if msg["session_id"] and msg["session_id"] != session_id: continue
                        new = store.record(msg)
                        store.write_state({"session_ids": load_session_ids()})
                        log.info("subscribe: %s %s (%s, %d chars)", msg.get("speaker","assistant"),
                                 "captured" if new else "duplicate", session_id[:8], len(msg["text"]))
                    log.warning("subscribe: stream ended for %s; retry in %.0fs", session_id[:8], delay)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    log.warning("subscribe: %s for %s; retry in %.0fs", type(exc).__name__, session_id[:8], delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 60.0)
    return SubscribeService

def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from musegadget import commands, config, identity
    from musegadget.executor import Account, Executor
    run_as = os.environ.get("MUSEGADGET_RUN_AS")
    if os.geteuid() == 0:
        if not run_as:
            log.error("MUSEGADGET_RUN_AS required when running as root"); return 1
        account = Account.lookup(run_as)
    else:
        account = Account.current()
    try:
        sdk_token = config.sdk_token()
    except ValueError:
        sdk_token = None
    drop_ins = commands.load(config.commands_dir())
    service = make_service_class()(identity=identity.load_or_create(),
        executor=Executor(account, drop_ins), sdk_token=sdk_token)
    async def run():
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(signum, service.stop)
        server = await service.serve_local(config.socket_path())
        try:
            await service.run()
        finally:
            server.close()
    asyncio.run(run())
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
