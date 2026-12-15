#!/bin/bash
# Run gate 0 over a batch output locally. Usage: run_gate0.sh <batch_out_dir> <clips_dir> <result_dir> [parallel] [extra gate0 args]
# batch_out_dir = .../output/claude_code/deepseek-v4.1-flash  (has workspace/<item>/ and whitebox/<item>.mp4)
set -uo pipefail
OUTD=${1:?}; CLIPS=${2:?}; RES=${3:?}; PAR=${4:-6}; shift 4 || true; EXTRA="$*"
KIT=$(cd -- "$(dirname -- "$0")/.." && pwd)
IMG=${CODEMOTION_IMAGE:-codemotion:v8c-fps}
mkdir -p "$RES"
ls "$OUTD/whitebox" | sed 's/\.mp4$//' > "$RES/items.txt"
run_one() {
  item=$1; clip=${item##*__}
  [ -s "$RES/$item.json" ] && return 0
  docker run --rm --runtime runc --network none --cpus 6 --shm-size 2g \
    -v "$OUTD/workspace/$item:/ws:ro" -v "$CLIPS/$clip.mp4:/ref.mp4:ro" -v "$OUTD/whitebox/$item.mp4:/wb.mp4:ro" \
    -v "$KIT/tools:/kit:ro" -v "$KIT/src:/src:ro" -v "$RES:/out" \
    --entrypoint python3 "$IMG" /kit/gate0.py --ws /ws --ref /ref.mp4 --whitebox /wb.mp4 --out "/out/$item.json" $EXTRA \
    > "$RES/$item.log" 2>&1
  echo "$item $(tail -1 "$RES/$item.log" | cut -c1-120)"
}
export -f run_one; export OUTD CLIPS RES KIT IMG EXTRA
xargs -a "$RES/items.txt" -P "$PAR" -I{} bash -c 'run_one {}'
echo DONE
