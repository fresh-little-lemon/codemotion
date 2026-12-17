"""Read Claude Code transcripts. Stitch API requests by reference, never by arrival order.

Adapted from the session discovery and block aggregation approach in
agent-scaffold-trajectory-export/transcript_to_calls.py.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .capture import loads


def streams(path):
    yield path, "main"
    side = path.with_suffix("")
    if side.exists():
        for child in sorted(side.rglob("agent-*.jsonl")):
            if "journal" not in child.name:
                yield child, child.relative_to(side).with_suffix("").as_posix()


def workflow_parents(path):
    """Link dynamic workflow runs to the exact tool_result of the parent transcript."""
    parents = {}
    with path.open("rb") as source:
        for raw in source:
            if b'"local_workflow"' not in raw:
                continue
            row = loads(raw)
            result = row.get("toolUseResult")
            if not isinstance(result, dict) or result.get("taskType") != "local_workflow":
                continue
            run = result.get("runId")
            ids = [
                b["tool_use_id"]
                for b in blocks(row.get("message", {}).get("content"))
                if b.get("type") == "tool_result" and b.get("tool_use_id")
            ]
            if not run or len(ids) != 1:
                continue
            if run in parents and parents[run] != ids[0]:
                raise ValueError("ambiguous_workflow_parent")
            parents[run] = ids[0]
    return parents


def lineage(path, parents=None):
    """Follow native Agent calls and nested Workflow transcripts without guessing by time."""
    meta = path.with_suffix(".meta.json")
    row = loads(meta.read_bytes()) if meta.is_file() else {}
    fields = {
        "agentType": "agent_type",
        "toolUseId": "parent_tool_call_id",
        "spawnDepth": "spawn_depth",
    }
    result = {name: row[key] for key, name in fields.items() if row.get(key) is not None}
    if path.parent.parent.name == "workflows":
        run = path.parent.name
        result["workflow_run_id"] = run
        if row.get("workflowPhase"):
            result["workflow_phase"] = row["workflowPhase"]
        if row.get("description"):
            result["workflow_label"] = row["description"]
        if parents and run in parents:
            result["workflow_tool_call_id"] = parents[run]
    return result


def blocks(content):
    if isinstance(content, list):
        return content
    return [dict(type="text", text=content)] if content else []


@dataclass
class Call:
    ref: str
    start: int
    role: str
    request: dict
    mid: str = ""
    rid: str = ""
    stop: str = ""
    body: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)
    captured: tuple | None = None

    @property
    def offset(self):
        return int(self.request.get("keep", 0)) + len(self.request.get("tail", []))

    def parts(self):
        return [self.body[k] for k in sorted(self.body)]

    def append(self, row, line):
        msg = row["message"]
        if self.mid and self.mid != msg["id"]:
            raise ValueError("more_than_one_response_id")
        self.mid = msg["id"]
        self.rid = row.get("requestId") or self.rid
        self.stop = msg.get("stop_reason") or self.stop
        for i, b in enumerate(blocks(msg["content"])):
            pos = row.get("apiBlockIndex")
            if pos is None:
                if b in self.body.values():
                    continue
                pos = len(self.body)
            self.body[pos + i] = b
        self.lines.append(line)


def windows(path, actor, capture=None, issues=None):
    """Only capture client-visible assistant turns. Preserved compact context is input only."""
    groups = defaultdict(list)
    lookup = {}
    by_ref = defaultdict(list)
    legacy = {}
    cuts = defaultdict(int)
    stats = Counter()
    with path.open("rb") as source:
        for line, raw in enumerate(source, 1):
            r = loads(raw)
            typ = r["type"]
            ref = r.get("requestRef")
            branch = r.get("agentId") or (
                actor if actor != "main" or not r.get("isSidechain") else "side"
            )
            if typ == "system" and r.get("subtype") == "compact_boundary":
                stats["compact"] += 1
                cuts[branch] += 1
            elif typ == "api-request":
                stats["requests"] += 1
                call = Call(r["id"], line, branch, r)
                lookup[(branch, call.ref)] = call
                by_ref[call.ref].append(call)
                groups[(branch, cuts[branch])].append(call)
            elif typ == "assistant":
                call = lookup.get((branch, ref))
                # Some older clients only set the agent identity on the response.
                # A bare reference may only bind an unambiguous request.
                if call is None and ref and len(by_ref.get(ref, ())) == 1:
                    candidate = by_ref[ref][0]
                    if (
                        candidate.role == "main"
                        and not candidate.mid
                        and not candidate.request.get("agentId")
                    ):
                        candidate.role = branch
                        call = candidate
                        lookup[(branch, ref)] = candidate
                    elif not r.get("agentId") and not r.get("isSidechain"):
                        call = candidate
                if call is not None:
                    call.append(r, line)
                elif branch != "main" and r.get("message", {}).get("id"):
                    mid = r["message"]["id"]
                    k = (branch, cuts[branch], mid)
                    if k not in legacy:
                        legacy[k] = Call("message:" + mid, line, branch, {})
                    legacy[k].append(r, line)
                else:
                    stats["unbound_assistant_blocks"] += 1
    for (branch, cut, mid), call in legacy.items():
        info = None
        if capture:
            info = capture.exchange(call.rid) if call.rid else None
            if not info:
                info = capture.by_message_id(mid)
        if not info or info[0] in capture.gaps:
            stats["unmatched_sidechain"] += 1
            if issues is not None:
                issues.append(dict(ref=call.ref, reason="unmatched_sidechain", agent=branch))
            continue
        req = capture.request(info[0])
        ans = capture.response(info[0])
        if ans.get("id") != mid:
            raise ValueError("sidechain_identity_conflict")
        call.captured = info
        call.stop = ans.get("stop_reason") or call.stop
        call.request = {"keep": len(req["messages"]), "tail": []}
        groups[branch, cut].append(call)
        stats["sidechain_from_wire"] += 1
    for key, calls in groups.items():
        chain = []
        for call in calls:
            if not call.mid:
                stats["no_assistant"] += 1
                continue
            stats["responses"] += 1
            stats["stop_" + str(call.stop)] += 1
            if chain:
                prev = chain[-1]
                if (
                    call.role != prev.role
                    or call.request.get("base") != prev.ref
                    or call.request.get("keep") != prev.offset
                    or call.request.get("shapeHash") != prev.request.get("shapeHash")
                ):
                    yield key[1], chain, stats
                    chain = []
            chain.append(call)
        if chain:
            yield key[1], chain, stats
