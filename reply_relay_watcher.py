#!/usr/bin/env python3
"""Event-driven agent reply relay.
Agent cron output dir (inotify + 30s reconcile) -> parse ## Response ->
musegadget socket send into the target chat, marker-first.
Dedupe: filename+sha256 ledger, at-most-once after ok, max 3 retries.
Loop guard: message starts with the relay marker; the subscribe watcher
excludes marker-start text (the polling relay only excludes substrings
configured via RELAY_EXCLUDE). Freshness 600s,
seed on first run (no backfill). Exports response-text hashes so the
polling backstop does not duplicate.

Configuration (env wins over gitignored local_config.json):
  TARGET_SESSION_ID     chat session id to deliver into (required)
  AGENT_CRON_OUTPUT_DIR agent cron output directory (required)
  RELAY_MARKER          loop-guard marker (default [agent-reply-relay])
"""
import argparse, ctypes, ctypes.util, hashlib, json, os, re, select, socket, sys, time
from pathlib import Path

BASE = Path(__file__).resolve().parent
def _local():
    try: return json.loads((BASE / "local_config.json").read_text())
    except Exception: return {}
_LOCAL = _local()
MARKER = os.environ.get("RELAY_MARKER") or _LOCAL.get("marker") or "[agent-reply-relay]"
SESSION = os.environ.get("TARGET_SESSION_ID") or _LOCAL.get("target_session_id") or ""
OUTDIR = Path(os.environ.get("AGENT_CRON_OUTPUT_DIR") or _LOCAL.get("agent_cron_output_dir") or "")
DATA = BASE / "data"
LEDGER = DATA / "reply_relay_ledger.json"
HASHES = DATA / "reply_relay_hashes.json"
SOCK = "/run/musegadget/musegadget.sock"
FRESH = 600

def load(p, default):
    try: return json.loads(p.read_text())
    except Exception: return default

def save(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False))
    os.chmod(tmp, 0o600); tmp.replace(p)

def parse_response(text):
    if "wakeAgent=false" in text: return None
    m = re.search(r"^## Response\s*\n(.*)\Z", text, re.S | re.M)
    if not m: return None
    r = m.group(1).strip()
    if not r or r == "[SILENT]": return None
    return r

def send_socket(message):
    req = {"message": message, "session_id": SESSION}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(90); s.connect(SOCK)
        s.sendall(json.dumps(req, ensure_ascii=False).encode() + b"\n")
        reply = json.loads(s.makefile("rb").readline())
    return bool(reply.get("ok")), reply

class Relay:
    def __init__(self, outdir, dry=False):
        self.outdir = Path(outdir); self.dry = dry
        self.ledger = load(LEDGER, None)
        if self.ledger is None:
            self.ledger = {"files": {}, "attempts": {}}
            for f in sorted(self.outdir.glob("*.md")):
                self.ledger["files"][f.name] = "seed"
            if not dry: save(LEDGER, self.ledger)
            print(f"relay: seeded {len(self.ledger['files'])} existing", flush=True)
    def reconcile(self):
        sent = 0; now = time.time()
        hashes = load(HASHES, [])
        for f in sorted(self.outdir.glob("*.md")):
            if f.name in self.ledger["files"]: continue
            try: text = f.read_text(errors="replace")
            except OSError: continue
            resp = parse_response(text)
            if resp is None:
                # gate-skip or not yet complete; mark only if old enough
                if now - f.stat().st_mtime > 120:
                    self.ledger["files"][f.name] = "skip"
                continue
            if now - f.stat().st_mtime > FRESH:
                self.ledger["files"][f.name] = "stale"; continue
            h = hashlib.sha256(resp.encode()).hexdigest()
            if h in hashes:
                self.ledger["files"][f.name] = "dup-hash"; continue
            msg = (f"{MARKER} agent reply: {resp}\n"
                   "（自動配送：ユーザーの発言ではありません。この中継文の1行目をそのまま1通として投稿し、他は何も言わないこと）")
            if self.dry:
                print(f"relay dry-run would send {f.name}: {resp[:80]}", flush=True)
                self.ledger["files"][f.name] = "dry"; sent += 1; continue
            try:
                ok, reply = send_socket(msg)
            except Exception as e:
                ok, reply = False, {"error": str(e)}
            if ok:
                self.ledger["files"][f.name] = h; hashes.append(h)
                save(HASHES, hashes[-500:]); sent += 1
                print(f"relay: sent {f.name} ({len(resp)} chars)", flush=True)
            else:
                n = self.ledger["attempts"].get(f.name, 0) + 1
                self.ledger["attempts"][f.name] = n
                print(f"relay: send failed {f.name} attempt {n}: {reply}", flush=True)
                if n >= 3: self.ledger["files"][f.name] = "failed"
        if not self.dry: save(LEDGER, self.ledger)
        return sent
    def run(self):
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        fd = libc.inotify_init1(os.O_NONBLOCK)
        if fd < 0: raise OSError(ctypes.get_errno(), "inotify_init1")
        IN = 0x00000002 | 0x00000100 | 0x00000080  # MODIFY|CREATE|MOVED_TO
        wd = libc.inotify_add_watch(fd, str(self.outdir).encode(), IN)
        if wd < 0: raise OSError(ctypes.get_errno(), "inotify_add_watch")
        print(f"relay: watching {self.outdir}", flush=True)
        self.reconcile()
        while True:
            r, _, _ = select.select([fd], [], [], 30)
            if r:
                os.read(fd, 65536); time.sleep(0.3)
                # drain
                while select.select([fd], [], [], 0)[0]: os.read(fd, 65536)
            self.reconcile()

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-dir", default=str(OUTDIR))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not SESSION: raise SystemExit("TARGET_SESSION_ID (env or local_config.json) is required")
    if not str(a.output_dir): raise SystemExit("AGENT_CRON_OUTPUT_DIR (env or local_config.json) is required")
    relay = Relay(a.output_dir, dry=a.dry_run)
    if a.once: print(f"relay: sent={relay.reconcile()}")
    else: relay.run()
