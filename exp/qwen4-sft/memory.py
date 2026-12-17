"""Swift plugin for bounded Qwen4 host offload. Load only on the 8-way SP run."""
import json
import os
from pathlib import Path
import sys

import torch


# A full SP shard is 262144 / 8 rows x four 2048-wide BF16 residual streams.
# Mapping both 256 and 512 MiB requests to a common allocator bucket lets
# PyTorch reuse blocks across packs. It still owns all CUDA event dependencies.
SLOT_BYTES = 512 << 20
TARGET_MODULE = "mcore_bridge.model.gpts.qwen4_exp"
_COPIES = 0
_ORIGINAL = torch.autograd.graph.save_on_cpu


def copy_view(tensor, slot_bytes, *, pinned):
    # Cover only the active region with a dense view. No padding is ever copied.
    capacity = slot_bytes // tensor.element_size()
    storage = torch.empty(capacity, dtype=tensor.dtype, device="cpu", pin_memory=pinned)
    view = storage.narrow(0, 0, tensor.numel()).view(tensor.shape)
    view.copy_(tensor, non_blocking=pinned)
    return tensor.device, view


def pack_residual(tensor, default):
    global _COPIES
    if (tensor.device.type == "cuda" and tensor.dtype == torch.bfloat16
            and tensor.layout == torch.strided and tensor.ndim >= 2
            and (tensor.shape[-1] == 8192 or tuple(tensor.shape[-2:]) == (4, 2048))
            and 0 < tensor.numel() * tensor.element_size() <= SLOT_BYTES):
        _COPIES += 1
        return copy_view(tensor, SLOT_BYTES, pinned=True)
    return default(tensor)


class _SaveResidual(_ORIGINAL):
    def __init__(self, pin_memory=False, device_type="cuda"):
        super().__init__(pin_memory=pin_memory, device_type=device_type)
        caller = sys._getframe(1).f_globals.get("__name__")
        if pin_memory and device_type == "cuda" and caller == TARGET_MODULE:
            default = self.pack_hook
            self.pack_hook = lambda t: pack_residual(t, default)


def host_stats(stage, iteration):
    if os.environ.get("RANK", "0") != "0":
        return
    mem = {line.split(":")[0]:int(line.split()[1])
           for line in Path("/proc/meminfo").read_text().splitlines() if line.startswith(("MemAvailable:", "SwapFree:"))}
    stats = torch.cuda.host_memory_stats() if torch.cuda.is_initialized() else {}
    active = stats.get("active_bytes.current", 0)
    reserved = stats.get("allocated_bytes.current", 0)
    result = dict(stage=stage, step=iteration, residual_copies=_COPIES,
                  pinned_reserved_mib=reserved//2**20, pinned_active_mib=active//2**20,
                  pinned_cached_mib=(reserved-active)//2**20, host_free_mib=mem["MemAvailable"]//1024,
                  swap_free_mib=mem["SwapFree"]//1024)
    print("q4-memory",json.dumps(result, separators=(",",":")),flush=True)


def install(trainer, eval_sampler):
    if getattr(trainer,"_q4_host_limit",False):
        return
    trainer._q4_host_limit = True
    original_loader = trainer._create_dataloader
    original_log = trainer.on_log

    def bounded_loader(self, dataset, batch_sampler):
        # Construct the ordinary Swift DataLoader with its existing sampler and
        # collator. Never fork validation workers after CPU Adam has initialized.
        args = self.args
        is_eval = isinstance(batch_sampler,eval_sampler)
        workers = 0 if is_eval else min(args.dataloader_num_workers,1)
        new = dict(dataloader_num_workers=workers,dataloader_pin_memory=False,
                   dataloader_persistent_workers=False,dataloader_prefetch_factor=1)
        old = {k:getattr(args,k) for k in new}
        try:
            for k,v in new.items():
                setattr(args,k,v)
            loader = original_loader(self,dataset,batch_sampler)
        finally:
            for k,v in old.items():
                setattr(args,k,v)
        if os.environ.get("RANK","0") == "0":
            print("q4-loader", "held" if is_eval else "train", "workers",loader.num_workers,
                  "pin",loader.pin_memory,"prefetch",loader.prefetch_factor,
                  "persistent",loader.persistent_workers,flush=True)
        return loader

    def log(self, logs, prefix=""):
        host_stats(prefix.rstrip("_") or "train",self.state.iteration)
        return original_log(self,logs,prefix=prefix)

    trainer._create_dataloader = bounded_loader
    trainer.on_log = log
    if os.getenv("Q4_UNIFORM_PINNED","1") == "1":
        torch.autograd.graph.save_on_cpu = _SaveResidual


# Replayed by Swift data workers too. They do not need a Megatron import.
_base = sys.modules.get("swift.megatron.trainers.base")
if _base is not None:
    install(_base.BaseMegatronTrainer,_base.MegatronPretrainingSampler)
    if os.getenv("Q4_TIMING","1") == "1":
        from megatron.core.pipeline_parallel import schedules
        import q4_timing
        q4_timing.install(_base, schedules)
