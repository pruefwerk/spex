"""Start exactly the disposable Kind services requested by a trusted native suite."""

import argparse
import ipaddress
import os
import re
import secrets
import shutil
import signal
from pathlib import Path

import pair
from lifetime import execute
from optimizer import ZERO, check_binding, optimize
from pair import ROOT, cmd, read, require, write
from session import PORTS

HERE = Path(__file__).resolve().parent
# Isolated test copies already contain only the required native inputs.
REPO = ROOT / "spex" if (ROOT / "spex/examples").is_dir() else ROOT.parents[1]


def snapshot(src):
    src.mkdir()
    for d in (
        "cases",
        "policies",
        "derived",
        "spex/bundles/http",
        "spex/examples/bundles/custom-echo",
        "spex/examples/queries",
        "spex/examples/providers",
        "spex/examples/features",
        "spex/examples/catalogs",
    ):
        origin = REPO / d.removeprefix("spex/") if d.startswith("spex/") else ROOT / d
        shutil.copytree(
            origin, src / d, ignore=shutil.ignore_patterns("probe", "*.md", "Dockerfile")
        )
    # Resolve imported examples inside the snapshot, including on a second
    # snapshot of an isolated trial. Leave the checked-out suite untouched.
    suite = src / "derived/kind-suite.yaml"
    suite.write_text(suite.read_text().replace("../../../", "../spex/"))
    for f in ("givens.json", "purchasing.rego"):
        shutil.copy2(ROOT / f, src / f)
    (src / "fixture").mkdir()
    shutil.copy2(HERE / "kind-defaults.yaml", src / "fixture")


def compile_suite(src, dest, prefix):
    cmd(
        ROOT / "bin/spex",
        "suite",
        "compile",
        "--suite",
        src / "derived/kind-suite.yaml",
        "--fixture-inputs",
        src / "givens.json",
        "--out",
        dest,
        "--run-id",
        prefix,
        "--repo-root",
        REPO,
    )
    plan = read(dest / "provision.json")
    require(
        plan["apiVersion"] == "spex.provision.v1" and set(plan["requests"]) <= PORTS.keys(),
        "unsupported plan",
    )
    require(
        plan["plans"]
        == {p.parent.name: read(p)["digest"] for p in dest.glob("*/obligations.json")},
        "incomplete plan",
    )
    return plan


def bind(src, address, ports, workflow):
    # The reference profile has one endpoint per logical service, with reserved .invalid placeholders.
    p = src / "fixture/kind-defaults.yaml"
    text = p.read_text()
    for name, port in ports.items():
        text, n = re.subn(
            r"\b" + re.escape(name) + r"\.invalid(?::[0-9]+)?\b", f"{address}:{port}", text
        )
        require(n == 1, "missing or ambiguous default endpoint " + name)
    p.write_text(text)
    if workflow:
        import uuid

        require(
            str(uuid.UUID(workflow)) == workflow and workflow != ZERO, "invalid workflow identity"
        )
        changes = 0
        for f in (src / "cases").glob("*.yaml"):
            text = f.read_text()
            if ZERO in text:
                changes += text.count(ZERO)
                f.write_text(text.replace(ZERO, workflow))
        require(changes == 2, "workflow identity placeholders")


def main(a):
    os.umask(0o077)
    os.chdir(ROOT)
    os.environ["KUBECONFIG"] = str(a.config)
    prefix = a.prefix or secrets.token_hex(4)
    root = a.out
    root.mkdir(parents=True)
    src = root / "src"
    snapshot(src)
    if a.changed_from:
        from changes import select

        names = select(src, a.changed_from, root, compile_suite)
        print("Developer selection only. No suite verdict.", names, flush=True)
        if not names:
            raise SystemExit(3)
    plan = compile_suite(src, root / "initial", prefix)
    if a.changed_from:
        require(sorted(plan["plans"]) == names, "selected executions changed")
    if a.local:
        require(
            not any((a.ordered, a.minimize_exposure, a.minimize_waves))
            and a.weights is a.max_waves is a.capacity is None,
            "local checks do not accept live scheduling limits",
        )
        from projection import evaluate

        try:
            result = evaluate(root / "initial", src / "purchasing.rego")
        except Exception as error:
            print("Local execution incomplete:", type(error).__name__, flush=True)
            raise SystemExit(2) from error
        result["prefix"] = prefix
        write(root / "local.json", result)
        counts = result["counts"]
        print("Local predicates only. No live verdict.", counts, flush=True)
        if counts.get("differs"):
            raise SystemExit(1)
        if not counts.get("agrees"):
            raise SystemExit(3)
        return
    schedule = optimize(
        root / "initial",
        weights=read(a.weights) if a.weights else None,
        max_waves=a.max_waves,
        limit=a.capacity,
        ordered=a.ordered,
        minimize_exposure=not a.minimize_waves,
    )
    write(root / "schedule.json", schedule)
    print(
        "Native plan",
        len(plan["plans"]),
        "executions",
        schedule["waveCount"],
        "waves, peak",
        schedule["peak"],
        flush=True,
    )
    if a.plan_only:
        return
    require(a.config and a.address and a.images and a.cluster_uid, "missing live target")
    require(
        ipaddress.IPv4Address(a.address).is_private and pair.cluster() == a.cluster_uid,
        "private owned cluster required",
    )
    images = read(a.images)
    runtime = dict(address=a.address, ports={}, workflow=None, prefix=prefix, services=[])
    from retire import Budget

    budget = Budget(root, schedule)
    done = {}

    def collect(w, owners, credentials, proofs):
        names = w["cases"]
        bind(
            src,
            a.address,
            {k: runtime["ports"][k] for k in w["start"]},
            runtime["workflow"] if "temporal" in w["start"] else None,
        )
        compile_suite(src, root / "managed", prefix)
        digests = check_binding(root / "initial", root / "managed", runtime, done)
        for k in names:
            require(k not in done, "duplicate execution")
            for f in (root / "managed" / k).glob("rendered/operations/*.json"):
                require(
                    ".invalid" not in f.read_text() and ZERO not in f.read_text(),
                    "unbound operation",
                )
        pair.setup(root, "managed", credentials, proofs, images, a.cluster_uid, names, budget)
        pair.run(root, "managed", owners, names, budget)
        done.update({k: digests[k] for k in names})

    execute(
        schedule, plan["requests"], src / "purchasing.rego", runtime, a.ssh, images, root, collect
    )
    require(done == read(root / "managed/provision.json")["plans"], "execution drift")
    budget.finish()
    pair.release(root, "managed")
    statuses = {read(f)["status"] for f in (root / "managed-results").glob("*.json")}
    if statuses != {"passed"}:
        raise SystemExit(1 if "failed" in statuses and statuses <= {"passed", "failed"} else 2)


if __name__ == "__main__":
    args = argparse.ArgumentParser()
    for flag in ["config", "images", "out", "ssh"]:
        args.add_argument("--" + flag, type=lambda x: Path(x).resolve(), required=flag == "out")
    args.add_argument("--cluster-uid")
    modes = args.add_mutually_exclusive_group()
    modes.add_argument("--plan-only", action="store_true")
    modes.add_argument(
        "--local", action="store_true", help="check only derived local predicates, no live verdict"
    )
    args.add_argument("--ordered", action="store_true")
    objective = args.add_mutually_exclusive_group()
    objective.add_argument("--minimize-exposure", action="store_true", help="default")
    objective.add_argument("--minimize-waves", action="store_true", help="v1.7 schedule objective")
    args.add_argument("--max-waves", type=int)
    args.add_argument("--capacity", type=int)
    args.add_argument("--weights", type=lambda x: Path(x).resolve())
    args.add_argument("--prefix")
    args.add_argument("--address")
    args.add_argument(
        "--changed-from",
        type=lambda x: Path(x).resolve(),
        help="local plan and fixture changes only",
    )

    def shutdown(*_):
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, shutdown)
    main(args.parse_args())
