"""Local predicates over trusted native compilations. Never creates a deployment receipt."""

import hashlib
import json
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from decision import boolean
from pair import ROOT, read, require, write
from standalone import query


# Exact projections require an executable component. Input checks are conditional
# on the named fixture or payload reaching it. Neither grants a deployment gate.
def match(patterns, doc, original=None):
    with tempfile.TemporaryDirectory() as work:
        files = [Path(work) / s for s in ("conditions", "document")]
        write(files[0], patterns)
        if original is None:
            write(files[1], doc)
        else:
            files[1].write_bytes(original)
        raw = subprocess.check_output(
            [ROOT / "bin/spex-probe", "match", "document", *files], timeout=10
        )
        result = json.loads(raw)
        require(type(result["match"]) is bool, "missing native comparison")
        return dict(result, observed=doc)


def check(rule, x, seed, source, policy):
    original = None
    if rule == "rego-boolean":
        observed = boolean(policy, seed["sha256"], x)
        expected = x["expectedFields"]["/result"]
        require(type(expected) is bool, "unsupported expectation")
        return dict(match=observed == expected, observed=observed, expected=expected)
    if rule == "standalone-query":
        rows = query(seed, x)
        if len(rows) != 1:
            return dict(match=False, observed=rows, detail="expected exactly one row")
        doc = rows[0]
    elif rule == "project-reading":
        packet = dict(payload=source["payload"], body={k: x[k] for k in ("variables", "query")})
        raw = subprocess.check_output(
            [ROOT / "bin/spex-demo-stack", "project"], input=json.dumps(packet).encode(), timeout=10
        )
        original = raw
        doc = json.loads(raw)
        require("data" in doc and not doc.get("errors"), "invalid GraphQL result")
    elif rule in ("published-event", "published-message"):
        original = source["payload"].encode()
        doc = json.loads(original)
    elif rule in ("seed-event", "seed-document"):
        doc = dict(correlationId=seed["id"])
        if rule == "seed-document":
            criteria = json.loads(x["filter"])
            require(
                criteria.keys() == doc.keys() and isinstance(criteria["correlationId"], str),
                "unknown document filter",
            )
            if criteria != doc:
                return dict(match=False, observed=doc, detail="filter excludes seed")
    elif rule == "seed-value":
        require(x["key"] == seed["key"], "key drift")
        return dict(
            match=x["equals"] == seed["value"], observed=seed["value"], expected=x["equals"]
        )
    elif rule == "point-tag":
        # Only the point tag has an independent input. Never synthesize a Flux query result.
        require(
            len(x["match"]) == 1 and x["match"][0]["path"] == "$.rows[0].correlationId",
            "unsupported tag",
        )
        expected = x["match"][0]["equalsString"]
        return dict(match=seed["id"] == expected, observed=seed["id"], expected=expected)
    else:
        raise ValueError("unknown local rule")
    return match(x["match"], doc, original)


def identity(plan, contract, requests):
    used = {s["capability"]: requests[s["capability"]] for s in plan["steps"]}
    return hashlib.sha256(json.dumps([plan, contract, used], sort_keys=True).encode()).hexdigest()


def evaluate(initial, policy):
    suite = read(initial / "provision.json")
    cases = {}
    counts = Counter()
    for name, digest in sorted(suite["plans"].items()):
        plan = read(initial / name / "obligations.json")
        contract = read(initial / name / "projections.json")
        require(
            contract["apiVersion"] == "spex.projections.v1"
            and digest == contract["plan"] == plan["digest"],
            "wrong plan identity",
        )
        seen = {}
        results = []
        for step, item in zip(plan["steps"], contract["steps"], strict=True):
            ident = step["id"]
            kind = item["kind"]
            rule = item["rule"]
            require(
                ident == item["step"] and ident not in seen and item["residual"] == step["claim"],
                "wrong scope",
            )
            require(
                kind in ("component", "input", "live") and (kind == "live") == (rule == "none"),
                "invalid rule",
            )
            require(
                (kind == "component")
                == (rule in ("standalone-query", "project-reading", "rego-boolean")),
                "wrong comparison class",
            )
            x = step["evidence"]["input"]
            source = item.get("source")
            if source:
                require(
                    source in step["evidence"]["dependsOn"] and source in seen, "unbound stimulus"
                )
            outcome = dict(result="requires-live")
            if kind != "live":
                observed = check(
                    rule, x, suite["requests"][step["capability"]], seen.get(source), policy
                )
                outcome = dict(observed, result="agrees" if observed["match"] else "differs")
            seen[ident] = x
            counts[kind] += 1
            counts[outcome["result"]] += 1
            results.append(dict(item, **outcome))
        cases[name] = dict(
            plan=digest,
            runId=plan["runId"],
            inputsSHA256=identity(plan, contract, suite["requests"]),
            liveGatesOutstanding=len(plan["gates"]),
            checks=results,
        )
    require(cases and counts["live"] + counts["input"] + counts["component"] > 0, "empty portfolio")
    return dict(
        apiVersion="spex.local-comparison.v1",
        scope="local-predicates-only",
        liveVerdict=None,
        dischargedGates=[],
        counts=dict(counts),
        cases=cases,
    )
