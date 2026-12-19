#!/usr/bin/env bash
# The same private full-training overlays run in both the stress probe and the final job.
set -euo pipefail
stage=${1:-}
if [[ $stage != full && $stage != probe ]] || [[ ${2:-} != '' && ${2:-} != --dry-run ]] || (( $# > 2 )); then
    echo 'usage: bash launch.sh probe|full [--dry-run]' >&2
    exit 2
fi
source "$(dirname "$0")/env.sh"
folder="$work/$stage"
batch=$(python3 - "$stage" "$data" <<'PY'
import json
import sys
from pathlib import Path

stage, data = sys.argv[1:]
plan = json.loads(Path("fit.json").read_text())
for split in ("train",):
    source = plan["sources"][split]
    path = (Path(data) / f"{split}.jsonl").resolve()
    st = path.stat()
    if source != dict(path=str(path), size=st.st_size, mtime_ns=st.st_mtime_ns):
        raise SystemExit(f"{split} changed after audit; refresh audit and fit")
    if not (Path(stage) / split / "state.json").is_file():
        raise SystemExit(f"missing {stage}/{split} Swift cache")
    groups = json.loads((Path(stage) / f"{split}.bins").read_text())
    info = plan[stage][split]
    assert len(groups) == info["packs"] == info["steps"] * plan[stage]["global_batch_size"]
    assert sorted(i for g in groups for i in g) == list(range(info["rows"]))
    print(f"{stage} {split}: {info['rows']} rows, {info['packs']} packs, {info['steps']} steps", file=sys.stderr)
print(plan[stage]["global_batch_size"])
PY
)
plugins=("$here/q4_runtime.py" "$here/memory.py")
module_path=$here
profile=${Q4_ACCEL:-auto}
if [[ $profile == auto ]]; then
    profile=off
    if [[ ${stage} == full && ${HOSTNAME,,} == gpu06-h07-3u-1a && $model == /data/data1/lwm_workspace/public/models/Qwen4-35B-A3B ]]; then
        profile=h800
    fi
fi
if [[ $profile == h800 ]]; then
    [[ ${HOSTNAME,,} == gpu06-h07-3u-1a && $batch == 5 ]] || { echo "H5 with global batch 5 required" >&2; exit 1; }
    # Keep the private overlays tied to the run. The benchmark's stop/save hooks
    # and synthetic probes never enter the production command.
    snapshot=$(mktemp -d "$folder/accel.XXXXXXXX")
    python3 "$here/train_only.py" "$overlay/base_fullj.py" "$snapshot/base_train_only.py"
    python3 "$here/speed/memory_policy.py" "$snapshot/base_train_only.py" "$overlay/q4_full.py" "$snapshot"
    cp "$here"/speed/{plugin,rank_locality,accelerate_qsa,bitmap,tile_lists,qsa_variant,select_exact,reuse_attention,residual_streams}.py "$snapshot/"
    flags+=(-v "$snapshot/base_lean.py:$site/swift/megatron/trainers/base.py:ro"
        -v "$snapshot/layers_lean.py:$site/mcore_bridge/model/gpts/qwen4_exp.py:ro"
        -e Q4_RESULT="$snapshot" -e Q4_SPEED=a_b_c_d_e_f_g_h_i_j_l)
    plugins+=("$snapshot/plugin.py")
    module_path=$here:$snapshot
elif [[ $profile == off ]]; then
    python3 "$here/train_only.py" "$overlay/base_fullj.py" "$work/base_train_only.py"
    flags+=(-v "$work/base_train_only.py:$site/swift/megatron/trainers/base.py:ro")
    mount_overlay q4_full.py mcore_bridge/model/gpts/qwen4_exp.py
else
    echo 'Q4_ACCEL must be auto, h800 or off' >&2; exit 2
fi
mount_overlay qwen3_next_v4.py mcore_bridge/model/gpts/qwen3_next.py
mount_overlay idx_v3.py mcore_bridge/model/modules/qsa_indexer.py
mount_overlay block_v3.py mcore_bridge/model/modules/kernels/qsa_block_sparse_attn.py
mount_overlay gpt_chunk.py mcore_bridge/model/gpt_model.py
mount_overlay qsa_v3.py mcore_bridge/model/modules/kernels/qsa_kernels.py
mount_overlay random_leaf.py megatron/core/tensor_parallel/random.py
warmup=0.05
if [[ $stage == probe ]]; then
    out="$folder/output"
    warmup=0
else
    flags+=(-v "$out:$out")
fi
stamp=$(date -u +%Y%m%dT%H%M%SZ)
name="codemotion-q4-$tag-$stage-$stamp"
port=${Q4_PORT:-29877}
args=(sft --model "$model" --model_type qwen4_moe --tuner_type full --bf16 true
    --freeze_vit true --freeze_aligner true --freeze_llm false --mtp_num_layers 0
    --external_plugins "${plugins[@]}"
    --dataloader_num_workers 1 --dataloader_pin_memory false
    --dataloader_prefetch_factor 1 --dataloader_persistent_workers false
    --cached_dataset "$folder/train"
    --split_dataset_ratio 0 --dataset_num_proc 12 --dataset_shuffle false --load_from_cache_file false
    --max_length 262144 --packing true --packing_length 262144 --packing_num_proc 1
    --truncation_strategy delete --strict true --enable_thinking true --loss_scale default
    --disable_ignore_empty_think true --preserve_thinking true --padding_free true
    --tensor_model_parallel_size 8 --pipeline_model_parallel_size 1 --expert_model_parallel_size 8
    --context_parallel_size 1 --expert_tensor_parallel_size 1 --sequence_parallel true
    --micro_batch_size 1 --global_batch_size "$batch" --recompute_granularity none
    --nccl_comm_warmup true --cross_entropy_loss_fusion true --cross_entropy_fusion_impl te
    --optimizer_cpu_offload true --optimizer_offload_fraction 1.0 --use_distributed_optimizer true
    --calculate_per_token_loss true --attention_backend flash
    --lr 3e-5 --min_lr 1e-7 --weight_decay 0.01 --lr_decay_style cosine --lr_warmup_fraction "$warmup"
    --num_train_epochs 1 --seed 20261214 --save_steps "${Q4_SAVE_STEPS:-240}" --save_total_limit 2
    --save_safetensors true --no_save_optim true --eval_steps 0 --eval_iters 0
    --logging_steps 1 --report_to print --output_dir "$out" --add_version true)
command=(docker run -d --name "$name" --gpus all --network host --ulimit memlock=-1 "${flags[@]}"
    -e NPROC_PER_NODE=8 -e NNODES=1 -e NODE_RANK=0 -e MASTER_ADDR=127.0.0.1 -e MASTER_PORT="$port"
    -e Q4_GBS="$batch" -e Q4_RUN="$name" -e Q4_UNIFORM_PINNED=1 -e Q4_TIMING=1
    -e PYTHONPATH="$module_path"
    -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True -e NGRAM_EMBEDDING_CPU_OFFLOAD=1 -e PLE_CPU_OFFLOAD=1
    -e FLASHINFER_WORKSPACE_BASE="$cache/fi" -e TRITON_CACHE_DIR="$cache/triton"
    -e CUDA_CACHE_PATH="$cache/cuda" -e TORCH_EXTENSIONS_DIR="$cache/extensions" -e TILELANG_CACHE_DIR="$cache/tl"
    --entrypoint bash "$image" -c '
        set -uo pipefail
        umask 077
        megatron "$@" 2>&1 | tee "$Q4_RUN.log"
        rc=$?
        echo "$rc" > "$Q4_RUN.exit"
        exit "$rc"
    ' train "${args[@]}")
if [[ ${2:-} == --dry-run ]]; then
    printf '%q ' "${command[@]}"
    printf '\n'
    exit 0
fi
busy=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader)
[[ -z $busy ]] || { echo 'GPU compute processes are already active on the host' >&2; exit 1; }
mkdir -p "$out"
printf '%q ' "${command[@]}" > "$folder/$name.command"
cid=$("${command[@]}")
echo "$cid" > "$folder/$name.cid"
echo "$cid" > "$folder/latest.cid"
echo "container=$name cid=$cid output=$out log=$folder/$name.log"
