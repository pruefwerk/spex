"""Drive controlled changes in a temporary project. Leave the pinned example tree intact."""

import shutil
import sys
import tempfile
from pathlib import Path

from measure import measure

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fixture"))
from controls import contradict
from launch import read, require, snapshot


def regress(src):
    f = src / "purchasing.rego"
    text = f.read_text()
    require(text.count(" + input.delivery") == 1, "wrong policy fixture")
    f.write_text(text.replace(" + input.delivery", ""))


def run(stage, dest, *args):
    require(not dest.exists(), "destination already exists")
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp) / "trial"
        snapshot(project)
        shutil.copytree(ROOT / "fixture", project / "fixture", dirs_exist_ok=True)
        (project / "bin").symlink_to(ROOT / "bin")
        extra = []
        if stage == "drift":
            from drift import select_redis

            select_redis(project)
        elif stage == "controls":
            contradict(project)
        elif stage == "policy":
            regress(project)
            extra = ["--changed-from", dest.parent / "full"]
        else:
            require(stage == "full", "unknown stage")
        cmd = [
            sys.executable,
            "-B",
            "-u",
            ROOT / "tests/live_driver.py",
            project,
            stage,
            "--out",
            dest,
            *extra,
            *args,
        ]
        result = measure(cmd, dest)
        require(result.returncode == int(stage != "full"), "unexpected driver status")
        target = read(dest / "managed-target.json")
        require(
            read(dest / "released.json")
            == dict(
                clusterUID=target["clusterUID"], namespaceUID=target["namespaceUID"], absent=True
            ),
            "incomplete release",
        )
        final = read(dest / "final-inventory.json")
        require(
            set(final) == {"jobs", "pods", "configmaps", "secrets"} and not any(final.values()),
            "missing census or incomplete retirement",
        )
        expected = set(read(dest / "managed/provision.json")["plans"])
        require(
            expected
            == {p.stem for p in (dest / "managed-results").glob("*.json")}
            == {p.parent.name for p in (dest / "managed-results").glob("*/receipt.json")},
            "missing results or receipts",
        )
        verdicts = [read(p) for p in (dest / "managed-results").glob("*.json")]
        require(
            len(verdicts) == {"full": 10, "controls": 2, "policy": 1, "drift": 1}[stage],
            "wrong verdict count",
        )
        if stage != "full":
            expected_reasons = {
                "controls": [
                    "explicit mismatch at assert-cache-value",
                    "explicit mismatch at refused-above-limit",
                ],
                "policy": ["explicit mismatch at refused-above-limit"],
                "drift": ["explicit mismatch at assert-cache-value"],
            }
            require(
                sorted(v["reason"] for v in verdicts) == expected_reasons[stage],
                "unexpected mismatch",
            )
        for v in verdicts:
            require(
                v["status"] == "passed"
                if stage == "full"
                else v["status"] == "failed" and v["reason"].startswith("explicit mismatch at "),
                "unexpected verdict",
            )


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["full", "controls", "drift", "policy"])
    parser.add_argument("dest", type=Path)
    args, other = parser.parse_known_args()
    run(args.stage, args.dest.resolve(), *other)
