"""Build Swift-compatible row caches and validate the real packing path before GPU launch."""
import json
import os
from collections import Counter
from itertools import chain
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from swift.dataset.packing import PackingDataset, calculate_matched_group
from swift.dataset.utils import LazyLLMDataset
from swift.pipelines.utils import get_cached_dataset

from check_cache import verify as check_cache
from q4_runtime import complete_batches, install_packing


def approved_rows(split, path, fingerprint):
    summary = json.loads(Path(f"{split}.summary.json").read_text())
    count = summary["rows"]
    if (summary["limit"] is not None or summary["counts"] != {"ok": count}
            or summary["source"] != fingerprint(path)):
        raise ValueError(f"{split} needs an unabridged passing audit of the current JSONL")
    with open(f"{split}.audit.jsonl") as f:
        rows = sorted(map(json.loads, f), key=lambda r: r["row"])
    assert len(rows) == count and all(i == r["row"] and r["status"] == "ok" for i, r in enumerate(rows))
    return rows, summary


def native_groups(lengths, limit):
    groups, tail = [], []
    chunk = PackingDataset.PACKING_BATCH_SIZE
    for start in range(0, len(lengths), chunk):
        end = min(len(lengths), start + chunk)
        batch, tail = calculate_matched_group(
            tail + list(enumerate(lengths[start:end], start)), limit, is_finished=end == len(lengths))
        groups.extend([i for i, _ in g] for g in batch)
    assert not tail
    return groups


def verify_pack(template, packed, index, rows):
    group = packed.packed_idx[index]
    samples = packed[index]
    for sample, i in zip(samples, group, strict=True):
        assert sample["length"] == rows[i]["length"]
        assert len(sample["labels"]) - sample["labels"].count(-100) == rows[i]["labels"]
    joined = template.packing_row(samples)
    pos = joined["position_ids"]
    if hasattr(pos, "shape"):
        pos = pos.reshape(-1, pos.shape[-1])[0].tolist()
    bounds = np.flatnonzero(np.asarray(pos) == 0).tolist()
    assert bounds == np.cumsum([0] + [s["length"] for s in samples[:-1]]).tolist()
    assert all(joined["labels"][start] == -100 for start in bounds)
    for field in ("input_ids", "labels"):
        assert joined[field] == list(chain.from_iterable(s[field] for s in samples))
    print("packing_row checked", index, len(pos), bounds, flush=True)


def check_loader(template, folder, split, rows, ds, batch, limit):
    os.environ["Q4_GBS"] = str(batch)
    lengths = [r["length"] for r in rows]
    assert min(lengths) > 0 and max(lengths) <= limit and len(ds) == len(rows)
    assert list(ds["lengths"]) == [[n] for n in lengths]
    original = native_groups(lengths, limit)
    groups = complete_batches(original, lengths, batch)
    assert sorted(chain.from_iterable(groups)) == list(range(len(rows)))
    sizes = [sum(lengths[i] for i in g) for g in groups]
    assert max(sizes) <= limit and len(groups) % batch == 0
    lazy = LazyLLMDataset(ds, template.encode, strict=True)
    packed = PackingDataset(template, lazy, packing_length=limit, packing_num_proc=1, strict=True)
    assert packed.packed_idx == groups and packed.packed_length == sizes
    # Re-encode the most demanding real groups through the training collator.
    visual = [sum(rows[i]["image_tokens"] for i in g) for g in groups]
    longest = max(range(len(rows)), key=lengths.__getitem__)
    checks = {sizes.index(max(sizes)), visual.index(max(visual)), next(k for k, g in enumerate(groups) if longest in g)}
    if folder.name == "probe":
        checks = set(range(len(groups)))
    for k in sorted(checks):
        verify_pack(template, packed, k, rows)
    (folder / f"{split}.bins").write_text(json.dumps(groups))
    summary = dict(rows=len(rows), tokens=sum(lengths), labels=sum(r["labels"] for r in rows),
                   raw_packs=len(original), packs=len(groups), steps=len(groups)//batch,
                   max_row=max(lengths), max_pack=max(sizes), max_visual_tokens=max(visual),
                   utilization=sum(sizes)/(len(groups)*limit), histogram=Counter(map(len, groups)))
    print(folder.name, split, json.dumps(summary), flush=True)
    return summary, groups


def select_probe(original, rows, limit):
    lengths = [r["length"] for r in rows]
    longest = max(range(len(rows)), key=lengths.__getitem__)
    candidates = [g for g in original if longest not in g]
    candidates.sort(key=lambda g: (len(g) > 1, sum(lengths[i] for i in g),
                                    sum(rows[i]["image_tokens"] for i in g)), reverse=True)
    for group in candidates:
        selected = [longest] + group
        packed = native_groups([lengths[i] for i in selected], limit)
        if len(packed) == 2 and any(g == [0] for g in packed):
            return selected
    for group in candidates:
        if len(native_groups([lengths[i] for i in [longest]+group], limit)) == 2:
            return [longest] + group
    raise ValueError("Cannot create a two-pack stress probe from these rows")


def cache_and_check(template, folder, rows, datasets, batch, limit):
    folder.mkdir(exist_ok=True)
    for split, ds in datasets.items():
        ds.save_to_disk(str(folder / split))
    args = SimpleNamespace(data_seed=20261214, max_length=limit, truncation_strategy="delete",
                           cached_dataset=[str(folder / "train")], cached_val_dataset=[str(folder / "held")])
    train, held = get_cached_dataset(args)
    result = {"global_batch_size": batch}
    groups = {}
    for split, (ds,) in zip(("train", "held"), (train, held), strict=True):
        result[split], groups[split] = check_loader(template, folder, split, rows[split], ds, batch, limit)
    return result, groups


def prepare(template, data, load, fingerprint, limit, batch, probe_visual=False):
    plan = Path("fit.json")
    plan.unlink(missing_ok=True)
    install_packing()
    rows, datasets, sources = {}, {}, {}
    for split in ("train", "held"):
        path = data / f"{split}.jsonl"
        rows[split], summary = approved_rows(split, path, fingerprint)
        sources[split] = summary["source"]
        ds = load(path, len(rows[split]), cached=True)
        datasets[split] = ds.add_column("lengths", [[r["length"]] for r in rows[split]])
    full, groups = cache_and_check(template, Path("full"), rows, datasets, batch, limit)
    # Only training/ is mounted in the preparation container. The two row
    # indexes identify trajectory exports without granting access to raw/.
    if any((data / f"{split}.index").is_file() for split in ("train", "held")):
        for split in ("train", "held"):
            check_cache(data, Path.cwd(), split)
    selection = {
        "train": select_probe(groups["train"], rows["train"], limit),
        "held": [max(range(len(rows["held"])), key=lambda i: rows["held"][i]["image_tokens"])]
    }
    if probe_visual:
        # The longest sequence need not be the one with the largest visual tensor.
        heaviest = max(groups["train"], key=lambda g: sum(rows["train"][i]["image_tokens"] for i in g))
        selection["train"] = list(dict.fromkeys(selection["train"] + heaviest))
    probe_rows = {s: [rows[s][i] for i in ix] for s, ix in selection.items()}
    probe_ds = {s: datasets[s].select(ix) for s, ix in selection.items()}
    probe, _ = cache_and_check(template, Path("probe"), probe_rows, probe_ds, 1, limit)
    if probe_visual:
        print("visual probe tokens", probe["train"]["max_visual_tokens"],
              "full peak", full["train"]["max_visual_tokens"], flush=True)
    else:
        assert probe["train"]["steps"] == 2
    assert all(fingerprint(data / f"{s}.jsonl") == sources[s] for s in sources)
    plan.write_text(json.dumps(dict(sources=sources, full=full, probe=probe, selection=selection), indent=2))
    print("fit ready", plan.absolute(), flush=True)
