"""Rank-local training telemetry. No collective, device synchronization or tensor capture."""
from collections import defaultdict
from contextlib import contextmanager
from functools import wraps
import json
import os
from pathlib import Path
import sys
import time

import torch

_current = None
_pending = []


def describe(batch):
    result = {}
    for key in ("input_ids", "labels", "pixel_values", "image_grid_thw"):
        tensor = batch.get(key)
        if not torch.is_tensor(tensor):
            continue
        if key == "input_ids":
            result["padded"] = tensor.numel()
            if tensor.device.type == "cpu":
                result["image_tokens"] = int((tensor == 248056).sum())
        elif key == "labels" and tensor.device.type == "cpu":
            result["labels"] = int((tensor != -100).sum())
        elif key == "pixel_values":
            result["pixel_bytes"] = tensor.numel()*tensor.element_size()
        elif key == "image_grid_thw":
            result["images"] = tensor.shape[0]
    lens = batch.get("seq_lens")
    if isinstance(lens,(list,tuple)) and all(isinstance(n,int) for n in lens):
        result["lengths"] = list(lens)
        result["tokens"] = sum(lens)
    return result


def event():
    if torch.cuda.is_initialized():
        marker = torch.cuda.Event(enable_timing=True)
        marker.record()
        return marker


class Update:
    def __init__(self, trainer):
        self.rank = int(os.environ.get("RANK","0"))
        self.path = Path(trainer.args.output_dir)/f"timing-rank{self.rank}.jsonl"
        self.step = trainer.state.iteration+1
        self.expected = trainer.args.num_microbatches
        self.phases = defaultdict(list)
        self.batches = []
        self.success = None

    @contextmanager
    def span(self,name):
        a = event()
        start = time.perf_counter()
        try:
            yield
        finally:
            elapsed = time.perf_counter()-start
            b = event()
            self.phases[name].append((elapsed,a,b))

    def ready(self):
        return all(e is None or e.query() for records in self.phases.values()
                   for _,a,b in records for e in (a,b))

    def write(self):
        cpu,stream = {},{}
        for name,records in self.phases.items():
            cpu[name] = [round(v,6) for v,_,_ in records]
            stream[name] = [round(a.elapsed_time(b)/1000,6)
                            if a is not None and b is not None and a.query() and b.query()
                            else None for _,a,b in records]
        wall = cpu["update"][0]
        ok = len(self.batches)==len(cpu.get("forward",[]))==len(cpu.get("backward",[]))==self.expected
        sums = {k:sum(b.get(k,0) for b in self.batches)
                for k in ("tokens","labels","images","image_tokens","pixel_bytes","padded")}
        row = dict(rank=self.rank,step=self.step,updated=self.success,expected=self.expected,
                   complete_microbatches=ok,wall_s=wall,batches=self.batches,total=sums,
                   host_s=cpu,stream_s=stream)
        with self.path.open("a") as sink:
            print(json.dumps(row,separators=(",",":")),file=sink)
        if self.rank==0:
            totals={name:round(sum(values),3) for name,values in cpu.items()}
            print("q4-time",json.dumps(dict(step=self.step,updated=self.success,n=len(self.batches),
                  complete=ok,host_s=totals,**sums),separators=(",",":")),flush=True)


def drain(final=False):
    # The existing Megatron training loop naturally completes its CUDA work.
    # Keep incomplete event pairs until they are ready. Never force a wait.
    while _pending and (final or len(_pending)>2 or _pending[0].ready()):
        item = _pending.pop(0)
        try:
            item.write()
        except (OSError,RuntimeError,ValueError) as exc:
            print("q4-time unavailable",item.step,type(exc).__name__,flush=True)


def wrap(original, name):
    @wraps(original)
    def measured(*a,**kw):
        if _current is None:
            return original(*a,**kw)
        with _current.span(name):
            return original(*a,**kw)
    return measured


def install(base, schedules):
    trainer = base.BaseMegatronTrainer
    if getattr(trainer,"_q4_telemetry",False):
        return
    trainer._q4_telemetry = True
    original_train = trainer.train_step
    original_prepare = trainer._prepare_batch
    original_log = trainer.on_log
    original_end = trainer.finalize_training
    schedules.forward_step = wrap(schedules.forward_step,"forward")
    schedules.backward_step = wrap(schedules.backward_step,"backward")
    trainer.get_batch = wrap(trainer.get_batch,"get_batch")
    base.finalize_model_grads = wrap(base.finalize_model_grads,"grad_finalize")
    vision = sys.modules.get("mcore_bridge.model.mm_gpts.qwen3_5")
    if vision is not None and hasattr(vision,"Qwen3_5Vit"):
        cls = vision.Qwen3_5Vit
        cls.get_inputs_embeds = wrap(cls.get_inputs_embeds,"vision_embed")
    projection = sys.modules.get("mcore_bridge.model.gpt_model")
    if projection is not None and hasattr(projection,"_packed_token_loss"):
        projection._packed_token_loss = wrap(projection._packed_token_loss,"loss_head")

    @wraps(original_prepare)
    def prepare(self,data,*a,**kw):
        if _current is None:
            return original_prepare(self,data,*a,**kw)
        with _current.span("prepare_batch"):
            _current.batches.append(describe(data))
            return original_prepare(self,data,*a,**kw)
    trainer._prepare_batch = prepare

    if hasattr(base,"_q4_park_masters"):
        original_park=base._q4_park_masters

        @contextmanager
        def parking(optimizer):
            context = original_park(optimizer)
            if _current is None:
                with context as value:
                    yield value
                return
            with _current.span("park"):
                value = context.__enter__()
            try:
                yield value
            except BaseException as exc:
                if not context.__exit__(type(exc),exc,exc.__traceback__):
                    raise
            else:
                with _current.span("restore"):
                    context.__exit__(None,None,None)
        base._q4_park_masters = parking

    @wraps(original_train)
    def train(self,*a,**kw):
        global _current
        drain()
        if not getattr(self,"_q4_profiled_optimizer",False):
            self.optimizer.step = wrap(self.optimizer.step,"optimizer")
            self.config.finalize_model_grads_func = wrap(self.config.finalize_model_grads_func,"finish_grads")
            self._q4_profiled_optimizer = True
        record = _current = Update(self)
        try:
            with record.span("update"):
                result = original_train(self,*a,**kw)
            record.success = result[2] if type(result[2]) is bool else None
            _pending.append(record)
            return result
        finally:
            _current = None
    trainer.train_step = train

    @wraps(original_log)
    def log(self,*a,**kw):
        value = original_log(self,*a,**kw)
        drain()
        return value
    trainer.on_log = log

    @wraps(original_end)
    def end(self,*a,**kw):
        try:
            return original_end(self,*a,**kw)
        finally:
            drain(final=True)
    trainer.finalize_training = end
