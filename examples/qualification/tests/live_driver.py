"""Instrument a disposable trial without rewriting the code being tested."""

import runpy
import sys
from pathlib import Path
from unittest.mock import patch


def drive(project, stage):
    fixture = project / "fixture"
    sys.path.insert(0, str(fixture))
    import pair
    from census import sample
    from drift import disturb

    collect, release = pair.run, pair.release

    def before_collection(root, *args):
        if stage == "drift":
            disturb(root)
        return collect(root, *args)

    def before_release(root, *args):
        sample(root)
        return release(root, *args)

    with (
        patch.object(pair, "run", before_collection),
        patch.object(pair, "release", before_release),
    ):
        runpy.run_path(str(fixture / "launch.py"), run_name="__main__")


if __name__ == "__main__":
    project = Path(sys.argv.pop(1))
    stage = sys.argv.pop(1)
    drive(project, stage)
