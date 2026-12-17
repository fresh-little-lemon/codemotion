"""Offline, fixture-only cycle tests. No GPU work, controller or production mount."""

from contextlib import ExitStack, closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

import cycle as c
import batches as b
import dispatch as d
import handoff as h
import prepare
import retire_v8f as old


class Cases(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        base = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=h.HERE))).resolve()
        active = base / "h4"
        active.mkdir()
        self.base = base
        self.model = active / prepare.model
        control = base / "control"
        for mod, settings in [
            (
                d,
                dict(
                    BASE=base,
                    CONTROL=control,
                    PAUSE=control / "pause",
                    WINDOW=control / "exclusive.json",
                ),
            ),
            (
                c,
                dict(
                    BASE=base,
                    CONTROL=control,
                    STATE=control / "state.json",
                    WINDOW=control / "exclusive.json",
                    PAUSE=control / "pause",
                    CURRENT=control / "current.json",
                ),
            ),
            (
                b,
                dict(
                    BASE=base,
                    CONTROL=control,
                    STATE=control / "state.json",
                    CURRENT=control / "current.json",
                    ACTIVE=active,
                    META=active / "cycle.json",
                    HISTORY=base / "history",
                ),
            ),
            (prepare, dict(out=active, manifest=active / "items.jsonl")),
            (
                h,
                dict(
                    NEW=self.model,
                    CLAIM=base / "handoff.lock",
                    STARTED=base / "handoff-started.json",
                    RUNLOG=base / "h4-run.log",
                ),
            ),
        ]:
            stack.enter_context(patch.multiple(mod, **settings))
        self.ports = stack.enter_context(patch.object(old, "containers", return_value=[]))
        self.commands = stack.enter_context(
            patch.object(c.subprocess, "Popen", side_effect=AssertionError("child not allowed"))
        )
        self.quiet = stack.enter_context(patch.object(c, "quiet", return_value=True))
        stack.enter_context(patch.object(h, "emit"))
        self.rows = [dict(id="v8g_" + str(j) * 20, lwm_clip_id=str(j) * 64) for j in range(3)]
        prepare.manifest.write_text("".join(json.dumps(r) + "\n" for r in self.rows))
        self.rec = dict(
            id="c" * 32,
            batch="batch-000001",
            sequence=1,
            epoch=0,
            repeat=False,
            count=3,
            manifest=b.manifest_identity(active),
        )
        b.save(b.CURRENT, self.rec)
        b.save(b.META, self.rec)

    def database(self, complete=True):
        self.model.mkdir(parents=True)
        for lock in ("batch_manager.lock", ".wire.lock"):
            (self.model / lock).touch()
        with closing(sqlite3.connect(self.model / "batch_state.sqlite3")) as db:
            db.executescript(
                """
              create table tasks(item,state,status,active_attempt,record_json,source_json);
              create table attempts(item,record_json,ended_at);
            """
            )
            for j, r in enumerate(self.rows):
                db.execute(
                    "insert into tasks values (?,?,?,?,?,?)",
                    (
                        r["id"],
                        "succeeded" if complete else "running",
                        "success",
                        None,
                        json.dumps({"incident_evidence": j == 2}),
                        json.dumps(r),
                    ),
                )
            db.commit()
        for r in self.rows:
            path = self.model / "trace" / r["id"]
            path.mkdir(parents=True)
            (path / "body").write_text("fixture")
        (self.model / "trace" / "unlisted").mkdir()
        (self.model / "batch_log.jsonl").touch()
        h.RUNLOG.write_text("batch events")

    def test_all_fresh_before_repeat(self):
        paths = [Path(f"/{j}.mp4") for j in range(1510)]
        a, e, _ = b.choose(paths, set(), 0, 1)
        z, e, _ = b.choose(paths, {p.stem for p in a}, e, 2)
        self.assertEqual((len(a), len(z), e), (1254, 256, 0))
        self.assertTrue(set(a).isdisjoint(z))
        repeated, e, _ = b.choose(paths, {p.stem for p in paths}, e, 3)
        self.assertEqual(e, 1)
        self.assertNotEqual(a, repeated)

    def test_exclusive_and_release(self):
        self.quiet.return_value = False
        self.assertFalse(c.window(self.rec, 0))
        self.assertFalse(c.WINDOW.exists())
        self.quiet.return_value = True
        self.assertFalse(c.window(self.rec, 0))
        with self.assertRaises(ValueError):
            c.ack("release", "old-window")
        c.ack("claim", self.rec["id"])
        with patch.object(c.time, "time", return_value=4e9):
            self.assertFalse(c.window(self.rec, 5))
        c.ack("release", self.rec["id"])
        self.quiet.return_value = False
        self.assertFalse(c.window(self.rec, 0))
        self.quiet.return_value = True
        self.assertTrue(c.window(self.rec, 0))
        self.assertFalse(c.WINDOW.exists())
        self.assertEqual(
            b.read(c.CONTROL / "windows" / (self.rec["id"] + ".json"))["reason"], "released"
        )

    def test_unclaimed_deadline(self):
        self.assertFalse(c.window(self.rec, 1))
        with patch.object(c.time, "time", return_value=4e9):
            self.assertTrue(c.window(self.rec, 1))
        self.assertEqual(b.read(c.CONTROL / "windows" / (self.rec["id"] + ".json"))["reason"], "expired")

    def test_paused_or_foreign_client(self):
        gate = d.Admission(os.getppid())
        with patch.object(d, "health", return_value={"reason": None}):
            self.assertTrue(gate.allowed())
            b.save(c.PAUSE, {"reason": "operator"})
            self.assertFalse(gate.allowed())
            c.PAUSE.unlink()
            self.assertTrue(gate.allowed())
        gate.when = 0
        with patch.object(d, "health", return_value={"reason": "external_gpu"}):
            self.assertFalse(gate.allowed())
        gate.when = 0
        with patch.object(d, "health", return_value={"reason": None}):
            self.assertTrue(gate.allowed())
        self.assertFalse(d.Admission(-1).allowed())

    def test_low_disk_never_dispatches(self):
        with patch.object(d.shutil, "disk_usage", return_value=types.SimpleNamespace(free=200 * 2**30)):
            self.assertEqual(d.health()["reason"], "disk")
            self.assertFalse(c.step(0))
            self.commands.assert_not_called()

    def test_blocked_layout(self):
        self.database(False)
        with self.assertRaises(RuntimeError):
            b.retire(self.rec)
        self.assertTrue((self.model / "trace").exists())

    def test_unknown_artifact_is_not_deleted(self):
        self.database()
        self.ports.return_value = ["live"]
        self.assertFalse(b.retire(self.rec))
        self.ports.return_value = []
        self.assertTrue(b.retire(self.rec))
        archive = b.HISTORY / self.rec["batch"]
        moved = archive / "h4" / prepare.model
        self.assertTrue((moved / "batch_log.jsonl").exists())
        self.assertTrue((archive / "h4-run.log").exists())
        self.assertEqual({p.name for p in (moved / "trace").iterdir()}, {"unlisted", self.rows[2]["id"]})
        self.assertTrue(b.retire(self.rec))
        self.assertEqual(b.previous(), (1, 0, {r["lwm_clip_id"] for r in self.rows}))

    def test_foreign_manifest_fails_closed(self):
        self.database()
        prepare.manifest.write_text("unexpected")
        with self.assertRaises(RuntimeError):
            b.retire(self.rec)
        self.assertTrue(self.model.exists())

    def test_nested_legacy_link(self):
        self.database()
        with self.assertRaises(ValueError):
            b.retire(dict(self.rec, batch="../v8b"))
        self.assertTrue(self.model.exists())

    def test_claimed_window_never_times_out(self):
        self.assertFalse(c.window(self.rec, 5))
        c.ack("claim", self.rec["id"])
        with patch.object(c.time, "time", return_value=4e9):
            self.assertFalse(c.window(self.rec, 5))
        self.assertTrue(c.WINDOW.exists())
        self.assertFalse((c.CONTROL / "windows").exists())

    def test_restart_after_archive_rename(self):
        self.database()
        dst = b.HISTORY / self.rec["batch"] / "h4"
        dst.parent.mkdir(parents=True)
        os.rename(b.ACTIVE, dst)
        with patch.object(d, "health", return_value={"reason": None}):
            self.assertTrue(c.step(0))
            self.assertFalse(c.CURRENT.exists())
            self.assertEqual(b.read(dst.parent / "done.json"), self.rec)
            self.assertTrue((dst / prepare.model / "trace" / self.rows[-1]["id"]).exists())
            self.commands.assert_not_called()

    def test_controller_preserves_ongoing_work(self):
        self.database(False)
        with patch.object(d, "health", return_value={"reason": "external_gpu"}):
            self.assertFalse(c.step(0))
        self.assertEqual(b.read(c.STATE)["phase"], "paused")
        self.commands.assert_not_called()
        self.assertTrue(self.model.exists())

    def test_cycle_boundaries(self):
        with patch.object(d, "health", return_value={"reason": None}), patch.object(
            c, "clean_v8f", return_value=True
        ), patch.object(c, "launch") as launch:
            self.assertFalse(c.step(0))
            self.assertEqual(b.read(c.WINDOW)["id"], self.rec["id"])
            c.ack("claim", self.rec["id"])
            self.assertFalse(c.step(0))
            launch.assert_not_called()
            c.ack("release", self.rec["id"])
            self.assertFalse(c.step(0))
            launch.assert_called_once_with(self.rec)
            self.database()
            self.assertTrue(c.step(0))
            self.assertFalse(c.CURRENT.exists())
            self.assertFalse(c.WINDOW.exists())
            self.assertEqual(b.read(c.STATE)["phase"], "archived")
            self.assertEqual(b.previous()[0], 1)

    def test_gated_scheduler_drains_without_scale_down(self):
        import start
        from whitebox_orchestrator import cli
        from collections import deque

        with patch.object(cli, "BatchScheduler", cli.BatchScheduler), patch.object(
            d, "health", return_value={"reason": None}
        ):
            d.install(os.getppid())
            agent = object.__new__(cli.BatchScheduler)
            agent.runner = Mock()
            agent.ctx = types.SimpleNamespace(
                stop=Mock(), settings=types.SimpleNamespace(launch_interval_s=0)
            )
            agent.ctx.stop.is_set.return_value = False
            queue = deque(self.rows.copy())
            pool = Mock()
            pool.submit.side_effect = ["a", "b", "c"]
            pending = {}
            launched = []
            b.save(c.PAUSE, {"at": 1})
            agent._scale_up(pool, pending, launched, queue, 3)
            self.assertEqual(len(queue), 3)
            c.PAUSE.unlink()
            agent._scale_up(pool, pending, launched, queue, 2)
            self.assertEqual(len(pending), 2)
            b.save(c.PAUSE, {"at": 1})
            agent._scale_up(pool, pending, launched, queue, 3)
            self.assertEqual(len(queue), 1)
            self.assertEqual(len(pending), 2)
            c.PAUSE.unlink()
            agent._scale_up(pool, pending, launched, queue, 3)
            self.assertEqual(len(pending), 3)

    def test_missing_release_never_launches(self):
        self.database()
        with patch.object(c, "clean_v8f", return_value=True), patch.object(
            d, "health", return_value={"reason": None}
        ):
            with patch.object(
                old, "tasks", return_value=({"counts": {"running": 3}, "complete": False}, set())
            ):
                with self.assertRaises(RuntimeError):
                    c.step(0)
        self.commands.assert_not_called()


if __name__ == "__main__":
    unittest.main()
