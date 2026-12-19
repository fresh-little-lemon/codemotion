#!/usr/bin/env bash
set -euo pipefail
nvidia-smi --query-gpu=timestamp,index,memory.used,memory.free,utilization.gpu,power.draw --format=csv,noheader,nounits --loop-ms=1000 > "$2/gpu.csv" &
meter=$!
trap 'kill "$meter" 2>/dev/null || true' EXIT
docker wait "$1"
