"""Bound the Kubernetes working set. Retire only complete, natively replayed executions."""

import json
import time

import yaml
from pair import cluster, identity, kube, post, read, require, resource, write

NS = "spex-test"
CORE = "/api/v1/namespaces/" + NS
BATCH = "/apis/batch/v1/namespaces/" + NS
PATHS = {
    "jobs": BATCH + "/jobs",
    "pods": CORE + "/pods",
    "configmaps": CORE + "/configmaps",
    "secrets": CORE + "/secrets",
}
QUOTA = CORE + "/resourcequotas"
QNAME = "spex-limits"
COUNT = {k: "count/" + ("jobs.batch" if k == "jobs" else k) for k in PATHS}


def inventory():
    # Keep only names and UIDs, including for Secrets. Exclude the system CA.
    items = {}
    for kind in PATHS:
        query = 'jsonpath={range .items[*]}{.metadata.name}{"\\t"}{.metadata.uid}{"\\n"}{end}'
        rows = kube(
            "get", "jobs.batch" if kind == "jobs" else kind, "-n", NS, "--chunk-size=0", "-o", query
        )
        group = items[kind] = {}
        for row in rows.splitlines():
            name, uid = row.split()
            if kind == "configmaps" and name == "kube-root-ca.crt":
                continue
            require(name not in group and uid, "ambiguous inventory")
            group[name] = uid
    return items


def capacity(initial, schedule):
    """Derive concurrency from whole executions. Secrets are created per wave."""
    waves = schedule["waves"]
    jobs = maps = creds = 0
    last = {}
    order = []
    batches = []
    for wave in waves:
        used = set()
        for name in wave["cases"]:
            order.append(name)
            folder = initial / name
            steps = read(folder / "obligations.json")["steps"]
            manifests = list(folder.glob("kuttl/*/*-op-*.yaml"))
            require(
                len(steps) == len(manifests) == schedule["jobs"][name] > 0, "wrong Job inventory"
            )
            jobs = max(jobs, len(steps))
            # Reserve the system CA, one immutable input and each offsets object.
            maps = max(maps, 2 + sum(s["type"] == "redpanda.snapshotOffsets" for s in steps))
            for path in manifests:
                (container,) = yaml.safe_load(path.read_text())["spec"]["template"]["spec"][
                    "containers"
                ]
                for entry in container.get("env", []):
                    ref = entry.get("valueFrom", {}).get("secretKeyRef")
                    if ref:
                        used.add(ref["name"])
        batches.append(used)
        for key in used:
            last[key] = wave["cases"][-1]
    require(sorted(order) == sorted(read(initial / "provision.json")["plans"]), "missing execution")
    live = set()
    expected = {}
    for wave, used in zip(waves, batches, strict=True):
        live.update(used)
        creds = max(creds, len(live))
        for name in wave["cases"]:
            expected[name] = sorted(live)
            live = {k for k in live if last[k] != name}
    sizes = dict(jobs=jobs, pods=jobs, configmaps=maps, secrets=creds)
    return dict(
        order=order, secrets=expected, last=last, hard={COUNT[k]: str(n) for k, n in sizes.items()}
    )


def records(folder, secret_ids):
    result = {k: {} for k in PATHS}
    result["secrets"].update(secret_ids)

    def add(kind, obj, expected):
        md = obj["metadata"]
        require(
            md["namespace"] == NS
            and md["uid"] == expected
            and expected
            and md["name"] not in result[kind],
            "ambiguous object ownership",
        )
        result[kind][md["name"]] = expected

    target = read(folder / "target.json")
    receipt = read(folder / "receipt.json")
    require(
        receipt["steps"] and receipt["digest"] == target["Fixture"]["digest"],
        "wrong retirement scope",
    )
    for i, step in enumerate(receipt["steps"], 1):
        r = read(folder / f"step-{i:02}.json")
        require(
            r["InputUID"] == target["InputUID"] and r["Digest"] == receipt["digest"],
            "changed evidence",
        )
        add("jobs", r["Job"], r["JobUID"])
        add("pods", r["Pod"], r["PodUID"])
        (owner,) = r["Pod"]["metadata"]["ownerReferences"]
        require(
            owner["controller"] is True
            and owner["name"] == r["Job"]["metadata"]["name"]
            and owner["kind"] == "Job"
            and owner["uid"] == r["JobUID"]
            and r["Pod"]["status"]["phase"] in ("Succeeded", "Failed"),
            "foreign or running Pod",
        )
        (volume,) = [v for v in r["Pod"]["spec"]["volumes"] if v["name"] == "operation-input"]
        key = volume["configMap"]["name"]
        if i == 1:
            result["configmaps"][key] = target["InputUID"]
        require(result["configmaps"].get(key) == target["InputUID"], "input changed")
        if step["type"] == "redpanda.snapshotOffsets":
            add("configmaps", r["Offsets"], r["Offsets"]["metadata"]["uid"])
    uids = [uid for group in result.values() for uid in group.values()]
    require(len(uids) == len(set(uids)) and all(uids), "shared object identity")
    return result


def empty(keys):
    return {k: (keys if k == "secrets" else {}) for k in PATHS}


def remove(kind, name, uid):
    require(
        kind in ("jobs", "configmaps", "secrets")
        and uid
        and name
        and "/" not in name
        and name not in (".", "..", "kube-root-ca.crt"),
        "unsafe deletion",
    )
    options = dict(
        apiVersion="v1",
        kind="DeleteOptions",
        preconditions=dict(uid=uid),
        propagationPolicy="Foreground",
    )
    kube("delete", "--raw", PATHS[kind] + "/" + name, "-f", "-", data=json.dumps(options).encode())


class Budget:
    def __init__(self, root, schedule):
        self.root = root
        self.plan = capacity(root / "initial", schedule)
        self.trace = []
        self.uid = None

    def guard(self):
        require(cluster() == self.owner and identity() == self.ns, "changed retirement target")
        q = resource(QUOTA + "/" + QNAME)
        require(
            q["metadata"]["uid"] == self.uid
            and not q["metadata"].get("deletionTimestamp")
            and q["spec"]["hard"] == self.plan["hard"],
            "quota changed",
        )
        return q.get("status", {})

    def settle(self, expected):
        limit = time.monotonic() + 80
        while time.monotonic() < limit:
            status = self.guard()
            if status.get("hard") == self.plan["hard"]:
                totals = {
                    COUNT[k]: str(len(v) + int(k == "configmaps")) for k, v in expected.items()
                }
                if status.get("used") == totals and inventory() == expected:
                    return status
            time.sleep(0.5)
        raise TimeoutError("quota usage or inventory did not converge")

    def ensure(self, owner, ns):
        if self.uid:
            require((owner, ns) == (self.owner, self.ns), "changed quota scope")
            self.guard()
            return
        self.owner, self.ns = owner, ns
        require(cluster() == owner and identity() == ns, "changed namespace")
        quota = post(
            QUOTA,
            dict(
                apiVersion="v1",
                kind="ResourceQuota",
                metadata=dict(name=QNAME, namespace=NS),
                spec=dict(hard=self.plan["hard"]),
            ),
        )
        self.uid = quota["metadata"]["uid"]
        require(self.uid, "missing quota UID")
        self.initial = self.settle(empty({}))

    def complete(self, name, verdict):
        require(
            self.uid and self.plan["order"][len(self.trace)] == name, "retirement order changed"
        )
        require(
            verdict["status"] == "passed"
            or (
                verdict["status"] == "failed"
                and verdict["reason"].startswith("explicit mismatch at ")
            ),
            "incomplete evidence",
        )
        folder = self.root / "managed-results" / name
        target = read(folder / "target.json")
        require(
            target["ClusterUID"] == self.owner and target["NamespaceUID"] == self.ns,
            "foreign target",
        )
        ids = read(self.root / "secret-uids.json")
        active = {k: ids[k] for k in self.plan["secrets"][name]}
        expected = records(folder, active)
        start = time.monotonic_ns()
        self.guard()
        before = inventory()
        require(before == expected, "unexpected live inventory")
        self.guard()
        keep = {k: v for k, v in active.items() if self.plan["last"][k] != name}
        for kind in ("jobs", "configmaps", "secrets"):
            for key, uid in expected[kind].items():
                if kind != "secrets" or key not in keep:
                    remove(kind, key, uid)
        after = empty(keep)
        status = self.settle(after)
        self.trace.append(
            dict(
                name=name,
                status=verdict["status"],
                before=before,
                after=after,
                settled=status,
                begin=start,
                end=time.monotonic_ns(),
            )
        )
        write(
            self.root / "retirement.json",
            dict(
                plan=self.plan,
                uid=self.uid,
                namespaceUID=self.ns,
                clusterUID=self.owner,
                initial=self.initial,
                events=self.trace,
            ),
        )

    def finish(self):
        require(
            [r["name"] for r in self.trace] == self.plan["order"]
            and self.trace[-1]["after"] == empty({}),
            "retirement incomplete",
        )
        self.settle(empty({}))
