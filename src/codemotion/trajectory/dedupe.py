"""Coalesce genuine prefix copies while preserving distinct model decisions."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy


def same_scope(left, right):
    a, b = left["provenance"], right["provenance"]
    return all(
        a.get(k) == b.get(k)
        for k in ("item", "agent", "session", "transcript", "compact_index", "source", "split")
    )


def no_loss(message):
    return {k: v for k, v in message.items() if k != "loss"}


def is_prefix(short, long):
    """A prefix includes image identity and tool schema, not just the text."""
    x, y = short["messages"], long["messages"]
    if len(x) > len(y) or not same_scope(short, long) or short["tools"] != long["tools"]:
        return False
    if short["images"] != long["images"][: len(short["images"])]:
        return False
    return all(no_loss(a) == no_loss(b) for a, b in zip(x, y))


def identity(target):
    return tuple(target.get(k) for k in ("ref", "message", "exchange"))


def union(short, long):
    """Union loss masks at the same exact message offsets. Never move a target into another prompt."""
    if not is_prefix(short, long):
        raise ValueError("not an exact prefix")
    data = deepcopy(long)
    meta = data["provenance"]
    at = {s["position"]: s for s in meta["targets"]}
    for t in short["provenance"]["targets"]:
        pos = t["position"]
        if pos in at and identity(at[pos]) != identity(t):
            raise ValueError("same content from different real requests")
        at[pos] = t
        data["messages"][pos]["loss"] = True
    meta["targets"] = [at[k] for k in sorted(at)]
    earlier = short["provenance"]
    meta["merged_prefixes"] = [
        *earlier.get("merged_prefixes", []),
        earlier["id"],
        *meta.get("merged_prefixes", []),
    ]
    return data


def coalesce(rows, stats=None):
    """Longest-first handles shuffled rows and transitive chains without crossing forks."""
    if stats is None:
        stats = Counter()
    retained = []
    for row in sorted(rows, key=lambda r: len(r["messages"]), reverse=True):
        for n, other in enumerate(retained):
            if not is_prefix(row, other):
                continue
            retained[n] = union(row, other)
            stats["merged_prefixes"] += 1
            break
        else:
            retained.append(row)
    by_id = {r["provenance"]["id"]: r for r in retained}
    return [by_id[m["provenance"]["id"]] for m in rows if m["provenance"]["id"] in by_id]
