"""Plan whole native executions. No step fusion, result caching or assertion rewriting."""

import hashlib
import json
import re

from pair import read, require
from session import PORTS
from solver import solve

ZERO = "00000000-0000-0000-0000-000000000000"
PLACE = re.compile(r"\b([\w-]+)\.invalid(?::[0-9]+)?\b")


def operations(folder):
    paths = list((folder / "rendered/operations").glob("*.operation.json"))
    ops = {read(f)["operationId"]: read(f) for f in paths}
    require(len(ops) == len(paths) > 0, "duplicate or absent operations")
    return ops


def bindings(ops):
    # Include nested bindings (e.g. identity providers). Never alias by provider type.
    result = {}
    for k, op in ops.items():
        names = set(PLACE.findall(json.dumps(op["binding"])))
        require(names, "unresolved endpoint identity")
        result[k] = names
    return result


def optimize(
    initial, *, weights=None, max_waves=None, limit=None, ordered=False, minimize_exposure=False
):
    portfolio = read(initial / "provision.json")
    paths = {p.parent.name: p for p in initial.glob("*/obligations.json")}
    require(
        portfolio["apiVersion"] == "spex.provision.v1"
        and paths.keys() == portfolio["plans"].keys(),
        "incomplete portfolio",
    )
    roles, needs, jobs, priority, inputs = {}, {}, {}, [], {}
    for k, path in sorted(paths.items()):
        p = read(path)
        require(
            p["environment"] == "kind"
            and p["apiVersion"] == "spex.plan.v1"
            and p["digest"] == portfolio["plans"][k]
            and p["gates"]
            and len(set(p["gates"])) == len(p["gates"]),
            "unexpected native plan",
        )
        ops = operations(path.parent)
        ids = bindings(ops)
        steps = p["steps"]
        require(len(steps) == len(ids) and {s["id"] for s in steps} == ids.keys(), "step coverage")
        for s in steps:
            op = ops[s["id"]]
            require(
                s["capability"] in PORTS
                and ids[s["id"]] == set(PORTS[s["capability"]].split())
                and s["type"] == op["operationType"]
                and s["evidence"]["provider"] == op["provider"]
                and s["evidence"]["binding"] == op["binding"]["name"],
                "unsupported or ambiguous binding",
            )
        roles[k] = sorted({s["capability"] for s in steps})
        flow = {"events", "ingress", "projection"}
        require(
            not flow.intersection(roles[k]) or flow.issubset(roles[k]),
            "incomplete telemetry dependencies",
        )
        needs[k] = sorted(set.union(*ids.values()))
        jobs[k] = len(steps)
        if p["budgetMs"]:
            priority.append(k)
        inputs[k] = hashlib.sha256(
            json.dumps([p, ops, read(path.parent / "qualification.json")], sort_keys=True).encode()
        ).hexdigest()
    require(set().union(*roles.values()) == portfolio["requests"].keys(), "uncovered setup")
    result = solve(
        needs,
        jobs,
        weights=weights,
        max_waves=max_waves,
        limit=limit,
        priority=priority,
        ordered=ordered,
        minimize_exposure=minimize_exposure,
    )
    validate(result, needs, jobs, priority, weights or {}, max_waves, limit)
    return dict(
        apiVersion="spex.schedule.v1",
        inputs=inputs,
        needs=needs,
        roles=roles,
        jobs=jobs,
        minimizeExposure=minimize_exposure,
        ordered=ordered or len(needs) > 12,
        priority=priority,
        weights=weights or {},
        maxWaves=max_waves,
        limit=limit,
        **result,
    )


def validate(result, needs, jobs, priority, weights, bound, limit):
    waves = result["waves"]
    names = [k for w in waves for k in w["cases"]]
    require(
        sorted(names) == sorted(needs) and set(names[: len(priority)]) == set(priority),
        "wrong execution coverage or priority",
    )
    n = len(waves)
    require(n == result["waveCount"] and (bound is None or n <= bound), "invalid wave count")
    spans = {}
    for i, w in enumerate(waves):
        require(w["cases"], "empty wave")
        for k in w["cases"]:
            for e in needs[k]:
                spans.setdefault(e, [i, i])[1] = i
    peak = cost = 0
    for i, w in enumerate(waves):
        for field, predicate in [
            ("start", lambda a, b: a == i),
            ("active", lambda a, b: a <= i <= b),
            ("stop", lambda a, b: b == i),
        ]:
            require(
                w[field] == sorted(e for e, (a, b) in spans.items() if predicate(a, b)),
                "invalid lifetime",
            )
        size = sum(weights.get(e, 1) for e in w["active"])
        peak = max(peak, size)
        cost += size * sum(jobs[k] for k in w["cases"])
    require(
        (peak, cost) == (result["peak"], result["exposure"]) and (limit is None or peak <= limit),
        "invalid cost",
    )


def check_binding(initial, final, runtime, done):
    before, after = read(initial / "provision.json"), read(final / "provision.json")
    require(
        before["requests"] == after["requests"] and before["plans"].keys() == after["plans"].keys(),
        "fixture scope drift",
    )
    for k in before["plans"]:

        def substitute(m):
            name = m.group(1)
            return (
                runtime["address"] + ":" + str(runtime["ports"][name])
                if name in runtime["ports"]
                else m.group()
            )

        def bind(obj):
            return json.loads(
                PLACE.sub(substitute, json.dumps(obj)).replace(ZERO, runtime["workflow"] or ZERO)
            )

        def claims(folder):
            p = read(folder / k / "obligations.json")
            for key in ("targetHash", "digest"):
                del p[key]
            for s in p["steps"]:
                del s["inputHash"], s["evidence"]["jobHash"]
            return [p, operations(folder / k), read(folder / k / "qualification.json")]

        require(bind(claims(initial)) == claims(final), "behavior changed during binding " + k)
        if k in done:
            require(done[k] == after["plans"][k], "previously executed plan drift")
    return after["plans"]
