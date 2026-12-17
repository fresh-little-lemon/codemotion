"""Low-memory CPU checks with the exact Qwen4 Megatron loader method."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import torch
import memory


site=Path("/usr/local/lib/python3.12/site-packages/swift/megatron/trainers")
scope={"torch":torch}
source=ast.parse(Path(".private/infra/base_fullj.py").read_text())
method=next(n for n in ast.walk(source) if getattr(n,"name",None)=="_create_dataloader")
exec(compile(ast.Module(body=[method],type_ignores=[]),"trainer-base","exec"),scope)
samplers=ast.parse((site/"batch_sampler.py").read_text())
exec(compile(ast.Module(body=[n for n in samplers.body if isinstance(n,ast.ClassDef)],type_ignores=[]),
             "swift-sampler","exec"),scope)
held_sampler=scope["MegatronPretrainingSampler"]


class Trainer:
    _create_dataloader = scope["_create_dataloader"]
    def on_log(self,logs,prefix=""):
        return prefix
    def __init__(self):
        self.args=SimpleNamespace(dataloader_num_workers=4, dataloader_pin_memory=True,
                                  dataloader_persistent_workers=True,dataloader_prefetch_factor=2)
        self.data_collator=torch.utils.data.default_collate
        self.state=SimpleNamespace(iteration=1)


def loader_test():
    trainer=Trainer()
    memory.install(Trainer,held_sampler)
    dataset=list(range(100))
    params=dict(total_samples=len(dataset),consumed_samples=0,micro_batch_size=1,
                data_parallel_rank=0,data_parallel_size=1)
    sampler=scope["MegatronPretrainingRandomSampler"](dataset,data_sharding=False,seed=42,**params)
    original=vars(trainer.args).copy()
    loader=trainer._create_dataloader(dataset,sampler)
    assert loader.num_workers==loader.prefetch_factor==1
    assert not loader.pin_memory and not loader.persistent_workers
    first=[int(batch.item()) for batch in loader]
    assert first==torch.randperm(100,generator=torch.Generator().manual_seed(42)).tolist()
    held=trainer._create_dataloader(dataset,held_sampler(**params))
    assert not held.num_workers and not held.pin_memory and not held.persistent_workers
    assert held.prefetch_factor is None
    assert [int(batch.item()) for batch in held]==dataset
    assert vars(trainer.args)==original and trainer.on_log({},"eval_")=="eval_"
    print("exact Swift train and held samplers: all rows, expected order, original arguments restored")


def view_test():
    torch.manual_seed(37)
    small_slot=1<<20
    for n in (15,31,64):
        a=torch.randn(8192,n,dtype=torch.bfloat16).t().requires_grad_()
        device,view=memory.copy_view(a.detach(),small_slot,pinned=False)
        assert device==a.device and torch.equal(a,view)
        assert view.untyped_storage().nbytes()==small_slot and view.storage_offset()==0
        assert view.shape==a.shape and view.dtype==a.dtype
        # Exercise the actual pack/unpack hook dispatch with a scaled CPU slot.
        module={"torch":torch,"__name__":memory.TARGET_MODULE}
        exec("def loss(x):\n    with torch.autograd.graph.save_on_cpu(pin_memory=True):\n        return (x*x).sum()",module)
        with patch.object(memory,"pack_residual",side_effect=lambda x,default:memory.copy_view(x,small_slot,pinned=False)) as spy:
            value=module["loss"](a)
            value.backward()
            assert spy.call_count==2
        assert torch.equal(a.grad,a.detach()*2)
    with patch.object(memory,"pack_residual") as spy:
        with torch.autograd.graph.save_on_cpu(pin_memory=True):
            y=(a*a).sum()
        assert not spy.called
    print("BF16 scaled views: both length buckets, non-contiguous inputs, values and gradients exact")


if __name__=="__main__":
    assert not torch.cuda.is_available()
    loader_test()
    view_test()
