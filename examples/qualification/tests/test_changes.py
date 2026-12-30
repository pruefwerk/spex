"""Verify developer selection against real, isolated native compilations."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "fixture"), str(HERE)]
from changes import select
from launch import compile_suite, read, snapshot, write
from trial import regress


class ChangeSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        src = cls.previous / "src"
        snapshot(src)
        plan = compile_suite(src, cls.previous / "initial", "previous")
        cls.inventory = set(plan["plans"])
        write(cls.previous / "runtime.json", {"prefix": "previous"})

    def setUp(self):
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.src = self.out / "src"
        snapshot(self.src)
        self.feature = self.src / "spex/examples/features/mqtt-ingestion.feature"
        self.suite = self.src / "derived/kind-suite.yaml"

    def check_selection(self, changed, expected, roles):
        names = select(self.src, self.previous, self.out, compile_suite)
        self.assertEqual(names, expected)
        self.assertEqual(
            read(self.out / "selection.json"),
            {
                "scope": "compiled-change-only",
                "changed": changed,
                "selected": expected,
                "unexecuted": sorted(self.inventory.difference(expected)),
            },
        )
        if expected:
            plan = compile_suite(self.src, self.out / "initial", "current")
            self.assertEqual(sorted(plan["plans"]), expected)
            self.assertEqual(set(plan["requests"]), roles)

    def test_unchanged(self):
        self.check_selection([], [], set())

    def test_no_cluster_contact_for_empty_selection(self):
        target = self.out / "empty"
        args = [
            sys.executable,
            "-B",
            HERE.parent / "fixture/launch.py",
            "--out",
            target,
            "--changed-from",
            self.previous,
            "--config",
            self.out / "absent",
            "--images",
            self.out / "absent",
            "--address",
            "172.18.0.1",
            "--cluster-uid",
            "unused",
        ]
        result = subprocess.run(
            args, env=dict(os.environ, PATH="/nonexistent"), capture_output=True, timeout=30
        )
        self.assertEqual(result.returncode, 3, result.stderr)
        self.assertEqual(set(read(target / "selection.json")["unexecuted"]), self.inventory)
        self.assertFalse((target / "runtime.json").exists())

    def test_seed_only(self):
        facts = self.src / "givens.json"
        write(facts, dict(read(facts), cacheValue="expired"))
        self.check_selection(["redis-cache-value"], ["redis-cache-value"], {"cache"})

    def test_policy_only(self):
        regress(self.src)
        self.check_selection(["purchasing-limits"], ["purchasing-limits"], {"decision"})

    def test_one_row_selects_entire_outline(self):
        self.feature.write_text(self.feature.read_text().replace("11.0", "12.0"))
        rows = ["mqtt-reading-reaches-redpanda-and-graphql-" + n for n in ("1", "2")]
        self.check_selection(rows[1:], rows, {"ingress", "events", "projection"})

    def require_full_run(self):
        with self.assertRaisesRegex(ValueError, "inventory changed, run the full suite"):
            select(self.src, self.previous, self.out, compile_suite)
        self.assertFalse((self.out / "selection.json").exists())

    def test_new_execution(self):
        self.feature.write_text(self.feature.read_text() + "      | reading-3     | 12.0  |\n")
        self.require_full_run()

    def test_removed_case(self):
        doc = yaml.safe_load(self.suite.read_text())
        doc["spec"]["scenarios"].remove("../cases/static.yaml")
        self.suite.write_text(yaml.safe_dump(doc, sort_keys=False))
        self.require_full_run()


if __name__ == "__main__":
    unittest.main()
