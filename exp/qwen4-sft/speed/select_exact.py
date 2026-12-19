"""Select by descending FP32 score with original column as the tie breaker."""
import torch


def reference(scores, k):
    return torch.sort(scores, dim=-1, descending=True, stable=True).indices[..., :k]


def select(scores, k):
    if scores.dtype != torch.float32 or not scores.is_cuda or not scores.is_contiguous():
        return reference(scores, k)
    if k != 512 or scores.ndim != 2 or scores.shape[1] <= k:
        return reference(scores, k)
    # Packed scores after ReLU are non-negative. Invisible positions are -inf.
    # Reconstruct equal-score order even when the k-th value is a tie.
    from flashinfer.topk import top_k, TopKTieBreak
    _, picked = top_k(scores, k, sorted=True, deterministic=True, tie_break=TopKTieBreak.SMALL)
    return picked


def audit_device():
    import os
    device = torch.device("cuda", int(os.environ.get("LOCAL_RANK", "0")))
    rng = torch.Generator(device=device).manual_seed(20261219)
    cases = 0
    rows = 0
    for width in (512, 513, 2049, 21097, 32768, 64999, 65536):
        n = 128
        original = torch.rand(n, width, device=device, generator=rng)
        ties = torch.randint(0, 8, (n, width), device=device, generator=rng).float()
        masked = original.clone()
        masked[torch.arange(width, device=device)[None] >= torch.arange(n, device=device)[:, None]*5] = -torch.inf
        near = torch.full_like(original, 1.0)
        near.view(torch.int32)[:, 17::3] += 1
        for src in (original, ties, masked, near, torch.zeros_like(original)):
            for part in (src, src[:1]):
                a, b = reference(part,512), select(part,512)
                if not torch.equal(a,b):
                    raise ValueError(f"top-k differs on {part.shape} ({(a != b).sum().item()} entries)")
                cases += 1
                rows += len(part)
    return cases, rows


def install(idx, audit, emit):
    old = idx._stable_topk_indices
    if audit:
        import os
        with torch.cuda.device(int(os.environ.get("LOCAL_RANK", "0"))):
            n, rows = audit_device()
        emit("topk_ties", cases=n, rows=rows)
    def ordered(scores, k):
        picked = select(scores,k)
        if audit and not torch.equal(old(scores,k), picked):
            raise AssertionError("live QSA Top-K changed")
        return picked
    idx._stable_topk_indices = ordered
