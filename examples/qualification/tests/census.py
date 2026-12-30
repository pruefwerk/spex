"""Instrument either trial immediately before the normal namespace release."""

from pair import cluster, identity, read, require, write
from retire import inventory


def sample(root):
    target = read(root / "managed-target.json")
    require(
        target["clusterUID"] == cluster() and target["namespaceUID"] == identity(), "target changed"
    )
    write(root / "final-inventory.json", inventory())
