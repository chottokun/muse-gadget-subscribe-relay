#!/usr/bin/env python3
"""B watcher stage1: inotify(parent dir)+reconcile+60s safety net.
Reads subscribe.db read-only, dedupes by message_id in separate ledger,
appends fresh configured-session messages to watcher_queue.jsonl.
No wake/execution in stage1. Trigger is replaceable (B' data_version)."""
from __future__ import annotations
import argparse, ctypes, ctypes.util, json, os, select, sqlite3, struct, sys, time
from pathlib import Path
BASE = Path(__file__).resolve().parent

def _marker():
    if os.environ.get("RELAY_MARKER"): return os.environ["RELAY_MARKER"]
    try: return json.loads((BASE/"local_config.json").read_text()).get("marker") or "[agent-reply-relay]"
    except Exception: return "[agent-reply-relay]"
MARKER = _marker()
IN_MODIFY, IN_CREATE, IN_MOVED_TO = 0x2, 0x100, 0x80

def load_sessions(p):
    try: d=json.loads(Path(p).read_text())
    except Exception: return []
    return [s for s in d.get("session_ids",[]) if isinstance(s,str)][:8]

class Watcher:
    def __init__(self, db, config, ledger, queue, freshness=600, export_queue=None, wake_sessions=()):
        self.db, self.config, self.ledger_p, self.queue = map(Path,(db,config,ledger,queue))
        self.freshness=freshness
        self.export_queue=Path(export_queue) if export_queue else None
        self.wake_sessions=set(wake_sessions)
        self.seen=set()
        if self.ledger_p.exists():
            try: self.seen=set(json.loads(self.ledger_p.read_text()).get("seen",[]))
            except Exception: self.seen=set()
    def save_ledger(self):
        tmp=self.ledger_p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seen":sorted(self.seen)[-5000:]}))
        os.chmod(tmp,0o600); os.replace(tmp,self.ledger_p)
    def reconcile(self, now=None, dry=False):
        now=now or time.time(); sessions=load_sessions(self.config)
        if not sessions: return []
        con=sqlite3.connect(f"file:{self.db}?mode=ro",uri=True,timeout=2)
        con.execute("PRAGMA busy_timeout=2000")
        cols=[r[1] for r in con.execute("PRAGMA table_info(messages)")]
        speaker_expr="speaker" if "speaker" in cols else "'assistant'"
        rows=con.execute(f"SELECT message_id,session_id,text,captured_at,source,{speaker_expr} FROM messages WHERE captured_at>=? ORDER BY captured_at",(now-self.freshness,)).fetchall()
        con.close(); out=[]
        for mid,sid,text,ts,src,speaker in rows:
            if sid not in sessions or src!="live" or mid in self.seen: continue
            if (text or "").lstrip().startswith(MARKER): continue  # relay loop guard
            if speaker not in ("user","assistant"): speaker="assistant"  # legacy rows
            out.append({"message_id":mid,"session_id":sid,"speaker":speaker,"text":text,"captured_at":ts,"source":src})
        if out and not dry:
            self.queue.parent.mkdir(parents=True,exist_ok=True)
            with open(self.queue,"a",encoding="utf-8") as f:
                for r in out: f.write(json.dumps(r,ensure_ascii=False)+"\n")
                f.flush(); os.fsync(f.fileno())
            os.chmod(self.queue,0o600)
            if self.export_queue:
                wake=[r for r in out if not self.wake_sessions or r["session_id"] in self.wake_sessions]
                if wake:
                    self.export_queue.parent.mkdir(parents=True,exist_ok=True)
                    with open(self.export_queue,"a",encoding="utf-8") as f:
                        for r in wake: f.write(json.dumps(r,ensure_ascii=False)+chr(10))
                        f.flush(); os.fsync(f.fileno())
                    os.chmod(self.export_queue,0o600)
            self.seen.update(r["message_id"] for r in out); self.save_ledger()
        return out
    def run(self):
        libc=ctypes.CDLL(ctypes.util.find_library("c"),use_errno=True)
        fd=libc.inotify_init1(os.O_NONBLOCK)
        if fd<0: raise OSError(ctypes.get_errno(),"inotify_init1")
        wd=libc.inotify_add_watch(fd,str(self.db.parent).encode(),IN_MODIFY|IN_CREATE|IN_MOVED_TO)
        if wd<0: raise OSError(ctypes.get_errno(),"inotify_add_watch")
        print("watcher: startup reconcile",len(self.reconcile()),flush=True)
        last=time.time()
        while True:
            r,_,_=select.select([fd],[],[],1.0)
            if r:
                os.read(fd,65536); time.sleep(0.1)  # debounce 100ms
                while select.select([fd],[],[],0)[0]: os.read(fd,65536)
                n=len(self.reconcile()); last=time.time()
                if n: print("watcher: queued",n,flush=True)
            if time.time()-last>=60:
                n=len(self.reconcile()); last=time.time()
                if n: print("watcher: safety queued",n,flush=True)

def main():
    a=argparse.ArgumentParser(); a.add_argument("--once",action="store_true"); a.add_argument("--dry-run",action="store_true")
    a.add_argument("--db",default=str(BASE/"data/subscribe.db")); a.add_argument("--config",default=str(BASE/"config.json"))
    a.add_argument("--ledger",default=str(BASE/"data/watcher_ledger.json")); a.add_argument("--queue",default=str(BASE/"data/watcher_queue.jsonl"))
    a.add_argument("--freshness",type=int,default=600); a.add_argument("--export-queue",default=""); a.add_argument("--wake-session",action="append",default=[]); x=a.parse_args()
    w=Watcher(x.db,x.config,x.ledger,x.queue,x.freshness,x.export_queue or None,x.wake_session)
    if x.once: print(json.dumps(w.reconcile(dry=x.dry_run),ensure_ascii=False)); return
    w.run()
if __name__=="__main__": main()
