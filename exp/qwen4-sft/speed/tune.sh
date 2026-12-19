#!/bin/bash
set -euo pipefail
umask 077
speed=$(cd "$(dirname "$0")" && pwd -P)
source "$(dirname "$speed")/env.sh"
[[ $(hostname | tr '[:upper:]' '[:lower:]') == gpu06-h07-3u-1a ]]
[[ -z $(nvidia-smi --query-compute-apps=pid --format=csv,noheader) ]] || exit 1
name="tune-$(date -u +%Y%m%dT%H%M%SZ)"
run="$here/runs/$name"
mkdir "$run"
cp "$speed"/{qsa_variant.py,tune.py,tile_lists.py} "$run/"
docker run --name "cm-q4-$name" --gpus all --network none --user "$(id -u):$(id -g)" -d --init \
    -v "$run:$run" -v "$overlay/block_v3.py:/opt/block_v3.py:ro" -v "$cache/triton:/cache" -w "$run" \
    -e Q4_FORWARD="${Q4_FORWARD:-0}" -e OMP_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1 -e TRITON_CACHE_DIR=/cache -e HOME=/tmp \
    --entrypoint bash "$image" -c '
      r=0
      for i in {0..7};do
        (mkdir -p "$i";cd "$i";python -Bu ../tune.py /opt/block_v3.py "$i" >../"$i.log" 2>&1) & pids+=($!)
      done
      for pid in "${pids[@]}";do wait "$pid" || r=1;done
      echo "$r" > tune.exit;exit "$r"
    ' > "$run/cid"
printf '%s\n' "$run" > "$here/runs/tune.latest"
printf '%s\n' "$run"
