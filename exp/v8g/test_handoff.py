"""Exercise the handoff state machine with mock services. No live launches or signals."""

from contextlib import ExitStack
import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, call

import handoff as h


class HandoffTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=h.HERE)))
        self.names = {"one", "two"}
        self.paths = {k: root / k for k in ["OWNER", "CLAIM", "NEW", "STARTED", "RUNLOG"]}
        self.paths["OWNER"].touch()
        self.paths["NEW"].mkdir()
        stack.enter_context(patch.multiple(h, **self.paths))
        stack.enter_context(patch.object(h.old, "LOCK", root / "wire.lock"))
        h.old.LOCK.touch()
        self.ready = dict(counts={"succeeded": 2}, active_attempts=0, complete=True)
        self.tasks = stack.enter_context(
            patch.object(h.old, "tasks", return_value=(self.ready, {"two"}))
        )
        self.bound = stack.enter_context(patch.object(h.old, "containers", return_value=[]))
        self.targets = stack.enter_context(patch.object(h.old, "targets", return_value=[]))
        self.watch = stack.enter_context(patch.object(h.old, "watcher", return_value=[]))
        self.stop = stack.enter_context(patch.object(h.old, "stop_watcher"))
        self.commands = stack.enter_context(patch.object(h, "checked"))
        self.exec = stack.enter_context(patch.object(h.os, "execv"))
        stack.enter_context(patch.object(h.os, "dup2"))
        stack.enter_context(patch.object(h, "emit"))
        stack.enter_context(patch.object(h.time, "sleep", side_effect=AssertionError("unexpected wait")))

    def test_read_only_transitions(self):
        self.tasks.return_value = ({**self.ready, "complete": False}, set())
        self.assertEqual(h.status(self.names)["phase"], "waiting_tasks")
        self.tasks.return_value = (self.ready, set())
        self.bound.return_value = ["abc"]
        self.assertEqual(h.status(self.names)["phase"], "waiting_containers")
        self.bound.return_value = []
        with h.OWNER.open("r") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            self.assertEqual(h.status(self.names)["phase"], "waiting_manager")
        with h.old.LOCK.open("r") as locked:
            fcntl.flock(locked, fcntl.LOCK_EX)
            self.assertEqual(h.status(self.names)["phase"], "waiting_wire_lock")
        self.targets.side_effect = RuntimeError("nested mount below trace")
        self.assertEqual(h.status(self.names)["phase"], "waiting_mount")
        self.stop.assert_not_called()
        self.commands.assert_not_called()
        self.exec.assert_not_called()

    def test_clean_then_exactly_one_exec(self):
        h.coordinate(self.names, 1)
        h.coordinate(self.names, 1)
        self.assertEqual(
            self.commands.call_args_list,
            [call(["start.py", "check"]), call(["retire_v8f.py", "--apply"])],
        )
        self.exec.assert_called_once_with(
            h.sys.executable, [h.sys.executable, "-Bu", str(h.HERE / "start.py"), "run"]
        )
        self.assertEqual(json.loads(h.STARTED.read_bytes())["run"], "v8g")
        self.targets.assert_called_with(h.old.LAYOUT, {"one"})

    def test_live_v8g_never_arms(self):
        (h.NEW / "batch_state.sqlite3").touch()
        h.coordinate(self.names, 1)
        self.stop.assert_not_called()
        self.commands.assert_not_called()
        self.exec.assert_not_called()

    def test_manager_restart_between_inspections(self):
        self.tasks.return_value = ({**self.ready, "complete": False}, set())
        self.assertEqual(h.handover(self.names), "waiting_tasks")
        self.commands.assert_called_once_with(["start.py", "check"])
        self.stop.assert_not_called()

    def test_drain_then_release_watcher_before_cleanup(self):
        self.watch.return_value = [os.getpid()]
        with h.old.LOCK.open("r") as wire:
            fcntl.flock(wire, fcntl.LOCK_EX)

            def stop():
                fcntl.flock(wire, fcntl.LOCK_UN)
                self.watch.return_value = []

            self.stop.side_effect = stop
            with patch.object(h, "drained", side_effect=[False, True]):
                self.assertEqual(h.handover(self.names), "waiting_wire_drain")
                self.stop.assert_not_called()
                self.assertEqual(h.handover(self.names), "launch")
                self.stop.assert_called_once()
        self.assertEqual(self.commands.call_args_list[-1], call(["retire_v8f.py", "--apply"]))

    def test_retirement_failure_blocks_dispatch(self):
        self.commands.side_effect = [None, h.subprocess.CalledProcessError(1, "retire")]
        with self.assertRaises(h.subprocess.CalledProcessError):
            h.handover(self.names)
        self.exec.assert_not_called()

    def test_unretired_files_block_dispatch(self):
        self.targets.return_value = [h.NEW / "unretired"]
        self.assertEqual(h.handover(self.names), "verify_retirement")
        self.exec.assert_not_called()


if __name__ == "__main__":
    unittest.main()
