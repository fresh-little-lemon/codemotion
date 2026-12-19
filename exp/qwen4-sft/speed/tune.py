"""Time QSA components on synthetic packed inputs. Never feed a tune sample to the trainer."""
import json
import math
import os
from pathlib import Path
import statistics
import sys
import torch
import triton
from qsa_variant import generate, load, Saved
import tile_lists

home=Path.cwd()
src=Path(sys.argv[1])
device=int(sys.argv[2])
torch.cuda.set_device(device)
torch.manual_seed(528)
ref=load(src,"reference")
ref._tile_mask=tile_lists.tile_mask
ref._compact_tile_mask=tile_lists.split


def measure(fn, n=3):
    fn()
    torch.cuda.synchronize()
    times=[]
    for _ in range(n):
        a,b=torch.cuda.Event(enable_timing=True),torch.cuda.Event(enable_timing=True)
        a.record()
        fn()
        b.record();b.synchronize()
        times.append(a.elapsed_time(b))
    return statistics.median(times)


class Timed:
    def __init__(self,fn,lab):
        self.fn=fn;self.lab=lab
    def __getitem__(self,grid):
        def call(*args,**kw):
            t=measure(lambda:self.fn[grid](*args,**kw))
            stats[self.lab]=round(t,4)
            return self.fn[grid](*args,**kw)
        return call


def build(n,group):
    dims=(n,group,256)
    rng=dict(device='cuda',dtype=torch.bfloat16)
    q=torch.randn(dims,**rng)
    k,v=(torch.randn((n,1,256),**rng)for _ in range(2))
    grad=torch.randn(dims,**rng)
    pos=torch.arange(n,dtype=torch.int32,device='cuda')
    cuts=[0,53,257,n-1003,n] if n>2048 else [0,29,51,n]
    lo,hi,base,first,last=[],[],[],[],[]
    for l,r in zip(cuts,cuts[1:]):
        lo.extend([l]*(r-l));hi.extend(range(l,r));base.extend([len(first)]*(r-l))
        for j in range(l,r,4):
            first.append(j);last.append(min(j+3,r-1))
    lo,hi,base,first,last=[torch.tensor(x,dtype=torch.int32,device='cuda')for x in (lo,hi,base,first,last)]
    sel=torch.randint(0,256,(n,(len(first)+7)//8),dtype=torch.uint8,device='cuda')
    if n>8192:
        # 1-2K visible tokens per query, dense union across queries.
        sel.bitwise_and_(torch.randint_like(sel,0,256))
        sel.bitwise_and_(torch.randint_like(sel,0,256))
        sel.bitwise_and_(torch.randint_like(sel,0,256))
        sel.bitwise_and_(torch.randint_like(sel,0,256))
    return (q,k,v,sel,lo,hi,base,lo,first,last,1/16,4),grad


def sample(mod,args,grad):
    ctx=Saved()
    out=mod._QSABlockSparseAttn.forward(ctx,*args)
    grads=mod._QSABlockSparseAttn.backward(ctx,grad)
    return (out,)+ctx.saved_tensors[-2:]+grads[:3]


def identical(a,b):
    return torch.equal(a.contiguous().view(torch.uint8),b.contiguous().view(torch.uint8))


def configure(name,cfg):
    if name=='base':mod=ref
    else:
        temp=home/(name+'.py')
        temp.write_text(generate(src.read_text(),**cfg))
        mod=load(temp,name)
        mod._tile_mask=tile_lists.tile_mask
        mod._compact_tile_mask=tile_lists.split
    for label in ('fwd','dq','dkdv'):
        key='_qsa_bs_'+label+'_kernel'
        setattr(mod,key,Timed(getattr(mod,key),label))
    return mod


def cases():
    yield 'base',{}
    if os.environ.get('Q4_FORWARD')=='1':
        for w,s in [(4,1),(4,2),(4,3),(8,1),(8,2),(8,3),(4,4),(8,4)]:
            yield 'fw_%d_%d'%(w,s),dict(fast=True,dq=(4,1),dk=(4,2),fw=(w,s))
        return
    for fast in [True,False]:
        for warps,stages in [(8,1),(4,1),(4,2),(8,2),(8,3),(4,3)]:
            if not fast and (warps,stages)==(8,1):continue
            cfg=dict(fast=fast,dq=(warps,stages),dk=(warps,stages),fw=(8,2))
            yield 'v%d_%d_%d'%(fast,warps,stages),cfg


def main():
    global stats
    inputs=[build(t,g)for t,g in [(133,2),(515,1),(2303,2),(32768,2)]]
    stats={}
    expected=[sample(ref,*i)for i in inputs]
    print('ref data ready',device, flush=True)
    for idx,(name,cfg) in enumerate(cases()):
        if idx and (idx-1)%8!=device:continue
        try:
            mod=configure(name,cfg)
            checks=[]
            stats={}
            for i,(args,g) in enumerate(inputs):
                result=sample(mod,args,g)
                checks.append([identical(a,b) for a,b in zip(result,expected[i])])
            print(json.dumps(dict(device=device,variant=name,cfg=cfg,ms=stats,exact=checks)),flush=True)
        except Exception as e:
            print(name,type(e).__name__,str(e)[:570],flush=True)
    print('done',device,flush=True)


if __name__=='__main__':
    main()
