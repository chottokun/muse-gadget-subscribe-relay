#!/usr/bin/env python3
"""Polling relay: new agent replies from a Discord channel, as JSON.
check: print unseen replies as JSON (no state change)
commit <id>...: mark relayed (dedupe ledger)
seed-except-latest: mark all current except newest as seen
Loop guard: relayed text must start with MARKER; subscribe watcher excludes it.

Configuration (environment):
  DISCORD_CHANNEL_ID  channel to read (required)
  DISCORD_AUTHOR_ID   author whose replies are relayed (required)
  RELAY_MARKER        loop-guard marker (default [agent-reply-relay])
  RELAY_STATE         dedupe ledger path
  DISCORD_API_SCRIPT  helper script path (default: discord_api.py beside this file)
  RELAY_EXCLUDE       comma-separated substrings; matching messages are skipped
"""
import json, os, subprocess, sys
from pathlib import Path
CHANNEL=os.environ.get("DISCORD_CHANNEL_ID",""); AUTHOR=os.environ.get("DISCORD_AUTHOR_ID","")
MARKER=os.environ.get("RELAY_MARKER","[agent-reply-relay]")
STATE=Path(os.environ.get("RELAY_STATE") or Path.home()/".local/state/muse-gadget-subscribe-relay/relay-state.json")
API=Path(os.environ.get("DISCORD_API_SCRIPT") or Path(__file__).with_name("discord_api.py"))
EXCLUDE=[s for s in os.environ.get("RELAY_EXCLUDE","").split(",") if s]
def load():
    try: return set(json.loads(STATE.read_text()).get("seen",[]))
    except Exception: return set()
def save(seen):
    STATE.parent.mkdir(parents=True,exist_ok=True)
    tmp=STATE.with_suffix(".tmp"); tmp.write_text(json.dumps({"seen":sorted(seen)[-5000:]}))
    tmp.replace(STATE)
def clean(t):
    if t.startswith("Cronjob Response:"):
        parts=t.split("-------------\n",1)
        if len(parts)>1: t=parts[1]
        t=t.split("\n\nTo stop or manage this job")[0]
    return t.strip()
def fetch():
    out=subprocess.run([sys.executable,str(API),"messages",CHANNEL,"20"],capture_output=True,text=True,timeout=60)
    if out.returncode: raise SystemExit(out.stderr or "discord fetch failed")
    msgs=json.loads(out.stdout)
    rows=[{"id":m["id"],"timestamp":m["timestamp"],"text":clean(m.get("content",""))}
          for m in msgs if m.get("author",{}).get("id")==AUTHOR and clean(m.get("content",""))]
    rows=[r for r in rows if not any(s in r["text"] for s in EXCLUDE)]
    return sorted(rows,key=lambda r:r["timestamp"])
if __name__=="__main__":
    if not CHANNEL or not AUTHOR: raise SystemExit("DISCORD_CHANNEL_ID and DISCORD_AUTHOR_ID are required")
    cmd=sys.argv[1] if len(sys.argv)>1 else "check"; seen=load()
    if cmd=="check":
        print(json.dumps({"marker":MARKER,"new":[r for r in fetch() if r["id"] not in seen]},ensure_ascii=False))
    elif cmd=="commit":
        seen.update(sys.argv[2:]); save(seen); print(json.dumps({"seen":len(seen)}))
    elif cmd=="seed-except-latest":
        rows=fetch(); seen.update(r["id"] for r in rows[:-1]); save(seen)
        print(json.dumps({"seeded":len(rows)-1,"latest":rows[-1]["id"] if rows else None}))
    else: raise SystemExit("usage: check|commit <id>...|seed-except-latest")
