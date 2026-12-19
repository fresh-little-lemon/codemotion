"""Keep native MCore Muon math. Park FP32 masters and optimizer state between updates."""
from contextlib import contextmanager
from collections import Counter
import gc
import torch


def components(opt):
    return getattr(opt, "chained_optimizers", [opt])


def parkable(opt):
    for part in components(opt):
        # Megatron creates ordinary FP32 masters for non-DistributedOptimizer Muon.
        for group in getattr(part, "fp32_from_float16_groups", ()):
            yield from group
        if not part.is_stub_optimizer:
            for entry in part.optimizer.state.values():
                for name in ("momentum_buffer", "exp_avg", "exp_avg_sq"):
                    if name in entry:
                        yield entry[name]


@contextmanager
def park(opt):
    staged = []
    seen = set()
    try:
        with torch.no_grad():
            for t in parkable(opt):
                if (not t.is_cuda or t.dtype != torch.float32 or t.numel() < 131072
                        or not t.is_contiguous() or t.untyped_storage().nbytes() != t.numel()*4):
                    continue
                ptr = t.untyped_storage().data_ptr()
                if ptr in seen:
                    continue
                seen.add(ptr)
                host = torch.empty_like(t, device="cpu", pin_memory=True)
                host.copy_(t, non_blocking=True)
                staged.append((t, host, t.device))
                t.data = t.new_empty(0)
            torch.cuda.current_stream().synchronize()
        yield
    finally:
        with torch.no_grad():
            gc.collect()
            torch.cuda.synchronize()
            torch.cuda.empty_cache()
            for t, host, device in staged:
                t.data = host.to(device=device, non_blocking=True)
            torch.cuda.current_stream().synchronize()


def install(trainer, emit):
    import swift.megatron.trainers.base as base
    import q4_timing
    from megatron.core.optimizer.emerging_optimizers import TensorParallelMuon
    original = trainer.get_optimizer_and_scheduler

    def configure(self):
        if self.args.optimizer != "muon":
            raise RuntimeError("expected Muon")
        # The Swift CLI exposes 'high' as its largest enum. The installed
        # emerging-optimizers and PyTorch both support 'highest' directly.
        self.args.muon_fp32_matmul_prec = "highest"
        optimizer, schedule = original(self)
        sizes = Counter()
        matrices = 0
        for component in components(optimizer):
            if component.is_stub_optimizer:
                continue
            obj = component.optimizer
            is_muon = isinstance(obj, TensorParallelMuon)
            if is_muon:
                assert obj.fp32_matmul_prec == "highest" and obj.tp_mode == "blockwise"
            for g in obj.param_groups:
                for p in g["params"]:
                    if is_muon:
                        assert p.ndim == 2 and p.dtype == torch.float32
                        matrices += 1
                    sizes[type(obj).__name__] += p.numel()
        if matrices == 0:
            raise RuntimeError("no matrices assigned to Muon")
        emit("muon_groups", elements=dict(sizes), matrices=matrices, precision="highest",
             tp_mode=self.args.muon_tp_mode, ns_steps=self.args.muon_num_ns_steps)
        return optimizer, schedule

    @contextmanager
    def measured(opt):
        rec = q4_timing._current
        if rec is None:
            with park(opt):
                yield
            return
        cm = park(opt)
        with rec.span("park"):
            cm.__enter__()
        try:
            yield
        except BaseException as exc:
            cm.__exit__(type(exc),exc,exc.__traceback__)
            raise
        else:
            with rec.span("restore"):
                cm.__exit__(None,None,None)
    trainer.get_optimizer_and_scheduler = configure
    base._q4_park_masters = measured
