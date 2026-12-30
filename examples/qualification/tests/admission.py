"""Measure enforcement of the derived ConfigMap ceiling in a separate disposable namespace."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from launch import compile_suite, require, snapshot, write
from optimizer import optimize
from pair import cluster, identity, kube, post
from retire import CORE, NS, PATHS, QNAME, Budget, empty, remove


def test(owner, out):
    require(
        not out.exists()
        and owner == cluster()
        and not kube("get", "ns", NS, "--ignore-not-found", "-o", "name"),
        "expected a fresh exclusive target",
    )
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        snapshot(root / "src")
        compile_suite(root / "src", root / "initial", "limit")
        budget = Budget(root, optimize(root / "initial", minimize_exposure=True))
        ns = post(
            "/api/v1/namespaces", dict(apiVersion="v1", kind="Namespace", metadata=dict(name=NS))
        )["metadata"]["uid"]
        require(ns, "missing namespace identity")
        try:
            budget.ensure(owner, ns)
            expected = empty({})
            limit = int(budget.plan["hard"]["count/configmaps"])

            def config(n):
                return dict(
                    apiVersion="v1",
                    kind="ConfigMap",
                    metadata=dict(name=n, namespace=NS),
                    immutable=True,
                    data=dict(probe="capacity"),
                )

            path = PATHS["configmaps"]
            for i in range(limit - 1):
                name = f"limit-{i}"
                expected["configmaps"][name] = post(path, config(name))["metadata"]["uid"]
            at_limit = budget.settle(expected)
            proc = subprocess.run(
                [
                    "kubectl",
                    "--kubeconfig",
                    os.environ["KUBECONFIG"],
                    "--context",
                    "kind-kind",
                    "create",
                    "--raw",
                    path,
                    "-f",
                    "-",
                ],
                capture_output=True,
                timeout=40,
                text=True,
                input=json.dumps(config("one-too-many")),
            )
            response = proc.stdout + proc.stderr
            require(
                proc.returncode
                and "exceeded quota" in response
                and QNAME in response
                and "count/configmaps" in response,
                "wrong refusal " + response[:300],
            )
            require(budget.settle(expected) == at_limit, "failed request changed inventory")
            for name, uid in expected["configmaps"].items():
                remove("configmaps", name, uid)
            cleared = budget.settle(empty({}))
        finally:
            require(owner == cluster() and ns == identity(), "foreign namespace")
            kube(
                "delete",
                "--raw",
                CORE,
                "-f",
                "-",
                data=json.dumps(
                    dict(apiVersion="v1", kind="DeleteOptions", preconditions=dict(uid=ns))
                ).encode(),
            )
            for _ in range(90):
                if not kube("get", "ns", NS, "--ignore-not-found", "-o", "name"):
                    break
                time.sleep(2)
            else:
                raise TimeoutError("namespace remains")
        require(owner == cluster(), "cluster changed")
        write(
            out,
            dict(
                clusterUID=owner,
                namespaceUID=ns,
                quotaUID=budget.uid,
                initial=budget.initial,
                atLimit=at_limit,
                refusal=response.strip(),
                cleared=cleared,
                absent=True,
            ),
        )
        print(response.strip(), flush=True)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    args.add_argument("--cluster-uid", required=True)
    args.add_argument("--out", required=True, type=Path)
    a = args.parse_args()
    test(a.cluster_uid, a.out)
