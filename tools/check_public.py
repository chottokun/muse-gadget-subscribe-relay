#!/usr/bin/env python3
"""Fail if tracked text files look like they contain local/private data.

Generic patterns only: home-directory paths, UUIDs (chat/session ids),
and long numeric ids. This script intentionally contains no private
literals of its own.
"""
import re, subprocess, sys
from pathlib import Path

PATTERNS = [
    ("home path", re.compile(r"/home/[A-Za-z0-9._-]+/")),
    ("uuid", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
    ("long numeric id", re.compile(r"\b[0-9]{17,19}\b")),
]

def tracked():
    out = subprocess.run(["git", "ls-files"], capture_output=True, text=True)
    if out.returncode == 0 and out.stdout.strip():
        return [Path(p) for p in out.stdout.splitlines()]
    return [p for p in Path(".").rglob("*") if p.is_file() and ".git" not in p.parts]

def main():
    bad = []
    for path in tracked():
        if path.suffix in {".pyc", ".db", ".png", ".jpg"} or not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for name, pat in PATTERNS:
            if pat.search(text):
                bad.append(f"{path}: {name}")
    if bad:
        print("public-safety check FAILED:")
        print("\n".join(bad))
        return 1
    print("public-safety check OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
