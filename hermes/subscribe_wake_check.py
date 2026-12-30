#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
BASE = Path(os.environ.get('SUBSCRIBE_EXPORT_DIR') or Path.home() / 'muse-jobs/subscribe-export')
QUEUE = BASE / 'queue.jsonl'
CONSUMED = BASE / 'wake_consumed.txt'
def consumed():
    return set(CONSUMED.read_text().splitlines()) if CONSUMED.exists() else set()
def main():
    if len(sys.argv) == 3 and sys.argv[1] == '--mark':
        if sys.argv[2] not in consumed():
            BASE.mkdir(parents=True, exist_ok=True)
            with CONSUMED.open('a') as f:
                f.write(sys.argv[2] + chr(10))
        return
    done = consumed(); lines = []
    if QUEUE.exists():
        for line in QUEUE.read_text(encoding='utf-8').splitlines():
            if not line.strip(): continue
            try: item = json.loads(line)
            except Exception: continue
            mid = item.get('message_id')
            if not mid or mid in done: continue
            if item.get('speaker') not in ('user', 'assistant'):
                item['speaker'] = 'assistant'  # legacy queue rows were assistant-only
            lines.append(json.dumps(item, ensure_ascii=False, sort_keys=True))
    for line in lines: print(line)
    print(json.dumps({'wakeAgent': bool(lines)}))
if __name__ == '__main__': main()
