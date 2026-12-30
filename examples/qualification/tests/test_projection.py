"""Contract boundaries tested on fresh native plans. No service is contacted."""

import copy
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from decision import boolean
from launch import compile_suite, read, snapshot, write
from projection import check, evaluate, identity
from pair import ROOT


class Projections(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.initial = tmp / "p"
        snapshot(tmp / "src")
        cls.suite = compile_suite(tmp / "src", cls.initial, "locals")
        cls.policy = tmp / "src/purchasing.rego"

    def plan(self, k):
        return read(self.initial / k / "obligations.json"), read(
            self.initial / k / "projections.json"
        )

    def test_inventory(self):
        counts = {}
        for name in self.suite["plans"]:
            plan, p = self.plan(name)
            self.assertEqual(p["plan"], plan["digest"])
            for native, item in zip(plan["steps"], p["steps"], strict=True):
                self.assertEqual(native["claim"], item["residual"])
                counts[item["kind"]] = counts.get(item["kind"], 0) + 1
        self.assertEqual(counts, {"input": 7, "component": 5, "live": 7})

    def test_independent_inputs_are_bound(self):
        p, q = self.plan("redis-cache-value")
        seeds = self.suite["requests"]
        expected = identity(p, q, seeds)
        other = copy.deepcopy(seeds)
        other["users"]["id"] = "other"
        self.assertEqual(expected, identity(p, q, other))
        other["cache"]["value"] = "expired"
        self.assertNotEqual(expected, identity(p, q, other))
        self.assertFalse(
            check("seed-value", p["steps"][0]["evidence"]["input"], other["cache"], {}, None)[
                "match"
            ]
        )

    def test_published_message_is_not_oracle(self):
        p, q = self.plan("rabbitmq-check")
        a, b = [s["evidence"]["input"] for s in p["steps"]]
        rule = q["steps"][1]["rule"]
        self.assertTrue(check(rule, b, {}, a, None)["match"])
        self.assertFalse(check(rule, b, {}, dict(a, payload="{}"), None)["match"])

    def test_projection_wrong_device(self):
        p, q = self.plan("mqtt-reading-reaches-redpanda-and-graphql-1")
        _, a, _, b = [s["evidence"]["input"] for s in p["steps"]]
        rule = q["steps"][-1]["rule"]
        self.assertTrue(check(rule, b, {}, a, None)["match"])
        b["variables"]["deviceId"] = "other"
        self.assertFalse(check(rule, b, {}, a, None)["match"])

    def test_series_and_document_use_identity(self):
        for case, idx, role in [
            ("influxdb-reading-exists", 0, "series"),
            ("static-data-check", 1, "documents"),
        ]:
            p, q = self.plan(case)
            x = p["steps"][idx]["evidence"]["input"]
            seed = self.suite["requests"][role]
            rule = q["steps"][idx]["rule"]
            self.assertTrue(check(rule, x, seed, {}, None)["match"])
            self.assertFalse(check(rule, x, dict(seed, id="other"), {}, None)["match"])

    def test_policy_identity_and_boolean_domain(self):
        p, _ = self.plan("purchasing-limits")
        x = p["steps"][0]["evidence"]["input"]
        digest = hashlib.sha256(self.policy.read_bytes()).hexdigest()
        with self.assertRaises(ValueError):
            boolean(self.policy, "wrong", x)
        with self.assertRaises(ValueError):
            boolean(self.policy, digest, dict(x, body='{"input":{"goods":true}}'))
        with self.assertRaises(ValueError):
            boolean(self.policy, digest, dict(x, path="/v1/data/other"))

    def test_no_downgrade_on_incomplete_contract(self):
        name = "rabbitmq-check"
        _, p = self.plan(name)
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            (folder / name).mkdir()
            write(folder / "provision.json", dict(self.suite, plans={name: p["plan"]}))
            write(folder / name / "obligations.json", self.plan(name)[0])
            for edit in ("mismatch", "unknown", "missing", "unbound", "class"):
                q = copy.deepcopy(p)
                item = q["steps"][1]
                if edit == "mismatch":
                    q["plan"] = "wrong"
                if edit == "unknown":
                    item["rule"] = "other"
                if edit == "missing":
                    q["steps"].pop()
                if edit == "class":
                    item["kind"] = "component"
                if edit == "unbound":
                    item["source"] = "missing"
                write(folder / name / "projections.json", q)
                with self.assertRaises(ValueError):
                    evaluate(folder, self.policy)


class LocalScope(unittest.TestCase):
    def invoke(self, names):
        import os
        import shutil
        import subprocess

        import yaml

        project = Path(self.enterContext(tempfile.TemporaryDirectory())) / "project"
        snapshot(project)
        shutil.copytree(ROOT / "fixture", project / "fixture", dirs_exist_ok=True)
        (project / "bin").symlink_to(ROOT / "bin")
        suite = project / "derived/kind-suite.yaml"
        doc = yaml.safe_load(suite.read_bytes())
        doc["spec"]["scenarios"] = [p for p in doc["spec"]["scenarios"] if Path(p).stem in names]
        self.assertEqual(len(doc["spec"]["scenarios"]), len(names))
        suite.write_text(yaml.safe_dump(doc, sort_keys=False))
        out = project / "test"
        run = subprocess.run(
            [sys.executable, "-B", project / "fixture/launch.py", "--local", "--out", out],
            env=dict(os.environ, PATH=str(project / "empty")),
            capture_output=True,
            timeout=30,
        )
        self.assertFalse(
            (out / "runtime.json").exists()
            or (out / "managed").exists()
            or list(out.rglob("receipt.json"))
        )
        return run, out

    def test_only_live_steps_cannot_pass_locally(self):
        run, out = self.invoke({"temporal", "custom-echo"})
        self.assertEqual(run.returncode, 3, run.stderr)
        report = read(out / "local.json")
        self.assertEqual(report["counts"], {"live": 2, "requires-live": 2})
        self.assertEqual(report["dischargedGates"], [])
        self.assertIsNone(report["liveVerdict"])

    def test_missing_opa_cannot_silently_leave_a_successful_subset(self):
        run, out = self.invoke({"redis-cache-value", "opa"})
        self.assertEqual(run.returncode, 2, run.stderr)
        self.assertIn(b"Local execution incomplete: FileNotFoundError", run.stdout)
        self.assertFalse((out / "local.json").exists())

    def test_reused_trial_directory_preserves_measurements(self):
        from trial import run

        parent = Path(self.enterContext(tempfile.TemporaryDirectory()))
        write(parent / "observed.json", {"elapsedNs": 1})
        with self.assertRaisesRegex(ValueError, "destination already exists"):
            run("full", parent)
        self.assertEqual(read(parent / "observed.json"), {"elapsedNs": 1})


if __name__ == "__main__":
    unittest.main()
