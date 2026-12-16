"""Compare metric parsing with the native trainer's update result."""

import importlib.util
import json
from pathlib import Path


def script(name):
    path = Path(__file__).resolve().parents[1] / "exp/qwen4-sft" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_swanlab_projection_and_update_result(tmp_path):
    metrics = script("metrics")
    status = script("status")
    file = tmp_path / "logging.jsonl"
    rows = [
        {"iteration": "1/5", "loss": 1.7, "model": "private"},
        {"iteration": "1/5", "loss": 1.7, "grad_norm": 1.0},
        {"iteration": "1/5", "eval_loss": 1.6},
        {"iteration": "2/5", "loss": float("nan")},
    ]
    file.write_text("".join(json.dumps(r) + "\n" for r in rows) + '{"iteration":"3/')
    table = metrics.records(file)
    assert table[1] == {
        "train/loss": 1.7,
        "train/grad_norm": 1.0,
        "train/progress": 0.2,
        "eval/loss": 1.6,
    }
    assert table[2] == {"train/progress": 0.4, "health/nonfinite_loss": 1}
    detail, issues = status.steps(file)
    assert detail[1]["eval_loss"] == 1.6 and issues == [[2, "loss"]]
    native = tmp_path / "native.log"
    native.write_text("optimizer seconds 6.36 updated True\noptimizer seconds 2.53 updated False\n")
    assert status.optimizer(native) == {"updated": 1, "skipped": 1}


def test_checkpoint_checks_shards_against_index(tmp_path):
    check = script("status").checkpoint
    (tmp_path / "model.safetensors.index.json").write_text(
        json.dumps({"weight_map": {"a": "001.safetensors"}})
    )
    assert not check(tmp_path)["index_matches"]
    (tmp_path / "001.safetensors").write_bytes(b"test")
    assert check(tmp_path)["index_matches"]
