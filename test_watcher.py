#!/usr/bin/env python3
import json, sqlite3, tempfile, time
from pathlib import Path
from watcher import Watcher, MARKER
with tempfile.TemporaryDirectory() as d:
    d=Path(d); db=d/"subscribe.db"; con=sqlite3.connect(db)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE messages(message_id TEXT PRIMARY KEY, session_id TEXT, text TEXT, captured_at REAL, source TEXT)")
    now=time.time()
    con.executemany("INSERT INTO messages VALUES(?,?,?,?,?)",[
        ("m1","s1","hello",now,"live"),("m2","other","x",now,"live"),
        ("m3","s1","old",now-9999,"live"),("m4","s1","echo",now,"history")])
    con.commit(); con.close()
    cfg=d/"config.json"; cfg.write_text(json.dumps({"session_ids":["s1"]}))
    w=Watcher(db,cfg,d/"ledger.json",d/"queue.jsonl")
    out=w.reconcile(now=now); assert [r["message_id"] for r in out]==["m1"], out
    assert out[0]["speaker"]=="assistant", out  # legacy DB row
    assert w.reconcile(now=now)==[]  # dedupe
    assert len((d/"queue.jsonl").read_text().splitlines())==1
    print("PASS watcher synthetic: capture/filter/freshness/dedupe")

with tempfile.TemporaryDirectory() as d:
    d=Path(d); db=d/"subscribe.db"; con=sqlite3.connect(db)
    con.execute("CREATE TABLE messages(message_id TEXT PRIMARY KEY, session_id TEXT, text TEXT, captured_at REAL, source TEXT, speaker TEXT)")
    now=time.time()
    con.executemany("INSERT INTO messages VALUES(?,?,?,?,?,?)",[
        ("u1","s1","from user",now,"live","user"),
        ("a1","s1","from assistant",now,"live","assistant"),
        ("x1","s1",MARKER+" echo",now,"live","user")])
    con.commit(); con.close()
    cfg=d/"config.json"; cfg.write_text(json.dumps({"session_ids":["s1"]}))
    w=Watcher(db,cfg,d/"ledger.json",d/"queue.jsonl")
    out=w.reconcile(now=now)
    assert [(r["message_id"],r["speaker"]) for r in out]==[("u1","user"),("a1","assistant")], out
    print("PASS watcher speaker user/assistant + relay marker exclusion")
