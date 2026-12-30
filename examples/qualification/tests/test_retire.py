"""Fresh compilation and stubbed Kubernetes retirement. No cluster or retained run needed."""

import json
import os
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
import pair
import retire
from launch import compile_suite, snapshot
from optimizer import optimize
from pair import read, write

PASS = dict(status="passed", reason="all required observations attested")
MISMATCH = dict(status="failed", reason="explicit mismatch at assertion")


class Capacity(unittest.TestCase):
    def test_native_limits_and_complete_coverage(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        snapshot(base / "src")
        compile_suite(base / "src", base / "initial", "retire")
        schedule = optimize(base / "initial", minimize_exposure=True)
        plan = retire.capacity(base / "initial", schedule)
        self.assertEqual(len(plan["order"]), 10)
        self.assertEqual(
            plan["hard"],
            {
                "count/jobs.batch": "4",
                "count/pods": "4",
                "count/configmaps": "3",
                "count/secrets": "2",
            },
        )
        self.assertEqual(len(plan["last"]), 5)
        for key in schedule["priority"]:
            self.assertEqual(
                plan["secrets"][key], ["keycloak-client-credentials", "mqtt-probe-credentials"]
            )
        for change in (
            lambda s: s["waves"].pop(),
            lambda s: s["waves"].append(s["waves"][0]),
            lambda s: s["jobs"].update({plan["order"][0]: 1}),
        ):
            bad = deepcopy(schedule)
            change(bad)
            with self.assertRaises(ValueError):
                retire.capacity(base / "initial", bad)
        next((base / "initial").glob("*/kuttl/*/*-op-*.yaml")).unlink()
        with self.assertRaises(ValueError):
            retire.capacity(base / "initial", schedule)

    def test_inventory_only_ignores_system_ca(self):
        rows = ["j ju", "p pu", "kube-root-ca.crt ca\ni iu", "s su"]
        with patch.object(retire, "kube", side_effect=rows):
            self.assertEqual(
                retire.inventory(),
                dict(
                    jobs={"j": "ju"}, pods={"p": "pu"}, configmaps={"i": "iu"}, secrets={"s": "su"}
                ),
            )
        with patch.object(retire, "kube", return_value="same x\nsame y"):
            with self.assertRaises(ValueError):
                retire.inventory()

    def test_uid_preconditions_and_protected_names(self):
        with patch.object(retire, "kube") as api:
            for args in [
                ("pods", "pod", "u"),
                ("jobs", "j", ""),
                ("secrets", "a/b", "u"),
                ("configmaps", "kube-root-ca.crt", "ca"),
                ("jobs", "..", "u"),
            ]:
                with self.assertRaises(ValueError):
                    retire.remove(*args)
            api.assert_not_called()
            retire.remove("jobs", "job", "uid")
            self.assertEqual(
                api.call_args.args, ("delete", "--raw", retire.PATHS["jobs"] + "/job", "-f", "-")
            )
            options = json.loads(api.call_args.kwargs["data"])
            self.assertEqual(options["preconditions"], {"uid": "uid"})
            self.assertEqual(options["propagationPolicy"], "Foreground")


class Retirement(unittest.TestCase):
    def stub(self, field, **kwargs):
        return self.enterContext(patch.object(retire, field, **kwargs))

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        initial = self.root / "initial"
        names = ["first", "middle", "last"]
        # A Secret is needed again after an intervening wave that uses a different one.
        for name, secret in zip(names, ["shared", "other", "shared"]):
            path = initial / name / "kuttl" / name
            path.mkdir(parents=True)
            write(
                initial / name / "obligations.json",
                dict(steps=[dict(type="redpanda.snapshotOffsets")]),
            )
            env = dict(valueFrom=dict(secretKeyRef=dict(name=secret, key="key")))
            write(
                path / "02-op-read.yaml",
                dict(spec=dict(template=dict(spec=dict(containers=[dict(env=[env])])))),
            )
        write(initial / "provision.json", dict(plans={n: n for n in names}))
        write(self.root / "secret-uids.json", dict(shared="s", other="o"))
        self.b = retire.Budget(
            self.root, dict(jobs={n: 1 for n in names}, waves=[dict(cases=[n]) for n in names])
        )
        hard = self.b.plan["hard"]
        self.quota = dict(metadata=dict(uid="quota"), spec=dict(hard=hard.copy()))
        self.cluster = self.stub("cluster", return_value="cluster")
        self.ns = self.stub("identity", return_value="namespace")
        self.post = self.stub("post", return_value=self.quota)
        self.resource = self.stub("resource", return_value=self.quota)
        self.inventory = self.stub("inventory")
        self.remove = self.stub("remove")
        self.state({})
        self.b.ensure("cluster", "namespace")
        self.prepare("first", {"shared": "s"})

    def state(self, secrets):
        end = dict(jobs={}, pods={}, configmaps={}, secrets=secrets)
        counts = {retire.COUNT[k]: str(len(v) + int(k == "configmaps")) for k, v in end.items()}
        self.quota["status"] = dict(hard=self.b.plan["hard"].copy(), used=counts)
        self.inventory.return_value = end

    def prepare(self, name, active):
        self.folder = self.root / "managed-results" / name
        self.folder.mkdir(parents=True)

        def obj(label):
            return dict(metadata=dict(namespace="spex-test", name=label, uid=name + "-" + label))

        job, pod, offset = map(obj, ["job", "pod", "offset"])
        pod["metadata"]["ownerReferences"] = [
            dict(controller=True, kind="Job", uid=name + "-job", name="job")
        ]
        pod.update(
            status=dict(phase="Succeeded"),
            spec=dict(volumes=[dict(name="operation-input", configMap=dict(name="input"))]),
        )
        write(
            self.folder / "target.json",
            dict(
                ClusterUID="cluster",
                NamespaceUID="namespace",
                InputUID=name + "-input",
                Fixture=dict(digest=name),
            ),
        )
        write(
            self.folder / "receipt.json",
            dict(digest=name, steps=[dict(type="redpanda.snapshotOffsets")]),
        )
        write(
            self.folder / "step-01.json",
            dict(
                InputUID=name + "-input",
                Digest=name,
                JobUID=name + "-job",
                PodUID=name + "-pod",
                Job=job,
                Pod=pod,
                Offsets=offset,
            ),
        )
        self.start = dict(
            jobs={"job": name + "-job"},
            pods={"pod": name + "-pod"},
            configmaps={"input": name + "-input", "offset": name + "-offset"},
            secrets=active,
        )
        self.inventory.return_value = self.start

    def test_shared_secret_lifetime_and_final_release(self):
        self.assertEqual(self.b.plan["hard"]["count/secrets"], "2")
        self.b.ensure("cluster", "namespace")
        self.post.assert_called_once()
        with self.assertRaises(ValueError):
            self.b.finish()
        for name, active, keep, verdict in [
            ("first", {"shared": "s"}, {"shared": "s"}, PASS),
            ("middle", {"shared": "s", "other": "o"}, {"shared": "s"}, MISMATCH),
            ("last", {"shared": "s"}, {}, PASS),
        ]:
            if name != "first":
                self.prepare(name, active)
            self.state(keep)
            with patch.object(
                retire, "inventory", side_effect=[self.start, self.inventory.return_value]
            ):
                self.b.complete(name, verdict)
            self.assertCountEqual(
                [c.args for c in self.remove.call_args_list],
                [
                    ("jobs", "job", name + "-job"),
                    ("configmaps", "input", name + "-input"),
                    ("configmaps", "offset", name + "-offset"),
                ]
                + [("secrets", k, v) for k, v in active.items() if k not in keep],
            )
            self.remove.reset_mock()
            self.assertTrue((self.folder / "receipt.json").is_file())
        self.b.finish()
        self.assertEqual(
            [x["status"] for x in read(self.root / "retirement.json")["events"]],
            ["passed", "failed", "passed"],
        )

    def test_reject_out_of_order_incomplete_and_error(self):
        for name, v in [
            ("middle", PASS),
            ("first", dict(status="inconclusive")),
            ("first", dict(status="failed", reason="timeout")),
        ]:
            with self.assertRaises(ValueError):
                self.b.complete(name, v)
        self.remove.assert_not_called()

    def test_exact_live_membership(self):
        for kind, objects in self.start.items():
            for mutation in ("new", "removed", "replaced"):
                with self.subTest(kind=kind, mutation=mutation):
                    bad = deepcopy(self.start)
                    key = next(iter(objects))
                    if mutation == "removed":
                        del bad[kind][key]
                    else:
                        bad[kind]["extra" if mutation == "new" else key] = "foreign"
                    self.inventory.return_value = bad
                    with self.assertRaises(ValueError):
                        self.b.complete("first", PASS)
        self.remove.assert_not_called()

    def test_foreign_or_unfinished_records(self):
        for file, field, value in [
            ("target", "ClusterUID", "wrong"),
            ("target", "NamespaceUID", "wrong"),
            ("receipt", "digest", "other"),
            ("step-01", "InputUID", "other"),
            ("step-01", "JobUID", "other"),
            ("step-01", "PodUID", "other"),
            ("step-01", "Pod.metadata.namespace", "other"),
            ("step-01", "Pod.status.phase", "Running"),
            ("step-01", "Pod.metadata.ownerReferences.0.controller", False),
            ("step-01", "Pod.metadata.ownerReferences.0.controller", 1),
            ("step-01", "Pod.metadata.ownerReferences.0.name", "wrong-job"),
            ("step-01", "Pod.metadata.ownerReferences.0.uid", "other"),
            ("step-01", "Pod.metadata.ownerReferences.0.kind", "ReplicaSet"),
            ("step-01", "Offsets.metadata.uid", "first-input"),
        ]:
            with self.subTest(field=field):
                path = self.folder / (file + ".json")
                original = read(path)
                row = doc = deepcopy(original)
                *keys, last = field.split(".")
                for k in keys:
                    row = row[int(k) if k.isdigit() else k]
                row[last] = value
                write(path, doc)
                with self.assertRaises(ValueError):
                    self.b.complete("first", PASS)
                write(path, original)
        self.remove.assert_not_called()

    def test_identity_and_quota_drift_before_delete(self):
        for obj in [self.cluster, self.ns]:
            obj.return_value = "another"
            with self.assertRaises(ValueError):
                self.b.complete("first", PASS)
            obj.return_value = "cluster" if obj is self.cluster else "namespace"
        for change in [
            dict(metadata=dict(uid="replaced")),
            dict(metadata=dict(uid="quota", deletionTimestamp="now")),
            dict(spec=dict(hard={})),
        ]:
            self.resource.side_effect = [self.quota, dict(self.quota, **change)]
            with self.assertRaises(ValueError):
                self.b.complete("first", PASS)
        self.remove.assert_not_called()

    def test_no_completion_on_delete_or_settlement_failure(self):
        self.remove.side_effect = RuntimeError("conflict")
        with self.assertRaises(RuntimeError):
            self.b.complete("first", PASS)
        self.remove.side_effect = None
        with patch.object(retire, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 81]
            with self.assertRaises(TimeoutError):
                self.b.complete("first", PASS)
        self.assertFalse(self.b.trace)
        self.assertFalse((self.root / "retirement.json").exists())

    def test_wait_for_both_correct_quota_usage_and_actual_inventory(self):
        self.state({"shared": "s"})
        stale = deepcopy(self.quota)
        stale["status"]["used"]["count/pods"] = "1"
        self.resource.side_effect = [stale, self.quota, self.quota]
        self.inventory.side_effect = [self.start, self.inventory.return_value]
        with patch.object(retire.time, "sleep") as sleep:
            self.assertEqual(self.b.settle(retire.empty({"shared": "s"})), self.quota["status"])
            self.assertEqual(sleep.call_count, 2)

    def prepare_pair(self):
        image = "sha256:" + "1" * 64
        write(
            self.root / "managed-target.json",
            dict(
                clusterUID="cluster",
                namespaceUID="namespace",
                node="kind-control-plane",
                images={"probe:dev": image},
            ),
        )
        path = self.folder / "step-01.json"
        record = read(path)
        record["Pod"]["spec"].update(
            nodeName="kind-control-plane", containers=[dict(image="probe:dev")]
        )
        record["Pod"]["status"]["containerStatuses"] = [dict(imageID=image)]
        record["ImageID"] = image
        write(path, record)
        return record

    def test_pair_requires_expected_image_and_node_for_every_probe(self):
        record = self.prepare_pair()
        receipt = read(self.folder / "receipt.json")
        receipt["steps"].append(dict(type="redis.get"))
        write(self.folder / "receipt.json", receipt)
        with (
            patch.object(pair, "identity", return_value="namespace"),
            patch.object(pair, "cluster", return_value="cluster"),
            patch.dict(os.environ, KUBECONFIG="absent"),
            patch.object(pair.sp, "run") as command,
            patch.object(self.b, "complete") as done,
        ):
            command.return_value = Mock(stdout=json.dumps(PASS), returncode=0)
            for change in ("node", "tag", "record", "status", "both"):
                with self.subTest(change=change):
                    wrong = deepcopy(record)
                    spec = wrong["Pod"]["spec"]
                    if change == "node":
                        spec["nodeName"] = "other"
                    if change == "tag":
                        spec["containers"][0]["image"] = "other:dev"
                    if change in ("record", "both"):
                        wrong["ImageID"] = "sha256:" + "2" * 64
                    if change in ("status", "both"):
                        wrong["Pod"]["status"]["containerStatuses"][0]["imageID"] = (
                            "sha256:" + "2" * 64
                        )
                    write(self.folder / "step-02.json", wrong)
                    command.reset_mock()
                    with self.assertRaisesRegex(
                        ValueError,
                        "foreign probe node" if change == "node" else "unexpected probe image",
                    ):
                        pair.run(self.root, "managed", [], ["first"], self.b)
                    self.assertEqual(
                        [c.args[0][2] for c in command.call_args_list], ["collect", "verify"]
                    )
                    done.assert_not_called()
                    self.assertFalse((self.root / "managed-results/first.json").exists())

    def test_pair_requires_native_replay_before_retirement(self):
        self.prepare_pair()

        def outcome(v, code):
            return Mock(stdout=json.dumps(v), returncode=code)

        with (
            patch.object(pair, "identity", return_value="namespace"),
            patch.object(pair, "cluster", return_value="cluster"),
            patch.dict(os.environ, KUBECONFIG="absent"),
            patch.object(pair.sp, "run") as command,
            patch.object(self.b, "complete") as done,
        ):
            receipt = self.folder / "receipt.json"
            saved = read(receipt)
            receipt.unlink()
            command.return_value = outcome(PASS, 0)
            with self.assertRaisesRegex(ValueError, "incomplete collection"):
                pair.run(self.root, "managed", [], ["first"], self.b)
            done.assert_not_called()
            command.reset_mock()
            write(receipt, saved)
            for replay in (outcome(PASS, 1), outcome(MISMATCH, 0)):
                command.side_effect = [outcome(PASS, 0), replay]
                with self.assertRaisesRegex(ValueError, "replay mismatch"):
                    pair.run(self.root, "managed", [], ["first"], self.b)
                done.assert_not_called()
            command.side_effect = [outcome(MISMATCH, 1), outcome(MISMATCH, 1)]
            with patch("builtins.print"):
                pair.run(self.root, "managed", [], ["first"], self.b)
            self.assertEqual(
                [call.args[0][2] for call in command.call_args_list], ["collect", "verify"] * 3
            )
            done.assert_called_once_with("first", MISMATCH)


if __name__ == "__main__":
    unittest.main()
