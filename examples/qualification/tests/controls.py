"""Test-only projection of the two false expectations onto a fresh suite."""

import yaml
from provision import require


def contradict(src):
    suite = src / "derived/kind-suite.yaml"
    doc = yaml.safe_load(suite.read_text())
    doc["spec"]["scenarios"] = [
        "../spex/examples/providers/redis/redis-cache-value.yaml",
        "../policies/opa.yaml",
    ]
    suite.write_text(yaml.safe_dump(doc, sort_keys=False))
    for rel, old, new in [
        (
            "spex/examples/providers/redis/redis-cache-value.yaml",
            "equals: active",
            "equals: inactive",
        ),
        ("policies/opa.yaml", "/result: false", "/result: true"),
    ]:
        f = src / rel
        data = f.read_text()
        require(data.count(old) == 1, "unexpected case")
        f.write_text(data.replace(old, new))
