"""Overlap the same BF16 residual transfers with independent sublayers on separate streams."""
import sys
import weakref
from collections import deque
from types import SimpleNamespace
import torch


def install(audit, emit):
    hook=torch.autograd.graph
    old=hook.save_on_cpu
    target="mcore_bridge.model.gpts.qwen4_exp"
    counters=dict(saved=0,restored=0,prefetched=0,verified=0)
    device_state={}
    def state_for(device):
        if device not in device_state:
            with torch.cuda.device(device):
                device_state[device]=SimpleNamespace(down=torch.cuda.Stream(device),
                    up=torch.cuda.Stream(device),stack=[],pending=deque())
        return device_state[device]

    class Shard:
        def __init__(self,x):
            self.device=x.device
            streams=state_for(self.device)
            current=torch.cuda.current_stream(self.device)
            x=x.detach()
            # Pinned storage stays alive through H2D. Keep allocation size
            # uniform exactly like the baseline, but only transfer actual bytes.
            self.host=torch.empty((512<<20)//x.element_size(),dtype=x.dtype,device='cpu',pin_memory=True)
            self.host=self.host[:x.numel()].view(x.shape)
            self.future=None
            self.ready=None
            self.used=False
            while streams.pending and streams.pending[0].query():
                streams.pending.popleft()
            if len(streams.pending)>=2:
                current.wait_event(streams.pending.popleft())
            streams.down.wait_stream(current)
            with torch.cuda.stream(streams.down):
                self.host.copy_(x,non_blocking=True)
                x.record_stream(streams.down)
                self.packed=streams.down.record_event()
                streams.pending.append(self.packed)
            if audit:
                ref=x.cpu()
                self.packed.synchronize()
                if not torch.equal(ref.contiguous().view(torch.uint8),self.host.view(torch.uint8)):
                    raise RuntimeError('D2H bytes changed')
            if len(streams.stack)>160:
                streams.stack[:]=[r for r in streams.stack if r() is not None]
            streams.stack.append(weakref.ref(self))
            counters['saved']+=1

        def start(self):
            if self.future is not None:return
            streams=state_for(self.device)
            streams.up.wait_event(self.packed)
            with torch.cuda.stream(streams.up):
                self.future=self.host.to(self.device,non_blocking=True)
                self.ready=streams.up.record_event()

        def load(self):
            streams=state_for(self.device)
            current=torch.cuda.current_stream(self.device)
            if self.future is not None:
                counters['prefetched']+=1
            self.start()
            current.wait_event(self.ready)
            result=self.future
            result.record_stream(current)
            self.future=None
            self.used=True
            counters['restored']+=1
            # One look-ahead across the checkpoint stack. A reordered or
            # repeated unpack still retrieves its own exact tensor.
            while streams.stack:
                next_item=streams.stack[-1]()
                if next_item is None or next_item.used:
                    streams.stack.pop()
                    continue
                next_item.start()
                break
            if audit:
                if not torch.equal(result.cpu().contiguous().view(torch.uint8),self.host.view(torch.uint8)):
                    raise RuntimeError('H2D bytes changed')
                counters['verified']+=1
            if counters['restored']%81==0:
                emit("residual_copy",**counters)
            return result

    class Transfer(old):
        def __init__(self,pin_memory=False,device_type="cuda"):
            caller=sys._getframe(1).f_globals.get("__name__")
            super().__init__(pin_memory=pin_memory,device_type=device_type)
            if caller!=target or not pin_memory or device_type!='cuda':
                return
            default_pack=self.pack_hook
            default_unpack=self.unpack_hook
            def pack(x):
                if (x.is_cuda and x.dtype==torch.bfloat16 and x.is_contiguous()
                        and x.ndim>=2 and (x.shape[-1]==8192 or tuple(x.shape[-2:])==(4,2048))
                        and 0<x.numel()*2<=512<<20):
                    return Shard(x)
                return default_pack(x)
            self.pack_hook=pack
            self.unpack_hook=lambda data:data.load() if isinstance(data,Shard) else default_unpack(data)
    hook.save_on_cpu=Transfer
