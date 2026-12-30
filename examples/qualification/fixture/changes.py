"""Optional developer selection. Never reuse a pass or issue a whole-suite verdict."""

import tempfile
from pathlib import Path

import yaml
from pair import read, require, write


def select(src, previous, out, compile_suite):
    old = previous / "initial"
    before = read(old / "provision.json")["plans"]
    prior = previous / ("runtime.json" if (previous / "runtime.json").exists() else "local.json")
    prefix = read(prior)["prefix"]
    suite = src / "derived/kind-suite.yaml"
    doc = yaml.safe_load(suite.read_text())
    paths = doc["spec"]["scenarios"]
    with tempfile.TemporaryDirectory() as work:
        new = Path(work) / "candidate"
        after = compile_suite(src, new, prefix)["plans"]
        require(after.keys() == before.keys(), "scenario inventory changed, run the full suite")

        def source(k):
            step = yaml.safe_load((new / k / "step-map.yaml").read_text())
            return Path(step["spec"]["scenarioFile"]).resolve()

        changed = [
            k
            for k in after
            if after[k] != before[k]
            or read(new / k / "qualification.json") != read(old / k / "qualification.json")
        ]
        affected = {source(k) for k in changed}
        selected = [p for p in paths if (suite.parent / p).resolve() in affected]
        require(len(selected) == len(affected), "ambiguous source selection")
        names = sorted(k for k in after if source(k) in affected)
    write(
        out / "selection.json",
        dict(
            scope="compiled-change-only",
            changed=sorted(changed),
            selected=names,
            unexecuted=sorted(set(after) - set(names)),
        ),
    )
    if selected:
        doc["spec"]["scenarios"] = selected
        suite.write_text(yaml.safe_dump(doc, sort_keys=False))
    return names
