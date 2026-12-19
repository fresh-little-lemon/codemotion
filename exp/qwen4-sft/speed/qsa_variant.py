"""Specialize the private QSA kernels on the validated H800 without changing float arithmetic."""
from pathlib import Path
import re
import sys
from types import ModuleType

MASK = '''
        # Packed four-token blocks: one 32-key tile touches at most two bytes;
        # a 64-key tile touches at most three. The row address can exceed int32.
        first_id = blk_base.to(tl.int32) + ((offs_k[0] - tok_base.to(tl.int32)) >> 2)
        off = first_id >> 3
        row = offs_q.to(tl.int64) * stride_st
        col = (NB + 7) // 8
        bits = tl.full((BQ,),0,tl.int32)
        for j in tl.static_range(BK // 32 + 1):
            b = tl.load(SEL + row + off + j, mask=q_mask & (off+j>=0) & (off+j<col), other=0)
            bits |= (b.to(tl.int32) << (8*j))
        base = (first_id & 7)*BLK + ((0-tok_base.to(tl.int32)) & (BLK-1))
        bit = (base[:, None] + tl.arange(0,BK)[None, :]) // BLK
        selected = (((bits[:,None] >> bit) & 1) != 0)
'''


def generate(text, fast=True, dq=(8,1), dk=(8,1), fw=(8,2)):
    """Only replace integer lookup and launch settings. Fail closed after changes to the upstream."""
    if fast:
        token='((sel.to(tl.int32) >> (blk.to(tl.int32) & 7)) & 1) != 0'
        assert text.count(token)==3
        text=text.replace(token,'selected')
        mat=re.compile(r'^        blk = blk_base\[:, None\] \+ .*?^        ok = ',re.M|re.S)
        def repl(match):
            old=match.group(0)
            assert len(old)<750 and 'sel = tl.load(' in old
            tile='kt' if 'kt * BK' in text[:match.start()].split('@triton.jit')[-1] else 'pid_k'
            return MASK.replace('offs_k[0]',tile+'.to(tl.int32) * BK')+'        ok = '
        text,n=mat.subn(repl,text)
        assert n==3
    settings=iter((fw,dq,dk))
    def cfg(m):
        warps,stages=next(settings)
        return 'num_warps=%d,\n            num_stages=%d,'%(warps,stages)
    text,n=re.subn(r'num_warps=8,\s+num_stages=[12],',cfg,text)
    assert n==3
    return text


def load(path, name):
    import importlib.util
    spec=importlib.util.spec_from_file_location(name,str(path))
    module=importlib.util.module_from_spec(spec)
    sys.modules[name]=module
    spec.loader.exec_module(module)
    return module


class Saved:
    def save_for_backward(self,*args):
        self.saved_tensors=args


def install(module, folder, cfg, audit, emit):
    """Keep the same autograd class and source of tile order. Compare all three gradients in audit mode."""
    import torch
    from accelerate_qsa import identical
    import os
    path=Path(folder)/('qsa_variant_'+os.environ.get('RANK','0')+'.py')
    path.write_text(generate(Path(module.__file__).read_text(),**cfg))
    candidate=load(path,'qsa_variant')
    candidate.build_tile_index=module.build_tile_index
    candidate.build_tile_index_pair=module.build_tile_index_pair
    base=module._QSABlockSparseAttn
    fast=candidate._QSABlockSparseAttn
    original=base.forward,base.backward
    events=[0,0]
    def forward(ctx,*args):
        q=args[0]
        ctx.accelerated=(args[-1]==4 and q.shape[-1]==256 and q.is_cuda and q.dtype==torch.bfloat16
                         and q.shape[0]<=262144 and torch.cuda.get_device_capability(q.device)==(9,0))
        if not ctx.accelerated:
            return original[0](ctx,*args)
        if not audit:
            return fast.forward(ctx,*args)
        tmp,ref=Saved(),Saved()
        result=fast.forward(tmp,*args)
        ref_value=original[0](ref,*args)
        if not identical(result,ref_value) or not all(identical(x,y) for x,y in
                zip(tmp.saved_tensors[-2:],ref.saved_tensors[-2:])):
            raise AssertionError('forward output or FP32/LSE differs')
        ctx.scale,ctx.group,ctx.block_size=tmp.scale,tmp.group,tmp.block_size
        ctx.save_for_backward(*tmp.saved_tensors)
        events[0]+=1
        if events[0]==1:
            emit('variant_input',q=list(q.shape),k=list(args[1].shape))
        return result
    def backward(ctx,grad):
        q=ctx.saved_tensors[0]
        if not (ctx.block_size==4 and q.shape[-1]==256 and q.is_cuda and q.dtype==torch.bfloat16
                and q.shape[0]<=262144 and torch.cuda.get_device_capability(q.device)==(9,0)):
            return original[1](ctx,grad)
        result=fast.backward(ctx,grad)
        if audit:
            expected=original[1](ctx,grad)
            for a,b in zip(result[:3],expected[:3]):
                if not identical(a,b):raise AssertionError('sparse attention backward differs')
            events[1]+=1
            if events[1]%10==0:emit('variant_equal',fwd=events[0],bwd=events[1])
        return result
    base.forward=staticmethod(forward)
    base.backward=staticmethod(backward)
