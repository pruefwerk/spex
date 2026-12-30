"""Cross-check scheduling and binding against the real native compiler."""

import copy
import shutil
import socket
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from launch import bind, compile_suite, read, snapshot, write
from lifetime import dispatch, observed
from optimizer import check_binding, optimize, validate


class OptimizerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        base = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.initial = base / "initial"
        cls.final = base / "bound"
        src = base / "src"
        snapshot(src)
        compile_suite(src, cls.initial, "schedule")
        cls.plan = optimize(cls.initial)
        endpoints = sorted(set().union(*cls.plan["needs"].values()))
        cls.runtime = dict(
            address="192.168.11.2",
            ports=dict(zip(endpoints, range(20000, 21000))),
            workflow="cdfe2a72-309a-4c0f-9ffa-f840ffbd0311",
        )
        bind(src, **cls.runtime)
        cls.digests = compile_suite(src, cls.final, "schedule")["plans"]

    def folder(self, original):
        return shutil.copytree(
            original, Path(self.enterContext(tempfile.TemporaryDirectory())) / "copy"
        )

    def test_exact_native_coverage(self):
        plan = self.plan
        self.assertEqual(
            (len(plan["needs"]), sum(plan["jobs"].values()), len(plan["priority"])), (10, 19, 2)
        )
        self.assertEqual(
            plan["needs"][plan["priority"][0]], ["graphql", "kafka", "keycloak", "mqtt"]
        )
        self.assertEqual(plan["needs"]["static-data-check"], ["kafka", "mongo"])
        self.assertEqual(
            check_binding(self.initial, self.final, self.runtime, self.digests), self.digests
        )
        with self.assertRaisesRegex(ValueError, "minimum peak 4"):
            optimize(self.initial, limit=3)

    def test_bad_lifetimes_and_case_inventory(self):
        def reject(change):
            plan = copy.deepcopy(self.plan)
            change(plan["waves"])
            with self.assertRaises(ValueError):
                validate(plan, plan["needs"], plan["jobs"], plan["priority"], {}, None, None)

        reject(lambda w: w[0]["stop"].append("kafka"))
        reject(lambda w: w[1]["start"].append("kafka"))
        reject(lambda w: w[0]["active"].remove("keycloak"))
        reject(lambda w: w[0]["cases"].pop())
        reject(lambda w: w[-1]["cases"].append("static-data-check"))
        reject(lambda w: w.reverse())

    def test_missing_and_foreign_dependencies(self):
        path = self.folder(self.initial)
        key = self.plan["priority"][0]
        op = next((path / key / "rendered/operations").glob("assert-graphql*.operation.json"))
        data = op.read_text()
        op.write_text(data.replace("keycloak.invalid", "other.invalid"))
        with self.assertRaisesRegex(ValueError, "ambiguous binding"):
            optimize(path)
        op.unlink()
        with self.assertRaisesRegex(ValueError, "step coverage"):
            optimize(path)
        (path / key / "obligations.json").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete portfolio"):
            optimize(path)

    def test_unknown_or_missing_setup(self):
        path = self.folder(self.initial)
        f = path / "provision.json"
        doc = read(f)
        del doc["requests"]["users"]
        write(f, doc)
        with self.assertRaisesRegex(ValueError, "uncovered setup"):
            optimize(path)

    def test_preserve_claims_and_deadlines(self):
        path = self.folder(self.final)
        k = self.plan["priority"][0]
        f = path / k / "obligations.json"
        base = read(f)
        for change in (
            lambda p: p.update(budgetMs=61000),
            lambda p: p["gates"].pop(),
            lambda p: p["steps"].reverse(),
            lambda p: p["steps"][1].update(claim="other"),
            lambda p: p["steps"][-1]["evidence"].update(timeout="120s"),
        ):
            p = copy.deepcopy(base)
            change(p)
            write(f, p)
            with self.assertRaisesRegex(ValueError, "behavior changed"):
                check_binding(self.initial, path, self.runtime, {})
        with self.assertRaisesRegex(ValueError, "previously executed"):
            check_binding(self.initial, self.final, self.runtime, {k: "not the original digest"})

    def test_unwind_if_acquire_or_collect_fails(self):
        for fail in ("start", "collect", "release"):
            live = []

            @contextmanager
            def activate(scope, last, record):
                if fail == "start" and live:
                    raise RuntimeError("start")
                live.append(scope)
                try:
                    yield scope
                finally:
                    self.assertEqual(live.pop(), scope)
                    if fail == "release" and live:
                        raise RuntimeError("release")

            def run(wave, grants, record):
                self.assertEqual(set.union(*grants), set(wave["active"]))
                if fail == "collect":
                    raise RuntimeError("collect")

            with self.assertRaisesRegex(RuntimeError, fail):
                dispatch(self.plan, activate, run, lambda *_: None)
            self.assertFalse(live)

    def test_live_socket_check(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            ports = {"listener": sock.getsockname()[1]}
            sock.listen()
            self.assertEqual(observed(ports, ports), ["listener"])
            with self.assertRaisesRegex(ValueError, "listener inventory"):
                observed(ports, [])
        self.assertEqual(observed(ports, []), [])


if __name__ == "__main__":
    unittest.main()
