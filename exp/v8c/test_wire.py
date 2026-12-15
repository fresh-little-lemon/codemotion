import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import wire


class CaptureTest(unittest.TestCase):
    def test_byte_exact_replay_and_restart(self):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base).resolve()
            trace = root / "trace" / "demo"
            log = trace / "demo.jsonl"
            saved = {}
            for n in (1, 2):
                row = dict(id=str(n), n=n, proxy_run_id="run", response_status=200)
                for key, suffix, raw in [
                    ("request_body", "request", b"abc" * 70000 + bytes([n])),
                    ("response_body", "response", b"data: \xff\r\n\r\n" if n == 1 else b""),
                    ("request_transfer_body", "transfer", b"1\r\nx\r\n0\r\n\r\n"),
                ]:
                    name = f"demo.jsonl.wire/run/{n:08d}.{suffix}.bin"
                    f = trace / name
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(raw)
                    saved[name] = raw
                    row[key + "_file"] = "/trace/" + name
                    row[key + "_bytes"] = len(raw)
                    row[key + "_sha256"] = hashlib.sha256(raw).hexdigest()
                with log.open("a") as out:
                    print(json.dumps(row), file=out)
                if n == 1:
                    f.write_bytes(b"truncated")
                    with self.assertRaises(ValueError):
                        wire.process(root, "demo", compact=True)
                    self.assertTrue(f.exists())
                    f.write_bytes(raw)
                self.assertEqual(wire.process(root, "demo", compact=True), 1)
                self.assertFalse(f.exists())
            self.assertEqual(wire.process(root, "demo", compact=True), 0)
            path = root / "wire-store/demo.sqlite"
            with sqlite3.connect(path) as db:
                name = next(iter(saved))
                self.assertEqual(wire.read(db, name, 65532, 17), saved[name][65532:65549])
            partial = trace / "pending.bin"
            partial.write_bytes(b"unfinished")
            dest = root / "restored"
            wire.restore(path, dest)
            self.assertEqual((dest / partial.name).read_bytes(), partial.read_bytes())
            self.assertEqual((dest / log.name).read_bytes(), log.read_bytes())
            for k, v in saved.items():
                self.assertEqual((dest / k).read_bytes(), v)


if __name__ == "__main__":
    unittest.main()
