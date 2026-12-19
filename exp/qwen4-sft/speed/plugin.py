"""H5 full-training path. Never sets a step count, optimizer, sampler or save hook."""
import json
import os
from pathlib import Path
import sys

MODE="a_b_c_d_e_f_g_h_i_j_l"


def install():
    from swift.megatron.trainers.base import BaseMegatronTrainer
    import torch
    if getattr(BaseMegatronTrainer,"_cm_qsa_active",False):
        return
    if os.environ.get("Q4_SPEED") not in (MODE,MODE+"_live"):
        raise RuntimeError('Unsupported full-training profile. Use Q4_ACCEL=off for the reference.')
    if int(os.environ.get("WORLD_SIZE","0"))!=8 or not torch.cuda.is_available():
        raise RuntimeError('This profile needs a single eight-GPU H5 host')
    rank=int(os.environ['LOCAL_RANK'])
    if torch.cuda.get_device_capability(rank)!=(9,0) or 'H800' not in torch.cuda.get_device_name(rank):
        raise RuntimeError('H800-only QSA profile')
    model=json.loads((Path(os.environ['Q4_MODEL'])/'config.json').read_text())
    cfg=model.get('text_config',model)
    for k,v in dict(head_dim=256,indexer_compress_ratio=4,indexer_n_heads=4,indexer_head_dim=128,
                    indexer_budget=2048,num_attention_heads=16,num_key_value_heads=2).items():
        if cfg.get(k)!=v:raise RuntimeError(f'Unexpected Qwen4 configuration for {k}')
    import accelerate_qsa
    import rank_locality
    def emit(event,**kv):
        if rank==0 and event in ('locality','enabled'):
            print('q4-accel',json.dumps(dict(event=event,**kv)),flush=True)
    rank_locality.apply(emit)
    accelerate_qsa.install(MODE,emit)
    BaseMegatronTrainer._cm_qsa_active=True
    emit('enabled',profile=MODE)


if 'swift.megatron.trainers.base' in sys.modules and os.getenv('RANK') is not None:
    install()
