"""Run a CPU-only mask check using the actual Swift Qwen4 template and control tokens."""

from copy import deepcopy
import json

import numpy as np

import prepare

CALL = {
    "id": "id-0",
    "type": "function",
    "function": {"name": "inspect_scene", "arguments": '{"time":0.75}'},
}


def sample(first):
    initial = {"role": "assistant", "content": "<think>test</think>Checking.", "tool_calls": [CALL]}
    if first is not None:
        initial["loss"] = first
    return {
        "messages": [
            {"role": "system", "content": "Read the scene."},
            {"role": "user", "content": "What moved?"},
            initial,
            {"role": "tool", "tool_call_id": "id-0", "content": "The cube moved."},
            {"role": "assistant", "content": "<think>done</think>The cube.", "loss": True},
        ],
        "tools": json.dumps(
            [
                {
                    "type": "function",
                    "function": {
                        "name": "inspect_scene",
                        "description": "Return the scene at a time.",
                        "parameters": {"type": "object", "properties": {"time": {"type": "number"}}},
                    },
                }
            ]
        ),
        "images": [],
    }


def inspect(template, data):
    row = template.encode(deepcopy(data))
    ids = np.asarray(row["input_ids"])
    loss = np.asarray(row["labels"]) != -100
    frames = np.flatnonzero(ids == template.tokenizer.convert_tokens_to_ids("<|im_start|>"))
    turns = np.flatnonzero(ids == template._think_o_id)
    end = np.flatnonzero(ids == template._im_end_id)
    assert len(turns) == 2
    index = np.searchsorted(end, turns)
    count = [int(loss[a + 1 : end[i] + 1].sum()) for a, i in zip(turns, index, strict=True)]
    assert not any(loss[a] for a in turns)
    result = dict(
        assistant_tokens=count,
        tool_call_start=int((loss & (ids == 248058)).sum()),
        tool_call_end=int((loss & (ids == 248059)).sum()),
        other_tokens=int(loss.sum()) - sum(count),
        frames=len(frames),
    )
    return ids, loss, result


def main():
    prepare.setup()
    result = {}
    views = {}
    for key, first in (("missing", None), ("true", True), ("false", False)):
        views[key] = inspect(prepare.template, sample(first))
        result[key] = views[key][2]
    for ids, loss, r in views.values():
        assert np.array_equal(ids, views["true"][0])
        assert r["assistant_tokens"][1] > 0 and r["other_tokens"] == 0
    assert np.array_equal(views["missing"][1], views["true"][1])
    assert result["false"]["assistant_tokens"][0] == 0 and result["true"]["assistant_tokens"][0] > 0
    assert result["true"]["tool_call_start"] == result["true"]["tool_call_end"] == 1
    assert result["false"]["tool_call_start"] == result["false"]["tool_call_end"] == 0
    print("loss_check", json.dumps(result))


if __name__ == "__main__":
    main()
