#!/usr/bin/env bash
set -euo pipefail
umask 077
speed=$(cd "$(dirname "$0")" && pwd -P)
here=$(dirname "$speed")
dir=$1
[[ "$dir" == "$here"/runs/speed-* && -s $dir/cid ]]
state="$dir/swanlab"
name=$(basename "$dir")
secret="$HOME/.config/codemotion/swanlab.token"
[[ -s "$secret" ]]
until compgen -G "$dir/output/v*/args.json" >/dev/null; do
    [[ ! -s "$dir/train.exit" ]] || exit 1
    sleep 3
done
output=("$dir"/output/v*)
[[ ${#output[@]} == 1 && -f $dir/train.log ]]
mkdir -p "$state"
docker run -d --restart on-failure:4 --name "cm-metrics-$name" --network host --user "$(id -u):$(id -g)" --read-only \
    --tmpfs /tmp:rw,mode=1777 -e HOME=/tmp -e OMP_NUM_THREADS=1 --gpus all -e NVIDIA_DRIVER_CAPABILITIES=utility \
    -v "$secret:/run/secrets/swanlab:ro" -v "$here/metrics.py:/metrics.py:ro" -v "$speed/swan.py:/swan.py:ro" \
    -v "$here/runs/v8b-v2/fit.json:/fit.json:ro" -v "${output[0]}:/metrics:ro" -v "$dir/train.log:/train.log:ro" \
    -v "$dir:/job:ro" -e Q4_TAG="v8b-v2-$name" -v "$state:/state" \
    --entrypoint python lwm-swift:qwen4-validated-deps-261208 -Bu /swan.py "$name" train
