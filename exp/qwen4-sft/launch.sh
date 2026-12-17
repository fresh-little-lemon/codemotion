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
python3 "$here/train_only.py" "$overlay/base_fullj.py" "$work/base_train_only.py"
flags+=(-v "$work/base_train_only.py:$site/swift/megatron/trainers/base.py:ro")
mount_overlay qwen3_next_v4.py mcore_bridge/model/gpts/qwen3_next.py
mount_overlay q4_full.py mcore_bridge/model/gpts/qwen4_exp.py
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
    --external_plugins "$here/q4_runtime.py" "$here/memory.py"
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
    -e PYTHONPATH="$here"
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
