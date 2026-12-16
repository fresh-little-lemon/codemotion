"""Swift plugin shared with the CPU fit check. No model or device initialization."""
import os
import sys
from itertools import accumulate
from pathlib import Path


def complete_batches(groups, lengths, batch_size):
    """Split only between rows, rounding the pack count up to a full global batch."""
    groups = [list(group) for group in groups]
    for _ in range(-len(groups) % batch_size):
        candidates = ((sum(lengths[i] for i in g), k) for k, g in enumerate(groups) if len(g) > 1)
        total, k = max(candidates, default=(0, -1))
        if k < 0:
            raise ValueError("Not enough multi-row packs for the requested global batch")
        group = groups[k]
        prefix = list(accumulate(lengths[i] for i in group))
        cut = min(range(1, len(group)), key=lambda j: abs(2*prefix[j-1] - total))
        groups[k] = group[:cut]
        groups.append(group[cut:])
    return groups


def install_packing():
    from swift.dataset.packing import PackingDataset
    from swift.template.templates.qwen4_moe import Qwen4MoeTemplate
    original = PackingDataset.__init__
    pack = Qwen4MoeTemplate.packing_row

    def build(self, *args, **kwargs):
        original(self, *args, **kwargs)
        batch = int(os.environ["Q4_GBS"])
        if len(self.packed_idx) % batch:
            sizes = [sum(v) if isinstance(v, list) else v for v in self.dataset["lengths"]]
            self.packed_idx = complete_batches(self.packed_idx, sizes, batch)
            self.packed_length = [sum(sizes[i] for i in g) for g in self.packed_idx]

    PackingDataset.__init__ = build

    def packing_row(self, samples):
        # Transformers 5.26 requires token types for Qwen4 RoPE even for text-only
        # examples. The template produces the tensor only for rows with media.
        for row in samples:
            if "mm_token_type_ids" not in row:
                row["mm_token_type_ids"] = self.create_mm_token_type_ids(row["input_ids"])
        return pack(self, samples)

    Qwen4MoeTemplate.packing_row = packing_row


def oldest_first_for_retention(trainer, output_dir):
    """Swift removes the first N entries, so oldest steps go first."""
    paths = [p for p in Path(output_dir).glob("checkpoint-*")
             if p.is_dir() and p.name.removeprefix("checkpoint-").isdigit()]
    return [str(p) for p in sorted(paths, key=lambda p: int(p.name.split("-")[1]))]


if "Q4_GBS" in os.environ:
    install_packing()
    # Megatron imports trainers before parsing --external_plugins. Avoid importing
    # Megatron in the auxiliary data-loader workers, including spawned workers.
    if "swift.megatron.trainers.base" in sys.modules:
        trainer = sys.modules["swift.megatron.trainers.base"].BaseMegatronTrainer
        trainer._sorted_checkpoints = oldest_first_for_retention
