"""Compare the actual Swift Arrow cache to its corresponding JSONL without loading a model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import zip_longest
from pathlib import Path

try:
    from orjson import loads
except ImportError:
    from json import loads


def expand(messages):
    """Map assistant calls and ordered results into the representation saved by Swift."""
    tools = {}
    for msg in messages:
        role = msg["role"]
        if role == "tool":
            yield dict(role=role, name=tools.pop(msg["tool_call_id"]), content=msg["content"])
            continue
        if role != "assistant":
            yield msg
            continue
        if msg["content"] or not msg.get("tool_calls"):
            yield dict(role=role, loss=msg["loss"], content=msg["content"])
        for call in msg.get("tool_calls", ()):
            func = call["function"]
            tools[call["id"]] = func["name"]
            yield dict(role="tool_call", loss=msg["loss"],
                       content=dict(name=func["name"], arguments=loads(func["arguments"])))


def check_row(row, cache, length, counts):
    if cache["lengths"] != [length]:
        raise ValueError("length")
    if loads(row["tools"]) != [loads(t) for t in cache["tools"]]:
        raise ValueError("tools")
    if row["images"] != [f["path"] for f in cache["images"]]:
        raise ValueError("image order")
    for i, (expected, actual) in enumerate(zip_longest(expand(row["messages"]), map(loads, cache["messages"]))):
        if expected != actual:
            role = (expected or {}).get("role")
            fields = [k for k in sorted(set(expected or {}) | set(actual or {}))
                      if (expected or {}).get(k) != (actual or {}).get(k)]
            raise ValueError(f"message {i} {role} differs in {fields}")
        if expected["role"] == "tool_call" and expected["loss"]:
            counts["supervised_calls"] += 1
    counts["rows"] += 1
    counts["images"] += len(row["images"])


def cached_rows(folder):
    import pyarrow as pa

    files = loads((folder / "state.json").read_bytes())["_data_files"]
    for item in files:
        with pa.memory_map(str(folder / item["filename"])) as source:
            for batch in pa.ipc.open_stream(source):
                for i in range(0, batch.num_rows, 8):
                    yield from batch.slice(i, 8).to_pylist()


def verify(data, run, split):
    counts = Counter()
    with (run / f"{split}.audit.jsonl").open("rb") as f:
        lengths = {v["row"]: v["length"] for v in map(loads, f)}
    with (data / f"{split}.jsonl").open("rb") as f:
        pairs = zip(map(loads, f), cached_rows(run / "full" / split), strict=True)
        for i, (row, cache) in enumerate(pairs):
            try:
                check_row(row, cache, lengths[i], counts)
            except Exception as err:
                raise RuntimeError(f"{split}.jsonl line={i+1}") from err
    if len(lengths) != counts["rows"]:
        raise ValueError("inconsistent row count")
    print(split, json.dumps(counts), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    for name in ("train", "held"):
        verify(args.data, args.run, name)
