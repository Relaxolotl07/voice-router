#!/bin/bash
# Everything hey-claude training needs from Hugging Face, resumable and idempotent. Runs in WSL because Windows got
# TLS resets from huggingface.co on 2026-09-29 while WSL did not. Writes into C:\Users\Its4a\wake-train\data.
set -u
D=/mnt/c/Users/Its4a/wake-train/data
HF=https://huggingface.co/datasets
mkdir -p "$D/mit_rirs" "$D/audioset_parquet"

fetch() {  # url, out, expected size in bytes; skips a finished file and one another curl is already writing
  local url=$1 out=$2 want=$3
  if [ -f "$out" ] && [ "$(stat -c %s "$out")" = "$want" ]; then return 0; fi
  if pgrep -f -- "-o $out" >/dev/null; then
    echo "waiting on the curl already writing $(basename "$out")"
    while pgrep -f -- "-o $out" >/dev/null; do sleep 10; done
  fi
  for i in 1 2 3 4 5 6; do
    curl -sL -C - --retry 10 --retry-all-errors -o "$out" "$url"
    [ "$(stat -c %s "$out" 2>/dev/null)" = "$want" ] && { echo "ok $(basename "$out")"; return 0; }
    echo "retry $i $(basename "$out")"; sleep 20
  done
  echo "FAILED $(basename "$out")"; return 1
}

fetch "$HF/davidscripka/openwakeword_features/resolve/main/validation_set_features.npy" "$D/validation_set_features.npy" 184836608
for p in 00 01; do
  url="$HF/agkphysics/AudioSet/resolve/main/data/bal_train/$p.parquet"
  size=$(curl -sIL --max-time 30 "$url" | grep -i '^content-length' | tail -1 | tr -dc 0-9)
  fetch "$url" "$D/audioset_parquet/$p.parquet" "$size"
done
n=$(ls "$D/mit_rirs" | wc -l)
if [ "$n" -lt 272 ]; then
  curl -s --max-time 60 "https://huggingface.co/api/datasets/davidscripka/MIT_environmental_impulse_responses/tree/main/16khz" \
    | python3 -c 'import json,sys; [print(f["path"]) for f in json.load(sys.stdin) if f["type"]=="file"]' \
    | while read -r f; do
        out="$D/mit_rirs/$(basename "$f")"
        [ -s "$out" ] || curl -sL --retry 5 -o "$out" "$HF/davidscripka/MIT_environmental_impulse_responses/resolve/main/$f"
      done
  echo "rirs $(ls "$D/mit_rirs" | wc -l)"
fi
fetch "$HF/davidscripka/openwakeword_features/resolve/main/openwakeword_features_ACAV100M_2000_hrs_16bit.npy" \
  "$D/openwakeword_features_ACAV100M_2000_hrs_16bit.npy" 17280000128
echo "DOWNLOADS DONE"
