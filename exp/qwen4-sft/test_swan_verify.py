"""Offline verification including disclosure guards. No token, SDK or cloud required."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock

import swan_verify as verify


class Run:
    def __init__(self, created, slug):
        self.created_at_ts = created
        self.created_at = str(created)
        self.url = "https://swanlab.cn/@hidden/project/runs/" + slug + "/chart"
        self.run_id = "internal-" + slug
        self.project_id = "hidden-project"

    def series(self, metric_type, metric_class):
        assert metric_type == "SCALAR"
        return Mock(json=lambda: {"keys": (
            ["train/loss", "system/memory_gib", "data/input_tokens", "train/private-label",
             "unknown/private-label", "throughput/step_seconds", "timing/forward_seconds"]
            if metric_class == "CUSTOM" else ["private-hardware-id"]
        )})

    def metrics(self, keys, sample):
        assert sample == verify.SAMPLE
        return {"list": [{"key": k, "metrics": [{"data": float("nan") if k == "train/private-label" else 123456.789},
                                                  {"data": "hidden-text"}]} for k in keys]}

    def logs(self, offset, level):
        assert offset == 0
        rows = [] if level in ("INFO", "WARN") else [{"content": "private-console", "level": "ERROR"}]
        return {"logs": rows, "count": len(rows)}


class Verification(unittest.TestCase):
    def setUp(self):
        self.api = Mock()
        self.api.project.return_value.visibility = "PRIVATE"
        self.older, self.newer = Run(1, "old-identifier"), Run(2, "new-identifier")
        self.api.runs_get.return_value = [self.newer, self.older]

    def test_latest_counts_only(self):
        report = verify.inspect_cloud(self.api)
        self.assertTrue(report["latest"])
        self.assertEqual(report["custom"]["series"], 7)
        self.assertEqual(report["custom"]["nonempty"], 6)
        self.assertEqual(report["groups"]["train"]["nonempty"], 1)
        self.assertEqual(report["native_system"]["nonempty"], 1)
        self.assertEqual(report["console"]["ERROR"]["count"], 1)
        self.assertFalse(report["console"]["INFO"]["present"])
        summary = json.dumps(report)
        for fragment in ("hidden", "private-", "identifier", "123456.789"):
            self.assertNotIn(fragment, summary)
        self.api.runs_get.assert_called_once_with(verify.PROJECT, all=True)
        self.api.run.assert_not_called()

    def test_slug_and_latest_guard(self):
        self.api.run.return_value = self.older
        report = verify.inspect_cloud(self.api, "old-identifier")
        self.assertFalse(report["latest"])
        self.assertEqual(verify.verdict(report, verify.arguments(["--require-latest"])), 1)
        self.api.run.return_value = self.newer
        with self.assertRaises(ValueError):
            verify.inspect_cloud(self.api, "old-identifier")

    def test_thresholds_distinguish_absence_from_an_error_record(self):
        report = verify.inspect_cloud(self.api)
        flags = ["--min-train", "1", "--min-system", "1", "--min-data", "1",
                 "--min-throughput", "1", "--min-timing", "1", "--min-native-system", "1"]
        self.assertEqual(verify.verdict(report, verify.arguments(flags)), 0)
        self.assertEqual(verify.verdict(report, verify.arguments(flags + ["--min-info", "1"])), 1)
        self.assertEqual(verify.verdict(report, verify.arguments(["--min-train", "2"])), 1)

    def test_wrong_visibility_and_invalid_selector(self):
        self.api.project.return_value.visibility = "PUBLIC"
        with self.assertRaises(ValueError):
            verify.inspect_cloud(self.api)
        self.api.runs_get.assert_not_called()
        self.api.project.return_value.visibility = "PRIVATE"
        with self.assertRaises(ValueError):
            verify.inspect_cloud(self.api, "../other")
        self.api.run.assert_not_called()

    def test_server_ignores_level_selector(self):
        self.newer.logs = Mock(return_value={"count": 2, "logs": [{"level": "INFO"}, {"level": "info"}]})
        report = verify.inspect_cloud(self.api)
        self.assertEqual(report["console"]["INFO"]["count"], 2)
        self.assertEqual(report["console"]["ERROR"]["server_count"], 2)
        for level in ("DEBUG", "WARN", "ERROR"):
            self.assertEqual(report["console"][level]["count"], 0)

    def test_log_shards_and_incomplete_result(self):
        self.newer.logs = Mock(side_effect=[
            {"count": 3, "logs": [{"level": "INFO"}, {"level": "ERROR"}]},
            {"count": 3, "logs": [{"level": "INFO"}]},
        ])
        result = verify.console_counts(self.newer, "INFO")
        self.assertEqual(result["count"], 2)
        self.assertTrue(result["fully_read"])
        self.newer.logs = Mock(return_value={"count": 3, "logs": [{"level": "INFO"}]})
        result = verify.console_counts(self.newer, "INFO")
        self.assertFalse(result["fully_read"])
        self.assertEqual(result["count"], 1)

    def test_sdk_diagnostics_and_error_are_not_forwarded(self):
        code = """
import os, sys, swan_verify
def fail(args):
    os.write(1, b'private-stdout')
    os.write(2, b'private-stderr')
    raise RuntimeError('private-error')
swan_verify.cloud = fail
sys.exit(swan_verify.main([]))
"""
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parent,
                                capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(json.loads(result.stdout), {"ok": False, "query_failed": True})


if __name__ == "__main__":
    unittest.main()
