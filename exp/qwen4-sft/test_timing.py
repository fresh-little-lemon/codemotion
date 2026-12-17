"""Exercise nested step timing with five real CPU data batches and deferred events."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import torch
import q4_timing as timing
from timing_report import summarize


class Event:
    ready=False
    def __init__(self,enable_timing):
        assert enable_timing

    def record(self):
        pass

    def query(self):
        return self.ready

    def elapsed_time(self,other):
        assert self.ready and other.ready
        return 17

    def synchronize(self):
        raise AssertionError("profiling must not introduce waits")


@contextmanager
def park(optimizer):
    try:
        yield
    finally:
        optimizer.restores+=1


class Training:
    def __init__(self,output):
        self.state=SimpleNamespace(iteration=12)
        self.args=SimpleNamespace(output_dir=output,num_microbatches=5)
        self.config=SimpleNamespace(finalize_model_grads_func=lambda:base.finalize_model_grads())
        self.optimizer=SimpleNamespace(step=lambda:True,restores=0)

    def get_batch(self,iterator):
        return self._prepare_batch(next(iterator))

    def _prepare_batch(self,data):
        return data

    def on_log(self,logs):
        return logs

    def finalize_training(self):
        return self.optimizer.restores

    def train_step(self,it):
        with base._q4_park_masters(self.optimizer):
            for i in range(5):
                schedule.forward_step(self,it)
                schedule.backward_step()
            self.config.finalize_model_grads_func()
        return {},0.0,self.optimizer.step()


def record(n):
    return {"seq_lens":[n-2,2], "input_ids":torch.tensor([[248056]+[4]*(n+1)]),
            "labels":torch.tensor([[-100]*(n-1)+[4,5,6]]), "image_grid_thw":torch.ones(1,3),
            "pixel_values":torch.zeros(4,1536)}


base=SimpleNamespace(BaseMegatronTrainer=Training,finalize_model_grads=lambda:None,_q4_park_masters=park)
schedule=SimpleNamespace(forward_step=lambda t,it: t.get_batch(it), backward_step=lambda:None)
timing.install(base,schedule)
batches=[record(i) for i in (10,11,12,13,14)]
with TemporaryDirectory() as out, patch.object(torch.cuda,"Event",Event), \
        patch.object(torch.cuda,"is_initialized",return_value=True):
    trainer=Training(out)
    assert trainer.train_step(iter(batches))[2]
    trainer.on_log({})
    path=Path(out)/"timing-rank0.jsonl"
    assert not path.exists()
    Event.ready=True
    trainer.on_log({})
    logged=json.loads(path.read_text())
    assert logged['complete_microbatches'] and logged['step']==13
    assert logged['total']==dict(tokens=60,padded=70,labels=15,images=5,image_tokens=5,pixel_bytes=122880)
    assert all(len(logged['host_s'][name])==5 for name in ("forward","backward","get_batch","prepare_batch"))
    assert all(len(logged['stream_s'][name])==1 for name in ("update","finish_grads","grad_finalize","park","restore","optimizer"))
    assert logged["stream_s"]["forward"]==[0.017]*5
    report=summarize(Path(out))
    assert report["microbatches"]==5 and report["updates"]==1
    assert report["stream_s"]["forward"]["mean_update_s"]==0.085
    assert report["stream_s"]["forward"]["mean_call_s"]==0.017
    assert trainer.finalize_training()==1
    schedule.forward_step(trainer,iter(batches))  # eval does not contaminate the train window
    assert not timing._pending
print("PASS 5 microbatches, 1 optimizer update, exact token and image sums, deferred CUDA-event handling")
