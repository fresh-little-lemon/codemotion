"""Place pinned allocations and worker threads on the socket local to each H800."""
import os
from pathlib import Path
import subprocess


def expand(raw):
    result=set()
    for spec in raw.strip().split(','):
        ends=list(map(int,spec.split('-')))
        result.update(range(ends[0],ends[-1]+1))
    return result


def apply(emit):
    rank=int(os.environ['LOCAL_RANK'])
    addresses=subprocess.check_output(['nvidia-smi','--query-gpu=pci.bus_id',
                                      '--format=csv,noheader'],text=True).splitlines()
    if len(addresses)!=8 or int(os.environ['WORLD_SIZE'])!=8:
        raise ValueError('The topology arm requires one complete H800 host')
    bus=addresses[rank].strip().lower()[-12:]
    folder=Path('/sys/bus/pci/devices')/bus
    node=int((folder/'numa_node').read_text())
    if node<0:
        raise RuntimeError('Cannot discover the local NUMA node')
    allowed=os.sched_getaffinity(0)
    available=expand((Path('/sys/devices/system/node')/f'node{node}'/'cpulist').read_text()) & allowed
    if len(available)<8:
        raise RuntimeError('Unexpected CPU placement')
    # Restrict to socket, not individual cores. OpenMP / CPU offload threads
    # created after plugin import inherit the socket mask.
    os.sched_setaffinity(0,available)
    emit('locality',bus=bus,node=node,cpus=len(available))
