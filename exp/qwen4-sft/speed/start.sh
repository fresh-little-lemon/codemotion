#!/usr/bin/env bash
# H5 only. Same input order, optimizer schedule and 256K pack boundary as v2.
set -euo pipefail
umask 077
[[ $(hostname | tr '[:upper:]' '[:lower:]') == gpu06-h07-3u-1a ]]
mode=$1
steps=$2
[[ $mode =~ ^[a-z0-9_]+$ && $steps =~ ^[1-9][0-9]*$ ]]
speed=$(cd "$(dirname "$0")" && pwd -P)
here=$(dirname "$speed")
export Q4_TAG=v8b-v2
stage=full
source "$here/env.sh"
folder="$work/full"
tag="speed-$mode-$(date -u +%Y%m%dT%H%M%SZ)"
run="$here/runs/$tag"
name="cm-q4-$tag"
mkdir -p "$run"
cp "$folder/train.bins" "$run/train.bins"
cp "$speed/bench.py" "$run/bench.py"
if [[ "_${mode}_" == *_live_* ]]; then
    cp "$speed/plugin.py" "$run/plugin.py"
fi
for file in accelerate_qsa.py bitmap.py reuse_attention.py select_exact.py muon_runtime.py tile_lists.py memory_policy.py qsa_variant.py residual_streams.py rank_locality.py; do
    if [[ -s "$speed/$file" ]]; then cp "$speed/$file" "$run/"; fi
done
if [[ "_${mode}_" == *_g_* ]]; then
    python3 "$speed/memory_policy.py" "$work/base_train_only.py" "$overlay/q4_full.py" "$run"
    flags+=(-v "$run/base_lean.py:$site/swift/megatron/trainers/base.py:ro")
    flags+=(-v "$run/layers_lean.py:$site/mcore_bridge/model/gpts/qwen4_exp.py:ro")
else
    flags+=(-v "$work/base_train_only.py:$site/swift/megatron/trainers/base.py:ro")
    mount_overlay q4_full.py mcore_bridge/model/gpts/qwen4_exp.py
fi
mount_overlay qwen3_next_v4.py mcore_bridge/model/gpts/qwen3_next.py
mount_overlay idx_v3.py mcore_bridge/model/modules/qsa_indexer.py
mount_overlay block_v3.py mcore_bridge/model/modules/kernels/qsa_block_sparse_attn.py
mount_overlay gpt_chunk.py mcore_bridge/model/gpt_model.py
mount_overlay qsa_v3.py mcore_bridge/model/modules/kernels/qsa_kernels.py
mount_overlay random_leaf.py megatron/core/tensor_parallel/random.py
# Read the released training arguments without writing the old run or the model.
mapfile -t args < <(python3 - "$run" "$mode" <<'PY'
import json,sys,subprocess
from pathlib import Path
run,mode=Path(sys.argv[1]),sys.argv[2]
args=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .Config.Cmd}}','codemotion-q4-v8b-v2-full-20261217T081424Z']))
args=args[args.index('sft'):]
args[args.index('--output_dir')+1]=str(run/'output')
if "live" in mode.split("_"):
    args.insert(args.index('--dataloader_num_workers'),str(run/'plugin.py'))
args.insert(args.index('--dataloader_num_workers'),str(run/'bench.py'))
if "muon" in mode.split('_'):
    args[args.index("--optimizer_cpu_offload")+1]='false'
    args[args.index("--use_distributed_optimizer")+1]='false'
print(*args,sep='\n')
PY
)
[[ ${args[0]} == sft && ${args[-2]} == --add_version ]]
flags+=(-v "$run:$run" -w "$run")
if [[ "_${mode}_" == *_muon_* ]]; then
  args+=(--optimizer muon --muon_fp32_matmul_prec high --muon_tp_mode blockwise)
fi
if [[ "_${mode}_" == *_m_* ]]; then
  args+=(--moe_shared_expert_overlap true)
fi
if [[ "_${mode}_" == *_n_* ]]; then
  args+=(--moe_permute_fusion true)
fi
alloc=expandable_segments:True
if [[ "_${mode}_" == *_p_* ]]; then
  alloc+=,pinned_use_cuda_host_register:True,pinned_num_register_threads:8,pinned_use_background_threads:True
fi
[[ -z $(nvidia-smi --query-compute-apps=pid --format=csv,noheader) ]] || { echo "H5 in use" >&2; exit 1; }
cmd=(docker run -d --init --name "$name" --gpus all --network host --ulimit memlock=-1 "${flags[@]}"
    -e NPROC_PER_NODE=8 -e NNODES=1 -e NODE_RANK=0 -e MASTER_ADDR=127.0.0.1 -e MASTER_PORT=29877
    -e Q4_GBS=5 -e Q4_RUN="$name" -e Q4_UNIFORM_PINNED=1 -e Q4_TIMING=1
    -e Q4_SPEED="$mode" -e Q4_STEPS="$steps" -e Q4_RESULT="$run"
    -e Q4_INDUCTOR_SEED="$cache/inductor-q4-h800"
    -e PYTHONPATH="$here:$run" -e PYTHONDONTWRITEBYTECODE=1
    -e PYTORCH_CUDA_ALLOC_CONF="$alloc" -e NGRAM_EMBEDDING_CPU_OFFLOAD=1 -e PLE_CPU_OFFLOAD=1
    -e FLASHINFER_WORKSPACE_BASE="$cache/fi" -e TRITON_CACHE_DIR="$cache/triton"
    -e CUDA_CACHE_PATH="$cache/cuda" -e TORCH_EXTENSIONS_DIR="$cache/extensions" -e TILELANG_CACHE_DIR="$cache/tl"
    --entrypoint bash "$image" -c '
        set -uo pipefail
        umask 077
        if [[ "_${Q4_SPEED}_" == *_k_* ]]; then
            export TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor_uid_$(id -u)
            mkdir -p "$TORCHINDUCTOR_CACHE_DIR"
            if [[ -d "$Q4_INDUCTOR_SEED" ]]; then
                cp -r "$Q4_INDUCTOR_SEED/." "$TORCHINDUCTOR_CACHE_DIR/" || exit 1
            fi
        fi
        megatron "$@" 2>&1 | tee train.log
        rc=$?
        echo "$rc" > train.exit
        exit "$rc"
    ' train "${args[@]}")
printf '%q ' "${cmd[@]}" > "$run/command"
cid=$("${cmd[@]}")
printf '%s\n' "$cid" > "$run/cid"
printf '%s\n' "$run" > "$here/runs/speed.latest"
nohup bash "$speed/gpu.sh" "$cid" "$run" > "$run/meter.log" 2>&1 < /dev/null &
nohup bash "$speed/swan.sh" "$run" > "$run/swan-launch.log" 2>&1 < /dev/null &
printf 'run=%s name=%s cid=%s\n' "$run" "$name" "$cid"
