"""Execute native plans on one owned disposable Kind namespace."""

import json
import os
import subprocess as sp
import time
from pathlib import Path

import stores
import yaml
from provision import require

ROOT = Path(__file__).resolve().parents[1]


def read(p):
    return json.loads(Path(p).read_bytes())


def write(p, v):
    Path(p).write_text(json.dumps(v, indent=2) + "\n")


def cmd(*argv, data=None, timeout=100):
    r = sp.run(argv, input=data, stdout=sp.PIPE, timeout=timeout, check=True)
    return r.stdout.decode().strip()


def kube(*args, data=None):
    return cmd(
        "kubectl",
        "--kubeconfig",
        os.environ["KUBECONFIG"],
        "--context",
        "kind-kind",
        "--request-timeout=40s",
        *args,
        data=data,
    )


def resource(resource):
    return json.loads(kube("get", "--raw", resource))


def cluster():
    return resource("/api/v1/namespaces/kube-system")["metadata"]["uid"]


def identity():
    return resource("/api/v1/namespaces/spex-test")["metadata"]["uid"]


def post(path, doc):
    return json.loads(kube("create", "--raw", path, "-f", "-", data=json.dumps(doc).encode()))


def setup(root, mode, credentials, byrole, images, owner, names, budget):
    plan = read(root / mode / "provision.json")
    folder = root / mode
    paths = {p.parent.name: p for p in folder.rglob("obligations.json")}
    require(
        paths and {n: read(p)["digest"] for n, p in paths.items()} == plan["plans"],
        "inconsistent portfolio",
    )
    (node,) = resource("/api/v1/nodes")["items"]
    require(node["metadata"]["name"] == "kind-control-plane", "expected owned disposable Kind")
    require(
        any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"]),
        "node not Ready",
    )
    uid = cluster()
    require(uid == owner, "unexpected cluster")
    info = {
        "clusterUID": uid,
        "node": node["metadata"]["name"],
        "nodeUID": node["metadata"]["uid"],
        "versions": node["status"]["nodeInfo"],
        "runtime": resource("/version"),
        "images": images,
    }
    paths = {k: paths[k] for k in names}
    req = {
        s["capability"]: plan["requests"][s["capability"]]
        for path in paths.values()
        for s in read(path)["steps"]
    }
    target = root / (mode + "-target.json")
    if target.exists():
        ns = identity()
        require(read(target) == dict(info, namespaceUID=ns), "cluster or namespace changed")
    else:
        namespace = post(
            "/api/v1/namespaces",
            dict(
                apiVersion="v1",
                kind="Namespace",
                metadata=dict(name="spex-test", labels={"spex-owned": mode}),
            ),
        )
        ns = namespace["metadata"]["uid"]
        info["namespaceUID"] = ns
        write(root / (mode + "-target.json"), info)
        example = paths[min(paths)]
        rbac = next((example.parent / "kuttl").rglob("01-rbac.yaml"))
        kube("create", "--validate=false", "-f", str(rbac))
        checks = [
            kube(
                "auth",
                "can-i",
                action,
                "configmaps",
                "-n",
                "spex-test",
                "--as=system:serviceaccount:spex-test:spex-probe",
            )
            for action in ("get", "create")
        ]
        require(checks == ["yes", "yes"], "service account RBAC not ready")
    budget.ensure(uid, ns)
    # Materialize only credential keys requested by the compiled probe Jobs.
    template = yaml.safe_load((root / "src/fixture/kind-defaults.yaml").read_text())["spec"]
    secrets = {
        x["name"]: (ref, {v: k for k, v in x["keys"].items()})
        for ref, x in template["secrets"].items()
    }
    secretData = {}
    for job in folder.glob("*/kuttl/*/*-op-*.yaml"):
        if job.relative_to(folder).parts[0] not in paths:
            continue
        for env in yaml.safe_load(job.read_text())["spec"]["template"]["spec"]["containers"][0].get(
            "env", []
        ):
            ref = env.get("valueFrom", {}).get("secretKeyRef")
            if not ref:
                continue
            name, key = ref["name"], ref["key"]
            source, mapping = secrets[name]
            secretData.setdefault(name, {})[key] = credentials[source][mapping[key]]
    known = (
        {secrets[n][0] for n in read(root / "secret-uids.json")}
        if (root / "secret-uids.json").exists()
        else set()
    )
    require(
        set(credentials) - known <= {secrets[n][0] for n in secretData} <= set(credentials),
        "unexpected credential scope",
    )
    secretIDs = read(root / "secret-uids.json") if (root / "secret-uids.json").exists() else {}
    for name, values in secretData.items():
        if name in secretIDs:
            require(
                resource("/api/v1/namespaces/spex-test/secrets/" + name)["metadata"]["uid"]
                == secretIDs[name],
                "secret replaced",
            )
            continue
        doc = dict(
            apiVersion="v1",
            kind="Secret",
            metadata=dict(name=name, namespace="spex-test"),
            stringData=values,
        )
        secret = post("/api/v1/namespaces/spex-test/secrets", doc)
        require(
            secret["metadata"]["uid"] and set(secret["data"]) == set(values), "incomplete secret"
        )
        secretIDs[name] = secret["metadata"]["uid"]
    write(root / "secret-uids.json", secretIDs)
    if "decision" in req:
        now = stores.policy_check(
            read(root / "runtime.json")["ports"]["opa"], req["decision"]["sha256"]
        )
        require(now == byrole["decision"], "wrong loaded policy")
    require(set(byrole) == set(req), "missing or extra provider result")
    general = {
        "dedicated-kind-cluster-and-kubeconfig": "Dedicated single node kind-control-plane, kube-system UID "
        + uid,
        "namespace-and-probe-rbac": "Created spex-test "
        + ns
        + ", verified get/create configmaps as spex-probe",
        "loaded-probe-images-and-bundles": "Locally built and preloaded probe image IDs "
        + json.dumps(images, sort_keys=True),
        "isolation/exclusive-cluster/spex-test": "Exclusive disposable cluster "
        + uid
        + ", freshly created namespace "
        + ns,
        "release/delete-owned-cluster": "Cluster owner has disposal responsibility for "
        + uid
        + " after evidence retention",
    }
    if "decision" in req:
        general["loaded-policy-source/" + req["decision"]["sha256"]] = now
    proofdir = root / (mode + "-proof")
    proofdir.mkdir(exist_ok=True)
    for name, path in paths.items():
        p = read(path)
        gates = {}
        for g in p["gates"]:
            if g in (
                "context/kind-kind",
                "monotonic-run-timeline",
                "retain-operation-results-before-cleanup",
            ):
                continue
            gates[g] = general[g] if g in general else byrole[g.split("/")[0]]
        write(
            proofdir / (name + ".json"),
            dict(
                apiVersion="spex.fixture.v1",
                digest=p["digest"],
                context="kind-kind",
                clusterUID=uid,
                namespaceUID=ns,
                checks=gates,
                requests={s["capability"]: req[s["capability"]] for s in p["steps"]},
            ),
        )


def check_probes(dest, target):
    # Native replay checks record consistency. The fixture owns the expected
    # image IDs and the dedicated node, so check both before any retirement.
    steps = read(dest / "receipt.json")["steps"]
    require(
        steps and len(list(dest.glob("step-*.json"))) == len(steps), "incomplete probe inventory"
    )
    for i in range(1, len(steps) + 1):
        record = read(dest / f"step-{i:02}.json")
        pod = record["Pod"]
        (container,) = pod["spec"]["containers"]
        (status,) = pod["status"]["containerStatuses"]
        expected = target["images"].get(container["image"])
        require(
            expected and expected == record["ImageID"] == status["imageID"],
            "unexpected probe image",
        )
        require(pod["spec"]["nodeName"] == target["node"], "foreign probe node")


def run(root, mode, owners, names, budget):
    folder = root / mode
    out = root / (mode + "-results")
    out.mkdir(exist_ok=True)
    target = read(root / (mode + "-target.json"))
    require(
        cluster() == target["clusterUID"] and identity() == target["namespaceUID"],
        "fixture scope changed",
    )

    def execute(path):
        name = path.parent.name
        dest = out / name
        evidence = [ROOT / "bin" / "spex", "evidence"]
        args = ["--plan", path, "--out", dest]
        proof = root / (mode + "-proof") / (name + ".json")
        t = time.monotonic()
        result = sp.run(
            [
                *evidence,
                "collect",
                *args,
                "--fixture",
                proof,
                "--kubeconfig",
                os.environ["KUBECONFIG"],
            ],
            capture_output=True,
            timeout=720,
        )
        seconds = round(time.monotonic() - t, 3)
        v = json.loads(result.stdout)
        require((dest / "receipt.json").is_file(), "incomplete collection")
        replay = sp.run([*evidence, "verify", *args], capture_output=True, timeout=10)
        require(
            replay.returncode == result.returncode and json.loads(replay.stdout) == v,
            "replay mismatch " + name,
        )
        check_probes(dest, target)
        write(out / (name + ".json"), dict(**v, elapsedSeconds=seconds, exit=result.returncode))
        budget.complete(name, v)
        print(mode, name, seconds, v["status"], v["reason"], flush=True)

    for name in names:
        require(all(p.is_alive() for p in owners), "provider stopped")
        execute(folder / name / "obligations.json")
        require(
            all(p.is_alive() for p in owners) and (out / name / "receipt.json").is_file(),
            "provider stopped or receipt missing",
        )


def release(root, mode, expected=None):
    t = read(root / (mode + "-target.json"))
    require(
        t["clusterUID"] == cluster() and t["namespaceUID"] == identity(), "refuse foreign namespace"
    )
    if expected is None:
        expected = {p.parent.name for p in (root / mode).rglob("obligations.json")}
        require(
            expected and expected == set(read(root / mode / "provision.json")["plans"]),
            "missing plans",
        )
    folder = root / (mode + "-results")
    require(
        {p.stem for p in folder.glob("*.json")} == expected
        and {p.parent.name for p in folder.glob("*/receipt.json")} == expected,
        "missing results or receipts",
    )
    namespace = resource("/api/v1/namespaces/spex-test")["metadata"]
    require(
        namespace["uid"] == t["namespaceUID"] and namespace["labels"]["spex-owned"] == mode,
        "foreign namespace",
    )
    # Bind deletion to the observed UID, even if a name is subsequently reused.
    options = dict(apiVersion="v1", kind="DeleteOptions", preconditions=dict(uid=t["namespaceUID"]))
    kube(
        "delete",
        "--raw",
        "/api/v1/namespaces/spex-test",
        "-f",
        "-",
        data=json.dumps(options).encode(),
    )
    for i in range(150):
        if not kube("get", "namespace", "spex-test", "--ignore-not-found", "-o", "name"):
            write(
                root / "released.json",
                dict(clusterUID=cluster(), namespaceUID=t["namespaceUID"], absent=True),
            )
            return
        time.sleep(4)
    raise RuntimeError("namespace deletion pending")
