"""Measure Qwen4 training examples on CPU with the same Swift template used by Megatron."""
import argparse
import hashlib
import json
import multiprocessing as mp
import os
import re
import time
from collections import Counter
from itertools import chain, islice
from pathlib import Path

import numpy as np
from swift.dataset import load_dataset
from swift.model import get_processor
from swift.template import get_template

LIMIT = 262144
DATA = Path(os.environ["Q4_DATA"])
WORKERS = int(os.environ["Q4_WORKERS"])
template = None
dataset = None


def setup():
    global template
    processor = get_processor(os.environ["Q4_MODEL"], model_type="qwen4_moe")
    template = get_template(processor, template_type="qwen4_moe", max_length=LIMIT,
                            loss_scale="default", preserve_thinking=True,
                            padding_free=True, enable_thinking=True)
    template.set_mode("train")
    assert template._get_effort() == "high"
    assert template.image_token_id == 248056
    assert template.tokenizer.convert_tokens_to_ids("<tool_call>") == 248058
    assert template.tokenizer.convert_tokens_to_ids("</tool_call>") == 248059


def load(path, count, cached=False):
    ds, _ = load_dataset([str(path.absolute())], split_dataset_ratio=0, shuffle=False,
                         num_proc=min(4, WORKERS, count), strict=True, load_from_cache_file=cached)
    if len(ds) != count:
        raise ValueError(f"Swift loaded {len(ds)} of {count} lines in {path}")
    return ds


def measure(i):
    result = {"row": i}
    try:
        row = dataset[i]
        example = template.encode(row)
        ids = np.asarray(example["input_ids"], dtype=np.int32)
        labels = np.asarray(example["labels"], dtype=np.int32)
        n = len(ids)
        result["length"] = n
        assert n == len(labels) > 0 and labels[0] == -100, "length_or_initial_mask"
        # Swift expands structured calls to canonical tool_call messages on load.
        # The Qwen4 renderer folds them back into the corresponding assistant.
        messages = template._merge_tool_calls(row["messages"])
        # The extra initial system frame contains reasoning effort and tool schemas.
        frames = np.flatnonzero(ids == template.tokenizer.convert_tokens_to_ids("<|im_start|>"))
        ends = np.flatnonzero(ids == template._im_end_id)
        assert len(frames) == len(ends) == len(messages) + 1, "message_count"
        result["offsets"] = frames[1:].tolist() + [n]
        opens = np.flatnonzero(ids == template._think_o_id)
        closes = np.flatnonzero(ids == template._think_c_id)
        assistants = [(k, m) for k, m in enumerate(messages, 1) if m["role"] == "assistant"]
        assert len(opens) == len(closes) == len(assistants), "think_count"
        expected = np.full(n, -100, dtype=np.int32)
        targets = calls = think_tokens = think_turns = 0
        for (k, msg), a, b in zip(assistants, opens, closes, strict=True):
            assert frames[k] < a < b < ends[k], "think_frame"
            assert type(msg.get("loss")) is bool, "missing_loss"
            if not msg["loss"]:
                continue
            targets += 1
            calls += len(msg.get("tool_calls") or [])
            text = msg.get("content") or ""
            reason = ""
            if text.startswith("<think>"):
                prefix, sep, _ = text.partition("</think>")
                assert sep, "unclosed_think"
                reason = prefix[7:].strip()
            assert template._data_ids(reason) == labels[a+1:b].tolist(), "think_mismatch"
            think_turns += int(bool(reason))
            think_tokens += int(b - a - 1)
            expected[a+1:ends[k]+1] = ids[a+1:ends[k]+1]
        assert targets and np.any(labels != -100), "no_supervision"
        assert np.array_equal(expected, labels), "response_mask"
        assert np.count_nonzero(labels == 248058) == calls == np.count_nonzero(labels == 248059), "tool_mask"
        images = len(row.get("images") or [])
        image_positions = ids == template.image_token_id
        image_tokens = int(np.sum(image_positions))
        assert not np.any(labels[image_positions] != -100), "image_mask"
        if images:
            grid = example["image_grid_thw"]
            assert len(grid) == images, "image_count"
            expected_visual = grid.prod(-1) // template.processor.image_processor.merge_size**2
            assert int(expected_visual.sum()) == image_tokens > 0, "image_grid"
        else:
            assert not image_tokens, "unexpected_image"
        result.update(status="ok" if n <= LIMIT else "overlength",
                      labels=int(np.count_nonzero(labels != -100)), calls=calls, images=images,
                      image_tokens=image_tokens, think_tokens=think_tokens, think_turns=think_turns,
                      targets=targets, masked_turns=len(assistants)-targets)
    except Exception as exc:
        # Do not log messages, reasoning, or serialized tools on failures.
        result["status"] = str(exc) if isinstance(exc, AssertionError) and str(exc).isidentifier() else type(exc).__name__
    return result


def fingerprint(path):
    stat = path.stat()
    return {"path": str(path.resolve()), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def previous_rows(split, tag):
    if not tag:
        return {}
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", tag):
        raise ValueError("invalid reuse tag")
    folder = Path.cwd().parent / tag
    if folder == Path.cwd():
        raise ValueError("use a different Q4_TAG to keep the previous audit")
    metadata = json.loads((folder / f"{split}.summary.json").read_text())
    if metadata.get("encoding") != encoding_info():
        print(f"{split} previous encoding settings differ; re-encoding")
        return {}
    with (folder / f"{split}.audit.jsonl").open() as source:
        return {r["line_key"]: r for r in map(json.loads, source) if r["status"] == "ok"}


def encoding_info():
    from swift.template.templates import qwen4_moe
    return {"model": os.environ["Q4_MODEL"], "template": fingerprint(Path(qwen4_moe.__file__)),
            "tool_tokens": os.getenv("OPENMAIC_TOOL_TOKEN_MODE"), "revision": 1}


def audit(split, limit, reuse_tag):
    global dataset
    if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", split):
        raise ValueError("pass a filename stem within Q4_DATA")
    path = DATA / f"{split}.jsonl"
    source = fingerprint(path)
    if limit:
        subset = Path(f"{split}.sample.jsonl")
        with path.open("rb") as src, subset.open("wb") as dst:
            dst.writelines(islice(src, limit))
        path = subset
    # Splitting a few oversized rows shifts subsequent row numbers. Key the
    # reusable measurement on its actual JSONL bytes, never on a line number.
    with path.open("rb") as src:
        keys = [hashlib.sha256(line).hexdigest() for line in src]
    count = len(keys)
    if not count:
        raise ValueError(f"Empty dataset: {path}")
    previous = previous_rows(split, reuse_tag)
    pending = [i for i, key in enumerate(keys) if key not in previous]
    reused = count - len(pending)
    cached = (dict(previous[key], row=i) for i, key in enumerate(keys) if key in previous)
    print(f"{split} loading {count} rows ({reused} reused)", flush=True)
    if pending:
        dataset = load(path, count)
    # Measure oversized rows in full. The training template still enforces LIMIT.
    template.max_length = None
    summary = Path(f"{split}.summary.json")
    summary.unlink(missing_ok=True)
    start = time.monotonic()
    stats, totals = Counter(), Counter()
    lengths = [0] * count
    with (mp.get_context("fork").Pool(max(1, min(len(pending), WORKERS))) as pool,
          open(f"{split}.audit.jsonl", "w", buffering=1) as report):
        results = pool.imap_unordered(measure, pending)
        encoded_tokens = 0
        for j, row in enumerate(chain(cached, results), 1):
            row["line_key"] = keys[row["row"]]
            if j > reused:
                encoded_tokens += row.get("length", 0)
            print(json.dumps(row, separators=(",", ":")), file=report)
            status = row["status"]
            stats[status] += 1
            lengths[row["row"]] = row.get("length", 0)
            if status not in {"ok", "overlength"} and stats[status] <= 3:
                print(f"{split} row={row['row']} status={status}", flush=True)
            for key in ("length", "labels", "calls", "images", "image_tokens", "think_tokens",
                        "think_turns", "targets", "masked_turns"):
                totals[key] += row.get(key, 0)
            if j == count or (j > reused and (j-reused) % 100 == 0):
                print(f"{split} {j}/{count} {dict(stats)} {totals['length']:,} tokens "
                      f"{encoded_tokens / (time.monotonic()-start):,.0f} tok/s", flush=True)
    assert source == fingerprint(DATA / f"{split}.jsonl"), "dataset changed during audit"
    info = dict(source=source, rows=count, limit=limit, max_length=max(lengths), counts=stats, totals=totals,
                encoding=encoding_info(), reused=reused)
    summary.write_text(json.dumps(info, indent=2))
    print(split, json.dumps(info))
    template.max_length = LIMIT
    dataset = None
    return stats["ok"] == count


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["audit", "fit"])
    parser.add_argument("splits", nargs="*", default=["train", "held"])
    parser.add_argument("--batch", type=int, default=5)
    parser.add_argument("--probe-visual", action="store_true", help="fit: include the heaviest vision pack")
    parser.add_argument("--reuse-tag", help="reuse identical passing lines after splitting; requires immutable images")
    parser.add_argument("--limit", type=int, help="small diagnostic only, cannot authorize training")
    args = parser.parse_args()
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit must be positive")
    os.umask(0o077)
    setup()
    if args.action == "fit":
        if args.limit or args.reuse_tag or args.splits != ["train", "held"] or args.batch < 1:
            parser.error("fit requires full train and held audits and a positive global batch")
        from fit import prepare
        prepare(template, DATA, load, fingerprint, LIMIT, args.batch, args.probe_visual)
        return
    ok = [audit(split, args.limit, args.reuse_tag) for split in args.splits]
    raise SystemExit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
