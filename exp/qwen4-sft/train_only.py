"""Adapt the private pack check to Swift's train-only dataloader without editing its source."""

import ast
import os
import sys
from pathlib import Path


def train_only(source):
    # Only the preflight loop in the provided overlay assumes a validation set.
    # Leave validation code and every optimizer/packing implementation intact.
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef) or node.name != "_prepare_dataloader":
            continue
        for loop in node.body:
            if not isinstance(loop, ast.For) or not isinstance(loop.iter, ast.List):
                continue
            if ast.unparse(loop.iter) != "[('train', train_dataset), ('held', val_dataset)]":
                continue
            lines = source.splitlines(keepends=True)
            if loop.lineno != loop.end_lineno and loop.iter.lineno == loop.iter.end_lineno:
                i = loop.iter.lineno - 1
                before, after = loop.iter.col_offset, loop.iter.end_col_offset
                lines[i] = lines[i][:before] + "[('train', train_dataset)]" + lines[i][after:]
                result = "".join(lines)
                compile(result, "train_only.py", "exec")
                return result
    raise ValueError("Unexpected train/held pack validation loop")


if __name__ == "__main__":
    os.umask(0o077)
    src, dest = map(Path, sys.argv[1:])
    if src.resolve() == dest.resolve():
        raise ValueError("Output must be a separate training overlay")
    dest.write_text(train_only(src.read_text()))
