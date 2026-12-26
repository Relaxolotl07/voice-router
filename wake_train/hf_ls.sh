#!/bin/bash
# list files (and sizes) of HF datasets, from WSL (Windows got TLS resets from huggingface.co on 2026-09-29)
for r in "$@"; do
  echo "== $r"
  curl -s --max-time 30 "https://huggingface.co/api/datasets/$r/tree/main?recursive=true" | python3 -c '
import json, sys
d = json.load(sys.stdin)
if isinstance(d, dict):
    print(d); sys.exit()
files = [f for f in d if f["type"] == "file"]
for f in files[:12]:
    print(" ", f["path"], round(f.get("size", 0) / 1e6, 1), "MB")
print(" ", len(files), "files,", round(sum(f.get("size", 0) for f in files) / 1e9, 2), "GB total")
'
done
