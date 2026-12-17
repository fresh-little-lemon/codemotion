#!/usr/bin/env bash
set -euo pipefail
umask 077
here=$(cd "$(dirname "$0")" && pwd -P)
tag=${Q4_TAG:-v8b-v2}
work="$here/runs/$tag"
model=${1:?provide the exact Swift vX-timestamp directory name}
[[ "$model" =~ ^v[0-9]+-[0-9]+-[0-9]+$ ]]
dir="${Q4_OUTPUT:-$here/../../output/v8b}/$model"
dir=$(realpath "$dir")
key="$HOME/.config/codemotion/swanlab.token"
job=$(docker inspect --format '{{.Name}}' "$(cat "$work/full/latest.cid")")
job=${job#/}
[[ "$job" == codemotion-q4-"$tag"-full-* && -s "$dir/args.json" && -s "$key" ]]
state="$work/swanlab-$model"
mkdir -p "$state"
docker run -d --restart on-failure:5 --name "cm-metrics-$model" --network host --user "$(id -u):$(id -g)" --read-only \
    --tmpfs /tmp:rw,mode=1777 -e HOME=/tmp -e OMP_NUM_THREADS=1 --gpus all -e NVIDIA_DRIVER_CAPABILITIES=utility \
    -v "$key:/run/secrets/swanlab:ro" -v "$here/metrics.py:/metrics.py:ro" \
    -v "$work/fit.json:/fit.json:ro" -v "$dir:/metrics:ro" -v "$work/full/$job.log:/train.log:ro" \
    -v "$work/full:/job:ro" -e Q4_TAG="$tag" \
    -v "$state:/state" --entrypoint python lwm-swift:qwen4-validated-deps-261208 \
    -Bu /metrics.py "$model" "$job"
