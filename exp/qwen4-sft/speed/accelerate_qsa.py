"""Optional Qwen4 QSA paths. Confine every cached tensor to its owning checkpoint."""
from contextvars import ContextVar
import importlib
import math
import os

import torch
import torch.distributed as dist

_ACTIVE = ContextVar("qsa_replay", default=None)


def check(value, message, group):
    flag = torch.tensor([int(value)], device="cuda", dtype=torch.int32)
    dist.all_reduce(flag, op=dist.ReduceOp.MIN, group=group)
    if not flag.item():
        raise AssertionError(message)


def schedule(boundaries, ratio, heads, budget, world):
    """Assign whole score GEMMs, including the original per-document tail."""
    chunks, base = [], 0
    for left, right in zip(boundaries, boundaries[1:]):
        blocks = (right - left) // ratio
        if not blocks:
            continue
        rows = max(1, budget // (heads * blocks * 4))
        for start in range(left, right, rows):
            end = min(start + rows, right)
            chunks.append((start, end, left, base, blocks))
        base += blocks
    assigned = [[] for _ in range(world)]
    loads, counts = [0] * world, [0] * world
    for task in sorted(chunks, key=lambda x: -(x[1] - x[0]) * x[-1]):
        worker = loads.index(min(loads))
        assigned[worker].append(task)
        n = task[1] - task[0]
        loads[worker] += n * task[-1]
        counts[worker] += n
    for tasks in assigned:
        tasks.sort()
    return assigned, max(counts)


@torch.no_grad()
def parallel_score(q, keys, cu, ratio, topk):
    from mcore_bridge.model.modules import qsa_indexer as idx
    _, _, group = _ACTIVE.get()
    world, rank = dist.get_world_size(group), dist.get_rank(group)
    t, heads, dim = q.shape
    k = min(topk, keys.shape[0])
    tasks, rows = schedule(cu.tolist(), ratio, heads, idx._QSA_INDEX_SCORE_CHUNK_BYTES, world)
    shard = torch.full((rows,k), -1, dtype=torch.int32, device=q.device)
    cursor, prior = 0, None
    for start, end, left, base, blocks in tasks[rank]:
        if prior != left:
            tile_k = keys[base:base+blocks].float()
            ids = torch.arange(blocks, device=q.device)
            prior = left
        scores = torch.einsum('thd,kd->thk', q[start:end].float(), tile_k)
        scores = torch.relu(scores).sum(dim=1) / math.sqrt(dim)
        visible = (torch.arange(start,end,device=q.device)-left+1) // ratio
        valid = ids[None,:] < visible[:,None]
        scores.masked_fill_(~valid, float('-inf'))
        width = min(k, blocks)
        choice = idx._stable_topk_indices(scores, width)
        shard[cursor:cursor+end-start,:width] = (choice+base).masked_fill(~valid.gather(1,choice),-1)
        cursor += end-start
        del scores, valid, choice
    combined = torch.empty((world*rows,k), device=q.device, dtype=torch.int32)
    dist.all_gather_into_tensor(combined, shard, group=group)
    selected = torch.full((t,k), -1, device=q.device, dtype=torch.int32)
    for owner, assignments in enumerate(tasks):
        offset = owner*rows
        for start, end, *_ in assignments:
            selected[start:end].copy_(combined[offset:offset+end-start])
            offset += end-start
    return selected



def identical(a, b):
    """Equality of stored bits, even for signed zero or different NaN payloads."""
    return (a.shape == b.shape and a.dtype == b.dtype and
            torch.equal(a.contiguous().view(torch.uint8), b.contiguous().view(torch.uint8)))


def agrees(tensors, group):
    # Compare exact operands after the index_add_ and RoPE, not the input before pooling.
    status = torch.ones((), device=tensors[0].device, dtype=torch.int32)
    src = dist.get_global_rank(group, 0) if group is not None else 0
    for tensor in tensors:
        ref = tensor.contiguous().clone()
        dist.broadcast(ref, src, group=group)
        if not identical(ref, tensor):
            status.zero_()
        del ref
    dist.all_reduce(status, op=dist.ReduceOp.MIN, group=group)
    return bool(status.item())


def grouped_score(q, keys, cu, ratio, topk, group, emit, audit):
    """Score once per distinct key tensor. Exact membership, no hashed equality.

    A divergent pooling result can be shared by several TP members. Keep
    every member's own keys, including every byte on the minority rank.
    """
    if not agrees((cu,q),group):
        return None
    size,rank=dist.get_world_size(group),dist.get_rank(group)
    if size<2 or keys.ndim!=2 or keys.numel()*keys.element_size()*size>(192<<20):
        return None
    bank=keys.new_empty((size,*keys.shape))
    dist.all_gather_into_tensor(bank.view(-1,keys.shape[-1]),keys.contiguous(),group=group)
    # Every worker sees the same bank. Stop at the third distinct variant.
    ids=[]
    local=None
    for i in range(size):
        k=next((j for j in ids if identical(bank[i],bank[j])),None)
        if k is None:
            if len(ids)>=2:
                return None
            k=i
            ids.append(i)
        if i==rank:
            local=k
    choice=None
    for k in ids:
        candidate=parallel_score(q,bank[k],cu,ratio,topk)
        if local==k:choice=candidate
        del candidate
    if audit:emit("key_groups",variants=len(ids))
    return choice


def pack_choices(ids, valid):
    return ids.int().masked_fill_(~valid, -1)


def unpack_choices(saved):
    # Masked entries do not participate in the expanded attention mask.
    return saved.clamp_min(0).long(), saved.ge(0)


def compare_choices(a, b, group, emit, info):
    changed = a.ne(b).any(dim=1)
    # Only sort rows which differ, in order to distinguish permutations from membership changes.
    mismatch = a[changed].sort(dim=-1).values.ne(b[changed].sort(dim=-1).values).any(dim=-1)
    counts = torch.stack([changed.sum(), mismatch.sum()])
    dist.all_reduce(counts, op=dist.ReduceOp.MAX, group=group)
    if counts[0].item():
        emit("selection_delta", changed_rows=int(counts[0]), changed_sets=int(counts[1]), **info)


def install(mode, emit):
    from mcore_bridge.model.gpts.qwen4_exp import Qwen4ExpLayer as Layer
    from mcore_bridge.model.modules import qsa_indexer as idx
    flags = set(mode.split("_"))
    if not flags.intersection({"a", "b", "verify", "c", "d", "e"}):
        return
    audit = "verify" in flags
    if "i" in flags:
        import residual_streams
        residual_streams.install(audit, emit)
    counters = dict(scored=0, reused=0, split=0, tp_miss=0, replay_miss=0, verified=0)
    key = object()
    original_attn = Layer._q4_attn_part
    reference = idx._score_packed_blocks
    if "f" in flags:
        import tile_lists
        block = importlib.import_module("mcore_bridge.model.modules.kernels.qsa_block_sparse_attn")
        tile_lists.install(block, audit, emit)
    if "h" in flags:
        import qsa_variant
        block = importlib.import_module("mcore_bridge.model.modules.kernels.qsa_block_sparse_attn")
        qsa_variant.install(block, os.environ["Q4_RESULT"],
                        dict(fast=True,dq=(4,1),dk=(4,2),fw=(4,1) if "l" in flags else (8,2)),audit,emit)
    if "e" in flags:
        import select_exact
        select_exact.install(idx, audit, emit)
    if "c" in flags:
        import bitmap
        from mcore_bridge.model.modules.kernels import qsa_kernels as kern
        bitmap.install(idx, kern, _ACTIVE, audit, check, emit)
    if "d" in flags:
        import reuse_attention
        block = importlib.import_module("mcore_bridge.model.modules.kernels.qsa_block_sparse_attn")
        reuse_attention.install(block, _ACTIVE, identical, audit, emit)

    def attention(self, hidden, kwargs):
        if (not self.training or getattr(self.self_attention, "indexer", None) is None
                or self.config.context_parallel_size != 1):
            return original_attn(self, hidden, kwargs)
        # The original checkpoint closes over a unique kwargs per sublayer call.
        replay = torch.is_grad_enabled()
        if replay and key not in kwargs:
            return original_attn(self, hidden, kwargs)
        cache = kwargs.pop(key) if replay else {"layer": self.layer_number}
        token = _ACTIVE.set((cache, replay, self.tp_group))
        try:
            result = original_attn(self, hidden, kwargs)
            if not replay:
                kwargs[key] = cache
            return result
        finally:
            _ACTIVE.reset(token)

    def score(q, keys, cu, ratio, topk):
        owner = _ACTIVE.get()
        if owner is None or not keys.shape[0]:
            return reference(q, keys, cu, ratio, topk)
        cache, replay, group = owner
        shape = (tuple(q.shape), tuple(q.stride()), tuple(keys.shape), tuple(keys.stride()),
                 tuple(cu.tolist()), ratio, topk)
        info = dict(layer=cache["layer"], replay=replay)
        cache["hit"] = False
        prev = cache.pop("score", None)
        chosen = None
        rank_match = None
        replay_ok = False
        if replay and "a" in flags and prev is not None:
            old_shape, old_q, old_keys, old_choice = prev
            q_ok = identical(old_q, q)
            k_ok = identical(old_keys, keys)
            replay_ok = old_shape == shape and q_ok and k_ok
            if "b" in flags:
                # All or none enter distributed work. Never short-circuit a collective on one rank.
                status = torch.tensor([replay_ok], dtype=torch.int32, device=q.device)
                dist.all_reduce(status, op=dist.ReduceOp.MIN, group=group)
                replay_ok = bool(status.item())
            if replay_ok:
                chosen = old_choice
                counters["reused"] += 1
                cache["hit"] = True
            else:
                counters["replay_miss"] += 1
                if audit:
                    emit("replay_miss", q_equal=q_ok, keys_equal=k_ok, **info)
            del prev, old_q, old_keys
        if chosen is None and "b" in flags:
            rank_match = agrees((cu, q, keys), group)
            if rank_match:
                chosen = parallel_score(q, keys, cu, ratio, topk)
                counters["split"] += 1
            else:
                counters["tp_miss"] += 1
                if "q" in flags:
                    chosen = grouped_score(q, keys, cu, ratio, topk, group, emit, audit)
                    if chosen is not None:
                        counters["shared_variants"] = counters.get("shared_variants",0) + 1
                if audit:
                    emit("tp_miss", **info)
        expected = None
        if chosen is None or audit:
            expected = reference(q, keys, cu, ratio, topk)
            counters["scored"] += 1
            exact = pack_choices(*expected)
            if audit:
                if "b" in flags and rank_match is False:
                    other = exact.clone()
                    dist.broadcast(other, dist.get_global_rank(group, 0) if group is not None else 0, group=group)
                    compare_choices(exact, other, group, emit, dict(origin="TP", **info))
                    del other
                if replay and "a" in flags and not replay_ok:
                    compare_choices(exact, old_choice, group, emit, dict(origin="replay", **info))
                if chosen is not None:
                    check(torch.equal(chosen, exact), "selected blocks differ on matching operands", group)
                    counters["verified"] += 1
            chosen = exact
        if "c" in flags:
            cache["bitmap"] = (chosen if audit else None, cu)
        if not replay and "a" in flags:
            cache["score"] = (shape, q.detach().contiguous().clone(), keys.detach().contiguous().clone(), chosen)
        if replay and cache["layer"] == 4:
            emit("selection", **counters)
        return expected if expected is not None else unpack_choices(chosen)

    Layer._q4_attn_part = attention
    idx._score_packed_blocks = score
