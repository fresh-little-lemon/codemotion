"""Build the exact packed QSA bitmap from full block IDs without token expansion."""
import inspect
import textwrap
import torch
import triton
import triton.language as tl


@triton.jit(do_not_specialize=["WORDS", "NB"])
def _mark(ID, TOK, BASE, PACK, DATA, K: tl.constexpr, R: tl.constexpr,
          WORDS, NB, TILE: tl.constexpr):
    row = tl.program_id(0)
    offsets = tl.arange(0, TILE)
    first = tl.load(TOK + row)
    target = tl.load(BASE + row)
    source = tl.load(PACK + row)
    i = tl.load(ID + row * K + offsets, mask=offsets < K, other=-1)
    blk = target + (i - source)
    pos = row - first
    # The original expanded tail always contains an invalid slot. The reference
    # maps all such writes to column NB, including a partial final byte.
    tail = target + pos // R
    blk = tl.where(offsets == K, tail, blk)
    blk = tl.where(offsets == K + 1, NB, blk)
    enabled = ((offsets < K) & (i >= 0)) | ((offsets == K) & ((pos + 1) % R != 0))
    enabled = enabled | ((offsets == K + 1) & (NB % 8 != 0))
    ptr = DATA + row.to(tl.int64) * WORDS + (blk // 32)
    tl.atomic_or(ptr, 1 << (blk % 32), mask=enabled, sem="relaxed")


def block_form(chosen, layout, ratio, cu):
    total, width = chosen.shape
    assert chosen.dtype == torch.int32 and chosen.is_contiguous()
    pitch = (layout.num_blocks + 7) // 8
    words = (pitch + 3) // 4
    device = chosen.device
    tok = layout.token_start.int()
    base = layout.token_block_start.int()
    length = cu[1:] - cu[:-1]
    blocks = length // ratio
    # Only full blocks count in the indexer's pack-space numbering.
    offsets = torch.cumsum(blocks, 0) - blocks
    src = torch.repeat_interleave(offsets.int(), length.long(), output_size=total)
    packed = torch.zeros(total, words, device=device, dtype=torch.int32)
    _mark[(total,)](chosen, tok, base, src, packed, width, ratio, words,
                    layout.num_blocks, triton.next_power_of_2(width + 2), num_warps=4)
    sel = packed.view(torch.uint8)[:, :pitch].contiguous()
    hi = torch.arange(total, device=device, dtype=torch.int32)
    return sel, tok, hi, base, tok, layout.block_first_token.int(), layout.block_last_token.int()


def install(idx, kern, active, audit, check, emit):
    orig_form = kern._block_form
    select = idx.QSAIndexer.select_token_indices_thd
    if not audit:
        # Keep exactly the installed Q/K projection, pooling and RoPE. Only replace
        # the final conversion after _score_packed_blocks returns.
        code = textwrap.dedent(inspect.getsource(select))
        marker = "    k = top_blocks.shape[1]"
        if code.count(marker) != 1 or "return result.flatten(1)" not in code:
            raise RuntimeError("review the installed QSA indexer before enabling direct masks")
        code = code[:code.index(marker)] + "    return top_blocks.int().masked_fill_(~keep, -1)\n"
        # Reference the real module globals. Scoring may be instrumented after installation.
        ns = {}
        exec(compile(code, "<packed-block-selection>", "exec"), vars(idx), ns)
        compact = ns["select_token_indices_thd"]
        def choose(self, *args, **kwargs):
            if active.get() is None or self.compress_ratio < 2:
                return select(self, *args, **kwargs)
            return compact(self, *args, **kwargs)
        idx.QSAIndexer.select_token_indices_thd = choose

    def compute(indices, layout, ratio):
        if active.get() is None or ratio < 2:
            return orig_form(indices, layout, ratio)
        cache, replay, group = active.get()
        choice, cu = cache.pop("bitmap")
        if not audit:
            return block_form(indices, layout, ratio, cu)
        got = block_form(choice, layout, ratio, cu)
        ref = orig_form(indices, layout, ratio)
        check(all(torch.equal(a,b) for a,b in zip(got, ref)), "packed bitmap mismatch", group)
        if cache["layer"] == 4:
            emit("bitmap_equal", replay=replay, tokens=indices.shape[0])
        return ref

    kern._block_form = compute
