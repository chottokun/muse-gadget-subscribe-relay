import json, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from musegadget_subscribe import Store, extract_message, load_session_ids
def ev(mid, text, kind="delta.message_done", sid="chat-1", **kw):
    return {"type":"event","event":kind,"payload":{"message_id":mid,"session_id":sid,"text":text,**kw}}
with tempfile.TemporaryDirectory() as d:
    store = Store(Path(d))
    m1 = extract_message(ev("m1","hello"))
    assert m1 and store.record(m1) is True
    assert store.record(m1) is False
    assert store.captured == 1 and store.duplicates == 1
    assert m1["speaker"] == "assistant"
    mu = extract_message(ev("mu1","hi from user",kind="message.user"))
    assert mu and mu["speaker"] == "user" and store.record(mu) is True
    assert extract_message(ev("mu2","",kind="message.user")) is None
    assert extract_message(ev("m2","x",kind="delta.text_append")) is None
    assert extract_message(ev("m3","x",kind="agent.status")) is None
    assert extract_message(ev("m4","x",channel="commentary")) is None
    assert extract_message({"type":"event","event":"delta.message_done","payload":{}}) is None
    store.write_state()
    assert json.loads((Path(d)/"state.json").read_text())["captured"] == 2
    cfg = Path(d)/"config.json"
    cfg.write_text(json.dumps({"session_ids":["abc-123","bad id!",42]}))
    assert load_session_ids(cfg) == ["abc-123"]
print("PASS 11")
