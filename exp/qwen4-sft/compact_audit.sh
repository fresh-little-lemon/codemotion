#!/usr/bin/env bash
# CPU-only v8b v2 preparation. This file never starts training.
set -euo pipefail
umask 077
action=${1:-check}
case "$action" in check|audit|fit|all) ;; *) echo 'usage: bash compact_audit.sh [check|audit|fit|all]' >&2; exit 2;; esac
[[ $# -le 1 ]] || exit 2
here=$(cd "$(dirname "$0")" && pwd -P)
root=$(cd "$here/../.." && pwd -P)
family="$root/data/deepseek-v41-flash-1214/v8b"
v2="$family/ms-swift-sft-v2"
data=${Q4_DATA:-$v2/training}
if [[ -z ${Q4_DATA:-} && ! -f $data/train.jsonl && -f $v2/train.jsonl ]]; then data=$v2; fi
assets=${Q4_ASSETS:-$family/ms-swift-sft/training/assets/image}
model=${Q4_MODEL:-/data/data1/lwm_workspace/public/models/Qwen4-35B-A3B}
image=lwm-swift:qwen4-validated-deps-261208
tag=${Q4_TAG:-v8b-v2}
reuse=${Q4_REUSE_TAG:-v8b-tools}
workers=${Q4_WORKERS:-8}
[[ $workers =~ ^[1-9][0-9]*$ && $tag =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || exit 2
[[ $reuse =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ && $tag != "$reuse" ]] || exit 2
work="$here/runs/$tag"
old="$here/runs/$reuse"
[[ ! -e "$work/full/latest.cid" && ! -e "$work/probe/latest.cid" ]] || { echo 'select a fresh Q4_TAG for preprocessing' >&2; exit 2; }
[[ -d $assets && -f $model/config.json && -f $here/.private/infra/qwen4_moe.py ]] || exit 2
for split in train held; do
    [[ -s $old/$split.summary.json && -s $old/$split.audit.jsonl ]] || { echo "missing $split prior audit" >&2; exit 2; }
    if [[ $action != check && ! -s $data/$split.jsonl ]]; then
        echo "missing v2 $split.jsonl" >&2
        exit 2
    fi
done
mkdir -p "$work/.cache"
exec 9>"$work/.compact.lock"
flock -n 9 || { echo "another preparation owns $tag" >&2; exit 1; }
run="$work/compact-$action-$(date -u +%Y%m%dT%H%M%SZ)-$$"
cache="$work/.cache"
flags=(--rm --pull never --read-only --network none --runtime=nvidia
    --user "$(id -u):$(id -g)" --cpus "$workers" --cpu-shares 64
    --memory "${Q4_HOST_MEMORY:-72g}" --memory-swap "${Q4_HOST_MEMORY:-72g}"
    --tmpfs /tmp:rw,size=1g --shm-size=2g -w "$work"
    -e NVIDIA_VISIBLE_DEVICES=none -e CUDA_VISIBLE_DEVICES=
    -e HF_HUB_OFFLINE=1 -e USE_HUB_KERNELS=0 -e OPENMAIC_TOOL_TOKEN_MODE=control
    -e TOKENIZERS_PARALLELISM=false -e OMP_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1
    -e PYTHONPATH=/audit -e Q4_MODEL="$model" -e Q4_DATA="$data" -e Q4_WORKERS="$workers"
    -e Q4_REUSE_TAG="$reuse" -e Q4_ACTION="$action"
    -e HOME="$cache" -e HF_HOME="$cache/hf" -e MODELSCOPE_CACHE="$cache/ms"
    -e HF_MODULES_CACHE="$cache/modules" -e XDG_CACHE_HOME="$cache/xdg"
    --mount "type=bind,src=$model,dst=$model,readonly"
    --mount "type=bind,src=$assets,dst=$assets,readonly"
    --mount "type=bind,src=$old,dst=$old,readonly"
    --mount "type=bind,src=$work,dst=$work"
    --mount "type=bind,src=$here/.private/infra/qwen4_moe.py,dst=/usr/local/lib/python3.12/site-packages/swift/template/templates/qwen4_moe.py,readonly")
for f in prepare.py fit.py check_cache.py check_loss.py q4_runtime.py; do
    flags+=(--mount "type=bind,src=$here/$f,dst=/audit/$f,readonly")
done
if [[ $action != check ]]; then flags+=(--mount "type=bind,src=$data,dst=$data,readonly"); fi
if [[ -n ${Q4_CPUSET:-} ]]; then flags+=(--cpuset-cpus "$Q4_CPUSET"); fi
echo "action=$action tag=$tag reuse=$reuse workers=$workers image=$image log=$run.log" | tee "$run.log"
rc=0
docker run -i "${flags[@]}" --entrypoint nice "$image" -n 17 python3 -B -u - <<'PY' 2>&1 | tee -a "$run.log" || rc=$?
import json
import multiprocessing as mp
import os
from pathlib import Path
import time

import prepare
import fit

os.umask(0o077)
assert not list(Path("/dev").glob("nvidia[0-9]*"))
action=os.environ["Q4_ACTION"]
previous=os.environ["Q4_REUSE_TAG"]
prior=Path.cwd().parent / previous
prepare.setup()
for split in ("train","held"):
    metadata=json.loads((prior/f"{split}.summary.json").read_text())
    print(split,"reference rows",metadata["rows"],"same encoding",metadata.get("encoding")==prepare.encoding_info())

if action=="check":
    # Compare the exact old Arrow rows with the existing audit, without writing
    # any sample JSONL or copying the image tree.
    from datasets import load_from_disk
    from check_loss import sample
    for split,n in (("train",16),("held",4)):
        saved=prepare.previous_rows(split,previous)
        assert saved, "unable to reuse the selected reference encoding"
        expected={r["row"]:r for r in saved.values() if r["row"]<n}
        prepare.dataset=load_from_disk(str(prior/"full"/split))
        start=time.monotonic()
        with mp.get_context("fork").Pool(min(n,prepare.WORKERS)) as pool:
            actual=pool.map(prepare.measure,range(n))
        seconds=time.monotonic()-start
        for i,r in enumerate(actual):
            assert r["status"]=="ok" and all(expected[i][k]==v for k,v in r.items()), (split,i,r["status"])
        total=sum(r["length"] for r in actual)
        print("reference_check",split,"rows",len(actual),"tokens",total,
              "images",sum(r["images"] for r in actual),"seconds",round(seconds,2),"tok_s",round(total/seconds))
    prepare.template.max_length=None
    example=sample(False)
    example["messages"][-1]["content"]="A short summary of the work so far."
    prepare.dataset=[example]
    r=prepare.measure(0)
    assert r["status"]=="ok" and r["targets"]==1 and r["masked_turns"]==1 and r["calls"]==0, r["status"]
    example["messages"][1]["content"]=" example"*(prepare.LIMIT+1000)
    large=prepare.measure(0)
    assert large["status"]=="overlength" and large["length"]>prepare.LIMIT
    print("compact_check",r["targets"],r["masked_turns"],r["labels"],"overlength",large["length"])
    raise SystemExit(0)

if action in ("audit","all"):
    Path("fit.json").unlink(missing_ok=True)
    passed=[prepare.audit(split,None,previous) for split in ("train","held")]
    if not all(passed):
        raise SystemExit(1)
if action in ("fit","all"):
    for split in ("train","held"):
        record=json.loads(Path(f"{split}.summary.json").read_text())
        if record.get("encoding")!=prepare.encoding_info():
            raise ValueError("template or processor changed after audit")
    fit.prepare(prepare.template,prepare.DATA,prepare.load,prepare.fingerprint,prepare.LIMIT,5,True)
PY
printf '%s\n' "$rc" > "$run.exit"
exit "$rc"
