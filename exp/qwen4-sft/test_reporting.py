"""SwanLab progress export and the training-only preflight."""

import contextlib
import io
import json
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory

import metrics
from train_only import train_only


class ReportingTests(unittest.TestCase):
    def test_log_filters_and_resume(self):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "stdout"
            log.write_bytes(b"example content\npacking checked train 12 13 True\n")
            capture = io.StringIO()
            with contextlib.redirect_stdout(capture):
                at = metrics.milestones(log, 0)
                with log.open("ab") as dst:
                    dst.write(
                        b"private tool data\nTrain:   1%|    | 1/20 [01:02<03:45, 5.00s/it]\npartial"
                    )
                at = metrics.milestones(log, at)
            self.assertEqual(
                capture.getvalue().splitlines(),
                ["packing checked train 12 13 True", "Train:   1%|    | 1/20 [01:02<03:45, 5.00s/it]"],
            )
            self.assertEqual(at, log.stat().st_size - len(b"partial"))

    def test_does_not_multiply_tp_counts(self):
        with TemporaryDirectory() as folder:
            log = Path(folder) / "timing-rank0.jsonl"
            obj = dict(
                step=1,
                complete_microbatches=True,
                wall_s=4.0,
                updated=True,
                total=dict(tokens=500, labels=100, image_tokens=120, images=4),
                batches=[dict(lengths=[300, 200])],
                stream_s=dict(forward=[2.0], backward=[1.0]),
            )
            log.write_text((json.dumps(obj) + "\n") * 2 + "{")
            out = metrics.timings(log)[1]
            self.assertEqual(out["data/tokens_read"], 500)
            self.assertEqual(out["data/packed_rows"], 2)
            self.assertEqual(out["throughput/tokens_per_second"], 125)
            self.assertEqual(out["throughput/supervised_tokens_per_second"], 25)
            self.assertEqual(out["train/optimizer_updated"], 1)

    def test_no_held_preflight(self):
        src = """def _prepare_dataloader(train_dataset, val_dataset=None):
    for split, dataset in [('train', train_dataset), ('held', val_dataset)]:
        assert len(dataset)
    return val_dataset
"""
        env = {}
        exec(train_only(src), env)
        self.assertIsNone(env["_prepare_dataloader"]([1]))
        with self.assertRaises(ValueError):
            train_only("pass")


if __name__ == "__main__":
    unittest.main()
