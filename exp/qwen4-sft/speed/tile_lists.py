"""Exact QSA tile lists without a stable sort, expanded int32 map, or host max()."""
import torch
import triton
import triton.language as tl


@triton.jit
def _bor(a, b):
    return a | b


@triton.jit(do_not_specialize=['T', 'PITCH'])
def _union(X, Z, T, PITCH, COLS: tl.constexpr):
    i = tl.program_id(0)
    j = tl.program_id(1)
    r = i * 64 + tl.arange(0, 64)
    c = j * COLS + tl.arange(0, COLS)
    bits = tl.load(X + r[:, None].to(tl.int64) * PITCH + c[None, :],
                   (r[:, None] < T) & (c[None, :] < PITCH), other=0)
    out = tl.reduce(bits, 0, _bor)
    tl.store(Z + i * PITCH + c, out, c < PITCH)


@triton.jit(do_not_specialize=['N', 'PITCH'])
def _tiles(U, START, END, Z, N, PITCH, BK: tl.constexpr, WIDTH: tl.constexpr):
    i = tl.program_id(0)
    col = tl.program_id(1) * WIDTH + tl.arange(0, WIDTH)
    lo = tl.load(START + col, col < N, other=0)
    hi = tl.load(END + col, col < N, other=0)
    # Up to BK separate one-token documents per tile. Last byte can straddle a boundary.
    found = tl.full((WIDTH,), 0, tl.int32)
    for byte in tl.static_range(BK // 8 + 1):
        ix = lo // 8 + byte
        inside = (col < N) & (ix * 8 < hi)
        data = tl.load(U + i * PITCH + ix, inside, other=0).to(tl.int32)
        a = tl.maximum(0, lo - ix * 8)
        b = tl.maximum(0, tl.minimum(8, hi - ix * 8))
        found = found | (data & (((1 << b) - 1) & (255 << a)))
    tl.store(Z + i * N + col, found != 0, col < N)


@triton.jit(do_not_specialize=['C'])
def _stable_bin(X, OUT, COUNTS, C, WIDTH: tl.constexpr):
    row = tl.program_id(0)
    col = tl.arange(0, WIDTH)
    active = tl.load(X + row * C + col, col < C, other=0).to(tl.int32)
    count = tl.sum(active, axis=0)
    inclusive = tl.cumsum(active, axis=0)
    # Stable partition. Include the inactive suffix for exact comparisons.
    dest = tl.where(active == 1, inclusive - 1, count + col - inclusive)
    tl.store(OUT + row * C + dest, col, col < C)
    tl.store(COUNTS + row, count)


def tile_mask(sel, first, last, bq, bk):
    t, pitch = sel.shape
    m, n = triton.cdiv(t,bq), triton.cdiv(t,bk)
    opts = dict(device=sel.device)
    u = torch.empty((m,pitch), dtype=torch.uint8, **opts)
    _union[(m, triton.cdiv(pitch,128))](sel, u, t, pitch, 128, num_warps=4)
    # Packed blocks cover consecutive *token* intervals, including every partial tail.
    limits = torch.arange(n+1,dtype=first.dtype,**opts) * bk
    lo = torch.searchsorted(last.contiguous(), limits[:-1], out_int32=True)
    hi = torch.searchsorted(first.contiguous(), limits[1:], out_int32=True)
    result = torch.empty((m,n), dtype=torch.bool, **opts)
    _tiles[(m,triton.cdiv(n,256))](u,lo,hi,result,n,pitch,bk,256,num_warps=4)
    return result


def split(mat):
    r, c = mat.shape
    result = torch.empty((r,c), device=mat.device, dtype=torch.int32)
    counts = torch.empty(r, device=mat.device, dtype=torch.int32)
    _stable_bin[(r,)](mat.contiguous(), result, counts, c, triton.next_power_of_2(c), num_warps=8)
    return result, counts


def install(block, audit, emit):
    prior = block._tile_mask
    original = block._compact_tile_mask
    calls = [0,0]

    def tiles(sel, first, last, bq, bk):
        if bq != 64 or bk not in (32,64) or not sel.is_contiguous() or not sel.numel():
            return prior(sel,first,last,bq,bk)
        result = tile_mask(sel,first,last,bq,bk)
        if audit:
            if not torch.equal(prior(sel,first,last,bq,bk), result):
                raise AssertionError("union of packed query blocks changed")
            calls[0] += 1
        return result

    def partition(mat):
        if mat.shape[1] > 8192 or not mat.numel():
            return original(mat)
        ids, n = split(mat)
        if audit:
            ref, count = original(mat)
            if not torch.equal(n, count) or not torch.equal(ids[:,:ref.shape[1]], ref):
                raise AssertionError("tile count or stable order changed")
            calls[1] += 1
            if calls[1] in (1,100,200) or calls[1] % 250 == 0:
                emit("tiles_equal", unions=calls[0], partitions=calls[1])
        return ids, n

    block._tile_mask = tiles
    block._compact_tile_mask = partition
