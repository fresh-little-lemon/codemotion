#!/usr/bin/env bash
# Shared runtime settings. The private overlays stay outside Git.
set -euo pipefail
umask 077
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
root=$(cd "$here/../.." && pwd -P)
data=${Q4_DATA:-$root/data/deepseek-v41-flash-1214/v8b/ms-swift-sft-v2/training}
model=${Q4_MODEL:-/data/data1/lwm_workspace/public/models/Qwen4-35B-A3B}
out=${Q4_OUTPUT:-$root/output/v8b}
image=lwm-swift:qwen4-validated-deps-261208
overlay=$here/.private/infra
site=/usr/local/lib/python3.12/site-packages
cache=$here/cache
tag=${Q4_TAG:-v8b-v2}
[[ $tag =~ ^[[:alnum:]][[:alnum:]_.-]*$ ]] || { echo "invalid Q4_TAG" >&2; exit 2; }
work=$here/runs/$tag
mkdir -p "$work" "$cache"/{cuda,extensions,triton,fi,tl,modules,hf,ms,xdg}
cd "$work"
mount_overlay() {
    local source="$overlay/$1" dest="$site/$2"
    [[ -s $source ]] || { echo "missing private overlay: $1" >&2; exit 2; }
    flags+=(-v "$source:$dest:ro")
}
flags=(--pull never --user "$(id -u):$(id -g)" --ipc host -w "$work${stage:+/$stage}"
    -v "$here:$here:ro" -v "$work:$work" -v "$cache:$cache"
    --mount "type=bind,src=$model,dst=$model,readonly"
    -e Q4_DATA="$data" -e Q4_MODEL="$model"
    -e OPENMAIC_TOOL_TOKEN_MODE=control -e HF_HUB_OFFLINE=1 -e USE_HUB_KERNELS=0
    -e TOKENIZERS_PARALLELISM=false -e HF_HOME="$cache/hf" -e XDG_CACHE_HOME="$cache/xdg"
    -e MODELSCOPE_CACHE="$cache/ms" -e HF_MODULES_CACHE="$cache/modules" -e HOME="$cache"
    -e OMP_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1)
if [[ "$data" != "$work" ]]; then
    flags+=(--mount "type=bind,src=$data,dst=$data,readonly")
fi
if [[ -n ${Q4_ASSETS:-} ]]; then
    flags+=(--mount "type=bind,src=$Q4_ASSETS,dst=$Q4_ASSETS,readonly")
fi
mount_overlay qwen4_moe.py swift/template/templates/qwen4_moe.py
