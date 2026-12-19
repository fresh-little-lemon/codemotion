"""Save FP32 output/LSE per checkpoint. Keep the installed QSA backward implementation."""
import torch


class Saved:
    def save_for_backward(self, *xs):
        self.saved_tensors = xs


def bind(ctx, tensors, source):
    ctx.save_for_backward(*tensors)
    ctx.scale = source.scale
    ctx.group = source.group
    ctx.block_size = source.block_size


def install(module, active, identical, audit, emit):
    cls = module._QSABlockSparseAttn
    original_forward, original_backward = cls.forward, cls.backward
    counters = dict(saved=0, matched=0, skipped=0, checked_grad=0)

    def forward(ctx, q, k, v, sel, lo, hi, blk, tok, first, last, scale, ratio):
        state = active.get()
        args = (q, k, v, sel, lo, hi, blk, tok, first, last, scale, ratio)
        if state is None:
            return original_forward(ctx, *args)
        cache, replay, group = state
        if not replay:
            shadow = Saved()
            out = original_forward(shadow, *args)
            # Do not keep the bitmap. A replay hit also guarantees identical block IDs
            # and document boundaries. Save compact, private copies of Q, K and V.
            cache["activation"] = (tuple(t.detach().clone() for t in shadow.saved_tensors[:3]),
                                   shadow.saved_tensors[-2:], scale, ratio)
            bind(ctx, shadow.saved_tensors, shadow)
            counters["saved"] += 1
            return out
        saved = cache.pop("activation", None)
        hit = (saved is not None and cache.get("hit", False) and saved[2:] == (scale, ratio)
               and all(identical(a, b) for a, b in zip(saved[0], (q, k, v))))
        if not hit:
            counters["skipped"] += 1
            del saved
            return original_forward(ctx, *args)
        qc, kc, vc = q.contiguous(), k.contiguous(), v.contiguous()
        o, lse = saved[1]
        del saved
        tensors = (qc, kc, vc, sel.contiguous(), lo, hi, blk, tok, first, last, o, lse)
        ctx.scale, ctx.group, ctx.block_size = scale, q.shape[1] // k.shape[1], ratio
        ctx.save_for_backward(*tensors)
        counters["matched"] += 1
        if audit:
            ref = Saved()
            value = original_forward(ref, *args)
            if not (identical(value, o.to(q.dtype)) and identical(ref.saved_tensors[-2], o)
                    and identical(ref.saved_tensors[-1], lse)):
                raise AssertionError("QSA output or LSE mismatch")
            # Both backward calls use the same incoming gradient. No recomputed
            # tensor is passed to the model unless its bits agree with the candidate.
            ctx.reference = ref
        if cache["layer"] == 4:
            emit("attention", **counters)
        return o.to(q.dtype)

    def backward(ctx, grad):
        result = original_backward(ctx, grad)
        if audit and hasattr(ctx, "reference"):
            ref = original_backward(ctx.reference, grad)
            del ctx.reference
            for name, a, b in zip(("dQ","dK","dV"), result[:3], ref[:3]):
                if not identical(a,b):
                    raise AssertionError(name + " mismatch")
            counters["checked_grad"] += 1
            if counters["checked_grad"] % 5 == 0:
                emit("attention_grad", **counters)
        return result

    cls.forward = staticmethod(forward)
    cls.backward = staticmethod(backward)
