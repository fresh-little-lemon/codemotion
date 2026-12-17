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
legacy=$family/ms-swift-sft/training/assets/image
assets=${Q4_ASSETS:-$v2/training/assets/image}
model=${Q4_MODEL:-/data/data1/lwm_workspace/public/models/Qwen4-35B-A3B}
image=lwm-swift:qwen4-validated-deps-261208
tag=${Q4_TAG:-v8b-v2}
reuse=${Q4_REUSE_TAG:-v8b-tools}
extra=${Q4_EXTRA_REUSE_TAGS:-}
if [[ $tag == v8b-v2 && ( $action == audit || $action == all ) && ! -v Q4_EXTRA_REUSE_TAGS ]]; then
    extra=v8b-compact-source
fi
IFS=, read -r -a other_tags <<< "$extra"
workers=${Q4_WORKERS:-16}
[[ $workers =~ ^[1-9][0-9]*$ && $tag =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || exit 2
[[ $reuse =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ && $tag != "$reuse" ]] || exit 2
work="$here/runs/$tag"
old="$here/runs/$reuse"
[[ ! -e "$work/full/latest.cid" && ! -e "$work/probe/latest.cid" ]] || { echo 'select a fresh Q4_TAG for preprocessing' >&2; exit 2; }
[[ -d $legacy && -f $model/config.json && -f $here/.private/infra/qwen4_moe.py ]] || exit 2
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
    --memory "${Q4_HOST_MEMORY:-96g}" --memory-swap "${Q4_HOST_MEMORY:-96g}"
    --tmpfs /tmp:rw,size=1g --shm-size=2g -w "$work"
    -e NVIDIA_VISIBLE_DEVICES=none -e CUDA_VISIBLE_DEVICES=
    -e HF_HUB_OFFLINE=1 -e USE_HUB_KERNELS=0 -e OPENMAIC_TOOL_TOKEN_MODE=control
    -e TOKENIZERS_PARALLELISM=false -e OMP_NUM_THREADS=1 -e MKL_NUM_THREADS=1 -e OPENBLAS_NUM_THREADS=1
    -e PYTHONPATH=/audit -e Q4_MODEL="$model" -e Q4_DATA="$data" -e Q4_WORKERS="$workers"
    -e Q4_REUSE_TAG="$reuse" -e Q4_ACTION="$action"
    -e Q4_EXTRA_REUSE_TAGS="$extra"
    -e Q4_ASSETS="$assets" -e Q4_LEGACY="$legacy"
    -e HOME="$cache" -e HF_HOME="$cache/hf" -e MODELSCOPE_CACHE="$cache/ms"
    -e HF_MODULES_CACHE="$cache/modules" -e XDG_CACHE_HOME="$cache/xdg"
    --mount "type=bind,src=$model,dst=$model,readonly"
    --mount "type=bind,src=$legacy,dst=$legacy,readonly"
    --mount "type=bind,src=$work,dst=$work"
    --mount "type=bind,src=$here/.private/infra/qwen4_moe.py,dst=/usr/local/lib/python3.12/site-packages/swift/template/templates/qwen4_moe.py,readonly")
for f in prepare.py fit.py check_cache.py check_loss.py q4_runtime.py; do
    flags+=(--mount "type=bind,src=$here/$f,dst=/audit/$f,readonly")
done
for split in train held; do
    for record in "$old/$split.summary.json" "$old/$split.audit.jsonl"; do
        flags+=(--mount "type=bind,src=$record,dst=$record,readonly")
    done
    if [[ $action == check ]]; then
        flags+=(--mount "type=bind,src=$old/full/$split,dst=$old/full/$split,readonly")
    fi
done
for other in "${other_tags[@]}"; do
    [[ $other =~ ^[[:alnum:]][[:alnum:]_.-]*$ && $other != "$tag" && $other != "$reuse" ]] || exit 2
    for split in train held; do
        for record in "$here/runs/$other/$split.summary.json" "$here/runs/$other/$split.audit.jsonl"; do
            [[ -s $record ]] || { echo "missing previous audit $other/$split" >&2; exit 2; }
            flags+=(--mount "type=bind,src=$record,dst=$record,readonly")
        done
    done
done
if [[ $action != check ]]; then flags+=(--mount "type=bind,src=$data,dst=$data,readonly"); fi
if [[ -d $assets && $assets != "$legacy" && $assets != "$data/"* ]]; then
    flags+=(--mount "type=bind,src=$assets,dst=$assets,readonly")
fi
if [[ -n ${Q4_CPUSET:-} ]]; then flags+=(--cpuset-cpus "$Q4_CPUSET"); fi
echo "action=$action tag=$tag reuse=$reuse extra=$extra workers=$workers image=$image log=$run.log" | tee "$run.log"
rc=0
docker run -i "${flags[@]}" --entrypoint nice "$image" -n 17 python3 -B -u - <<'PY' 2>&1 | tee -a "$run.log" || rc=$?
import json
import hashlib
import multiprocessing as mp
import os
from pathlib import Path
import time
import tempfile

import prepare
import fit

os.umask(0o077)
assert not list(Path("/dev").glob("nvidia[0-9]*"))
action=os.environ["Q4_ACTION"]
previous=os.environ["Q4_REUSE_TAG"]
extras=[k for k in os.environ["Q4_EXTRA_REUSE_TAGS"].split(",") if k]
prior=Path.cwd().parent / previous
prepare.setup()


def line_key(raw):
    return hashlib.sha256(raw).hexdigest()


def linked_result(raw, records, new, old, seen):
    # The previous digest must match after reverting the image directory
    # alone, preserving every other byte including supervision flags.
    prefix=os.fsencode(new+"/")
    if new==old or prefix not in raw:
        return None
    previous=records.get(line_key(raw.replace(prefix,os.fsencode(old+"/"))))
    if not previous:
        return None
    row=json.loads(raw)
    images=row.get("images",[])
    if not images or raw.count(prefix)!=len(images):
        return None
    for path in images:
        if not path.startswith(new+"/") or ".." in Path(path).parts:
            return None
        if path not in seen:
            try:
                if not os.path.samefile(path,old+path[len(new):]):
                    return None
            except OSError:
                return None
            seen.add(path)
    return previous


def local_rows(folder, split, encoding, *, keep_overlength=False):
    marker=folder/"encoding.json"
    summary=folder/f"{split}.summary.json"
    report=folder/f"{split}.audit.jsonl"
    if not report.is_file():
        return {}
    version=(json.loads(summary.read_text()).get("encoding") if summary.is_file()
             else json.loads(marker.read_text()) if marker.is_file() else None)
    if version!=encoding:
        return {}
    selected={}
    with report.open("rb") as f:
        for raw in f:
            if not raw.endswith(b"\n"):
                continue
            row=json.loads(raw)
            if row["status"]=="ok" and 0<row.get("length",0)<=prepare.LIMIT:
                selected[row["line_key"]]=row
            elif (keep_overlength and row["status"]=="overlength"
                  and row.get("length",0)>prepare.LIMIT):
                selected[row["line_key"]]=row
    return selected


def enable_incremental():
    root=Path.cwd()
    history=root/".audit-history"
    history.mkdir(exist_ok=True)
    previous_files=[root/f"{split}.{ext}" for split in ("train","held")
                    for ext in ("summary.json","audit.jsonl")]
    previous_files += [root/"fit.json",root/"encoding.json"]
    if any(p.exists() for p in previous_files):
        archive=history/str(time.time_ns())
        archive.mkdir()
        for p in previous_files:
            if p.is_file():
                p.rename(archive/p.name)
    encoding=prepare.encoding_info()
    (root/"encoding.json").write_text(json.dumps(encoding))
    original=prepare.previous_rows

    def reuse(split,tag):
        legacy=original(split,tag)
        records=legacy.copy()
        exact={}
        matches={}
        for name in extras:
            # Additional compact sources qualify by exact JSONL digest only.
            prior_rows=local_rows(root.parent/name,split,encoding,
                                  keep_overlength=name=="v8b-compact-source")
            records.update(prior_rows)
            exact[name]=prior_rows.keys()
            matches[name]=0
        direct={}
        for folder in sorted(history.iterdir()):
            direct.update(local_rows(folder,split,encoding))
        records.update(direct)
        seen=set()
        linked=repeat=oversized=0
        with (prepare.DATA/f"{split}.jsonl").open("rb") as f:
            for raw in f:
                key=line_key(raw)
                if key in records:
                    oversized+=int(records[key]["status"]=="overlength")
                    if key in direct:
                        repeat+=1
                    else:
                        for name in extras:
                            if key in exact[name]:
                                matches[name]+=1
                                break
                    continue
                old=linked_result(raw,legacy,os.environ["Q4_ASSETS"],os.environ["Q4_LEGACY"],seen)
                if old:
                    records[key]=old
                    linked+=1
        print(split,"prior_same_tag",repeat,"linked_rows",linked,"verified_links",len(seen),
              "extra_exact",matches,"reused_overlength",oversized,flush=True)
        return records
    prepare.previous_rows=reuse

for split in ("train","held"):
    metadata=json.loads((prior/f"{split}.summary.json").read_text())
    print(split,"reference rows",metadata["rows"],"same encoding",metadata.get("encoding")==prepare.encoding_info())

if action=="check":
    # Compare the exact old Arrow rows with the existing audit, without writing
    # any sample JSONL or copying the image tree.
    from datasets import load_from_disk
    from check_loss import sample
    with tempfile.TemporaryDirectory() as tmp:
        v1,v2=(Path(tmp)/k for k in ("v1","v2"))
        v1.mkdir()
        v2.mkdir()
        (v1/"x").write_bytes(b"fixture")
        os.link(v1/"x",v2/"x")
        def row(folder,loss=True):
            return json.dumps({"images":[str(folder/"x")],"loss":loss}).encode()
        records={line_key(row(v1)):{"status":"ok"}}
        assert linked_result(row(v2),records,str(v2),str(v1),set())
        assert not linked_result(row(v2,False),records,str(v2),str(v1),set())
        (v2/"x").unlink()
        (v2/"x").write_bytes(b"fixture")
        assert not linked_result(row(v2),records,str(v2),str(v1),set())
        (v2/"encoding.json").write_text('{"revision":1}')
        (v2/"train.audit.jsonl").write_bytes(b'{"line_key":"ok","status":"ok","length":262144}\n'
                b'{"line_key":"long","status":"overlength","length":262145}\n{"unfinished"')
        assert list(local_rows(v2,"train",{"revision":1}))==["ok"]
        assert local_rows(v2,"train",{"revision":1},keep_overlength=True)["long"]["status"]=="overlength"
        assert not local_rows(v2,"train",{"revision":2})
        print("hardlink, loss-change, unrelated copy, partial retry and old-encoding checks passed")
    for split,n in (("train",max(16,prepare.WORKERS*3)),("held",4)):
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
    enable_incremental()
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
