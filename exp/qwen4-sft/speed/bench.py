"""External Swift plugin for bounded A/B measurements using the full v2 sampler and LR schedule."""
import json
import os
from pathlib import Path
import sys
import time

import torch

MODE = os.environ.get("Q4_SPEED", "")
STEPS = int(os.environ.get("Q4_STEPS", "0"))
ROOT = Path(os.environ.get("Q4_RESULT", "."))
RANK = int(os.environ.get("RANK", "0"))


def emit(event, **values):
    row = dict(event=event, mode=MODE, rank=RANK, wall=time.time(), **values)
    with (ROOT / f"profile-{RANK}.jsonl").open("a") as f:
        print(json.dumps(row, separators=(",", ":")), file=f)
    if not RANK:
        print("q4-speed", json.dumps(row, separators=(",", ":")), flush=True)


def probes(model):
    """Distributed samples from the actual trainable parameters, before/after each update."""
    values = []
    for name, p in model.named_parameters():
        if p.requires_grad and p.is_cuda and p.numel() and p.is_contiguous():
            v = p.detach().view(-1)
            values.append(v[::max(1, v.numel() // 16)][:16])
    return torch.cat(values).float().cpu()


def install(trainer):
    if "j" in MODE.split("_"):
        import rank_locality
        rank_locality.apply(emit)
    import q4_timing as timing
    from mcore_bridge.model.modules import qsa_indexer as idx
    from mcore_bridge.model.modules.kernels import qsa_kernels as kern
    import importlib
    block = importlib.import_module("mcore_bridge.model.modules.kernels.qsa_block_sparse_attn")
    if "live" in MODE.split("_"):
        if not getattr(trainer, "_cm_qsa_active", False):
            raise RuntimeError("Full-run plugin was not initialized")
    elif MODE != "base":
        import accelerate_qsa
        accelerate_qsa.install(MODE, emit)
    from megatron.core.transformer.moe.moe_layer import MoELayer
    from megatron.core.transformer.moe.token_dispatcher import MoEAlltoAllTokenDispatcher as Dispatch
    from mcore_bridge.model.gpts.qwen4_exp import Qwen4ExpLayer as Layer
    from mcore_bridge.model.modules.gated_delta_net import GatedDeltaNet
    for klass, names in [
        (Layer, ("_q4_experts_part", "_q4_attn_part")),
        (GatedDeltaNet, ("forward",)),
        (MoELayer, ("route", "shared_experts_compute", "routed_experts_compute")),
        (Dispatch, ("token_dispatch", "token_combine", "dispatch_preprocess", "dispatch_postprocess",
                    "combine_preprocess", "combine_postprocess")),
    ]:
        for name in names:
            fn = getattr(klass, name, None)
            if fn is not None:
                setattr(klass, name, timing.wrap(fn, "gdn" if klass == GatedDeltaNet else name))
    if "muon" in MODE.split("_"):
        import muon_runtime
        muon_runtime.install(trainer, emit)
    idx._score_packed_blocks = timing.wrap(idx._score_packed_blocks, "score")
    idx._stable_topk_indices = timing.wrap(idx._stable_topk_indices, "sort")
    kern._block_form = timing.wrap(kern._block_form, "mask")
    block._QSABlockSparseAttn.forward = staticmethod(timing.wrap(block._QSABlockSparseAttn.forward, "sparse_fwd"))
    block._QSABlockSparseAttn.backward = staticmethod(timing.wrap(block._QSABlockSparseAttn.backward, "sparse_bwd"))
    original = trainer.run_train_step
    def step(self, *args, **kwargs):
        at = self.state.iteration + 1
        torch.cuda.reset_peak_memory_stats()
        if at == 1:
            torch.save(probes(self.wrapped_models[0]), ROOT / f"start-{RANK}.pt")
            emit("setup", optimizer=type(self.optimizer).__name__, gbs=self.args.global_batch_size,
                 train_iters=self.args.train_iters, micro=self.args.num_microbatches,
                 allocated=torch.cuda.memory_allocated(), reserved=torch.cuda.memory_reserved())
        t = time.monotonic()
        result = original(self, *args, **kwargs)
        torch.cuda.synchronize()
        elapsed = time.monotonic() - t
        emit("update", step=at, elapsed_s=elapsed, peak_alloc=torch.cuda.max_memory_allocated(),
             peak_reserved=torch.cuda.max_memory_reserved(), free=torch.cuda.mem_get_info()[0])
        torch.save(probes(self.wrapped_models[0]), ROOT / f"step{at}-{RANK}.pt")
        if at >= STEPS or (ROOT / "finish-after-step").exists():
            # Stop on a completed optimizer step; leave the original warmup and LR schedule intact.
            self.args.train_iters = self.state.iteration
        return result
    trainer.run_train_step = step
    def no_save(self, *a, **kw):
        raise AssertionError("benchmarks must not save model weights")
    trainer.save_checkpoint = no_save
    emit("installed", steps=STEPS)


base = sys.modules.get("swift.megatron.trainers.base")
if base is not None and MODE and STEPS and not getattr(base.BaseMegatronTrainer, "_speed_installed", False):
    base.BaseMegatronTrainer._speed_installed = True
    install(base.BaseMegatronTrainer)
