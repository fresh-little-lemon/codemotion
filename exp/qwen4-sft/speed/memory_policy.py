"""Generate job-private copies of two installed overlays. No edits to upstream or live workers."""
import argparse
import os
from pathlib import Path

CONTROL = '''
def _q4_collect(phase):
    # Allocator already retries after releasing free blocks. Retain the validated
    # synchronization points. Release earlier when a large restore can hit pressure.
    import torch, gc
    free, total = torch.cuda.mem_get_info()
    reserved = torch.cuda.memory_reserved()
    allocated = torch.cuda.memory_allocated()
    headroom = free + reserved - allocated
    if phase == 'restore':
        critical = (headroom < 23 * 2**30 or free < 4 * 2**30)
    else:
        critical = (free < 3 * 2**30 or headroom < 5 * 2**30)
    if critical:
        gc.collect()
        torch.cuda.synchronize()
        torch.cuda.empty_cache()
    elif phase != 'layer':
        torch.cuda.synchronize()
'''


def copy(base, layer, dest):
    src = base.read_text()
    for indent, phase in [(12, "sync"), (8, "restore")]:
        offset = " " * indent
        needle = "\n".join(offset + call for call in
                           ("gc.collect()", "torch.cuda.synchronize()", "torch.cuda.empty_cache()"))
        if src.count(needle) != 1:
            raise RuntimeError("Unexpected Swift memory management; keep original overlays")
        src = src.replace(needle, offset + "_q4_collect(" + repr(phase) + ")")
    other = layer.read_text()
    line = "if layer==40: gc.collect()"
    if other.count(line)!=1:
        raise RuntimeError("Unexpected Qwen4 probe; keep original overlays")
    for name, body in (("base_lean.py",src), ("layers_lean.py",other.replace(line,"if layer==40: _q4_collect('layer')"))):
        text = body + '\n' + CONTROL
        compile(text, name, 'exec')
        (dest/name).write_text(text)
        (dest/name).chmod(0o600)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for key in ("base","layer","dest"):
        p.add_argument(key,type=Path)
    copy(**vars(p.parse_args()))
