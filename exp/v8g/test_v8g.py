"""CPU-only checks of launch routing, capture policy, and v8f cleanup boundaries."""

from __future__ import annotations

from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import retire_v8f as old
import start
from whitebox_orchestrator import cli
from whitebox_orchestrator.containers import BatchContainers
from whitebox_orchestrator.layout import OutputLayout
from whitebox_orchestrator.settings import ModelSettings, RunSettings


class BatchTests(unittest.TestCase):
    def test_config_routes_and_retention(self):
        rows = [dict(id=f"v8g_{i:020x}") for i in range(1500)]
        settings = RunSettings.from_file(start.runner / "h4.json")
        spec = ModelSettings.from_file(start.runner / "model.json")
        settings = replace(settings, completed_keep_items=[r["id"] for r in rows[::32]])
        settings.claude_env["CAPTURE_RETAIN_EXCHANGES"] = "3"
        layout = OutputLayout(start.out, spec.model_name)
        routes = start.gateway_map(rows)
        self.assertEqual(len(routes), 1500)
        self.assertEqual(len(settings.completed_keep_items), 47)
        with patch.object(cli, "BatchContainers", BatchContainers):
            start.route_captures(routes)
            batch = cli.BatchContainers("test")
            with patch.object(BatchContainers, "launch", return_value={}) as launch:
                for i in [0, 1, 32]:
                    batch.launch(
                        settings, spec, layout, rows[i], False, session_id=None, attempt_id="attempt"
                    )
                    chosen = launch.call_args.args[1]
                    self.assertEqual(
                        chosen.anthropic_base_url, "http://127.0.0.1:" + str(start.PORTS[i % 2])
                    )
                    cmd = batch.capture_command(settings, chosen, layout, rows[i], attempt_id="attempt")
                    self.assertIn("UPSTREAM=http://host.docker.internal:" + str(start.PORTS[i % 2]), cmd)
                    self.assertEqual("CAPTURE_RETAIN_EXCHANGES=3" in cmd, i == 1)

    def test_scanner_retries_and_skips_unchanged_sample(self):
        with tempfile.TemporaryDirectory(dir=start.out.parent) as d:
            base = Path(d)
            f = base / "trace/v8g_one/v8g_one.jsonl"
            f.parent.mkdir(parents=True)
            f.write_text("a\n")
            seen = {}
            with patch("builtins.print"):
                with patch.object(start, "time"):
                    from unittest.mock import Mock

                    emit = Mock(side_effect=[ValueError(), 1, 1])
                    for _ in range(3):
                        start.scan(base, ["v8g_one"], seen, emit)
                    self.assertEqual(emit.call_count, 2)
                    f.write_text("a\nb\n")
                    start.scan(base, ["v8g_one"], seen, emit)
                    self.assertEqual(emit.call_count, 3)

    def test_unfinished_cannot_retire(self):
        with tempfile.TemporaryDirectory(dir=start.out.parent) as d:
            layout = Path(d)
            with closing(sqlite3.connect(layout / "batch_state.sqlite3")) as con:
                con.executescript(
                    """
                create table tasks(item,state,status,active_attempt,record_json);
                create table attempts(ended_at);
                insert into tasks values('a','running','running','t','{}');
                insert into tasks values('b','succeeded','success',null,'{"incident_evidence":true}');
                insert into attempts values(null);
                """
                )
                for step in range(3):
                    status, protected = old.tasks(layout, {"a", "b"})
                    self.assertEqual(status["complete"], step == 2)
                    self.assertEqual(protected, {"b"})
                    if step == 0:
                        con.execute(
                            "update tasks set state='succeeded',status='success',active_attempt=null"
                        )
                    if step == 1:
                        con.execute("update attempts set ended_at='done'")
                    con.commit()
                with self.assertRaises(RuntimeError):
                    old.tasks(layout, {"a"})

    def test_exact_targets_only(self):
        with tempfile.TemporaryDirectory(dir=start.out.parent) as d:
            root = Path(d).resolve()
            (root / "trace").mkdir()
            (root / "trace/id").mkdir()
            (root / "trace/other").mkdir()
            (root / "whitebox").mkdir()
            (root / "whitebox/id.mp4").touch()
            (root / "whitebox/other.mp4").touch()
            (root / "review").mkdir()
            (root / "goal").mkdir()
            (root / "goal/id.txt").touch()
            self.assertEqual(
                set(old.targets(root, {"id"})),
                {root / "trace/id", root / "whitebox/id.mp4", root / "goal/id.txt"},
            )
            (root / "trace/alias").symlink_to(root / "review")
            with self.assertRaises(RuntimeError):
                old.targets(root, {"alias"})

    def test_manager_completion_ends_capture_watcher(self):
        with tempfile.TemporaryDirectory(dir=start.out.parent) as d:
            with patch.object(start, "scan") as scan:
                with patch.dict(sys.modules, {"wire": types.SimpleNamespace(process=lambda: None)}):
                    with start.wire_watch(Path(d), ["sample"]):
                        pass
            self.assertGreaterEqual(scan.call_count, 1)
            self.assertFalse(any(t.name == "v8g-wire" for t in start.threading.enumerate()))


if __name__ == "__main__":
    unittest.main()
