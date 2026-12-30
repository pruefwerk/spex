"""Evaluate deterministic decisions using the native policy digest and lowered request."""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from pair import ROOT, read, require


def boolean(policy, digest, op):
    raw = Path(policy).read_bytes()
    require(hashlib.sha256(raw).hexdigest() == digest, "source mismatch")
    body = json.loads(op["body"])
    require(
        op["path"] == "/v1/data/purchasing/allow"
        and op["method"] == "POST"
        and set(body) == {"input"}
        and isinstance(body["input"], dict)
        and all(type(v) is int for v in body["input"].values()),
        "unsupported policy operation",
    )
    with tempfile.TemporaryDirectory() as work:
        source = Path(work) / "input.rego"
        source.write_bytes(raw)
        caps = Path(work) / "caps.json"
        # Narrow this local contract to deterministic arithmetic and comparison.
        allow = set("div eq equal gt gte lt lte minus mul neq plus".split())
        catalog = json.loads(
            subprocess.check_output(["opa", "capabilities", "--current"], timeout=10)
        )
        catalog.update(
            builtins=[b for b in catalog["builtins"] if b["name"] in allow], allow_net=[]
        )
        caps.write_text(json.dumps(catalog))
        cmd = [
            "opa",
            "eval",
            "--fail",
            "--capabilities",
            caps,
            "--stdin-input",
            "--data",
            source,
            "data.purchasing.allow",
        ]
        out = subprocess.check_output(cmd, input=json.dumps(body["input"]), text=True, timeout=10)
        value = json.loads(out)["result"][0]["expressions"][0]["value"]
        require(type(value) is bool, "missing Boolean decision")
        return value


def evaluate(src):
    from launch import compile_suite

    rows = []
    with tempfile.TemporaryDirectory() as work:
        out = Path(work) / "plan"
        plan = compile_suite(src, out, "local")
        digest = plan["requests"]["decision"]["sha256"]
        for name in plan["plans"]:
            for step in read(out / name / "obligations.json")["steps"]:
                if step["capability"] != "decision":
                    continue
                op = step["evidence"]["input"]
                want = op["expectedFields"]["/result"]
                require(type(want) is bool, "unsupported Boolean expectation")
                got = boolean(src / "purchasing.rego", digest, op)
                rows.append(
                    dict(
                        scenario=name, step=step["id"], expected=want, actual=got, match=want == got
                    )
                )
    require(rows, "no policy checks")
    return dict(scope="local-boolean-only", policy=digest, checks=rows)


if __name__ == "__main__":
    report = evaluate(ROOT)
    print(json.dumps(report, indent=2))
    sys.exit(0 if all(row["match"] for row in report["checks"]) else 1)
