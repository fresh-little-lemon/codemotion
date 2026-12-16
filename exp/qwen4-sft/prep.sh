#!/usr/bin/env bash
set -euo pipefail
stage=
source "$(dirname "$0")/env.sh"
workers=${Q4_WORKERS:-16}
[[ $workers =~ ^[1-9][0-9]*$ ]] || exit 2
log="$work/prep-$(date -u +%Y%m%dT%H%M%SZ)-$$"
echo "run=$work data=$data image=$image workers=$workers log=$log.log" | tee "$log.log"
# Expose driver libraries required by transformer_engine, with no GPU devices.
rc=0
docker run --rm --runtime=nvidia -e NVIDIA_VISIBLE_DEVICES=none -e CUDA_VISIBLE_DEVICES= \
    --network none --cpus "$workers" -e Q4_WORKERS="$workers" "${flags[@]}" \
    --entrypoint python3 "$image" -u "$here/prepare.py" "$@" 2>&1 | tee -a "$log.log" || rc=$?
echo "$rc" > "$log.exit"
exit "$rc"
