"""Local lifecycle tests. No cluster or external daemons are needed."""

import signal
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from session import Session


class SessionTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.stack = ExitStack()
        self.session = Session(Path(folder), self.stack)
        self.children = []
        spawn = subprocess.Popen

        def track(*args, **kwargs):
            # Also track the child when start() fails before returning its handle.
            child = spawn(*args, **kwargs)
            self.children.append(child)
            self.addCleanup(child.wait, timeout=3)
            self.addCleanup(child.kill)
            return child

        self.enterContext(patch.object(subprocess, "Popen", track))

    def start(self, setup="", **kwargs):
        child = setup + "\nimport time\nprint('ready')\ntime.sleep(18)"
        return self.session.start([sys.executable, "-u", "-c", child], **kwargs)

    def test_timeout_unwinds_partial_startup(self):
        with self.assertRaises(TimeoutError), self.stack:
            self.start(ready="ready", timeout=3)
            self.start(ready="never", timeout=0.25)
        self.assertEqual(len(self.children), 2)
        for child in self.children:
            self.assertIsNotNone(child.returncode)

    def test_exit_before_readiness(self):
        with self.assertRaises(ValueError), self.stack:
            self.start("raise SystemExit(4)", ready="ready", timeout=3)
        self.assertEqual(self.children[0].returncode, 4)

    def test_exit_after_readiness(self):
        with self.stack:
            child = self.start(ready="ready", timeout=3)
            self.session.check()
            child.terminate()
            child.wait(timeout=3)
            with self.assertRaises(ValueError):
                self.session.check()

    def test_interrupt_stops_dependents_first(self):
        snapshots = []
        with self.assertRaises(KeyboardInterrupt), self.stack:
            first = self.start(ready="ready", timeout=3)
            self.stack.callback(lambda: snapshots.append([p.returncode for p in self.children]))
            self.start(ready="ready", timeout=3)
            raise KeyboardInterrupt
        self.assertEqual(snapshots, [[None, -signal.SIGTERM]])
        self.assertIsNotNone(first.returncode)

    def test_term_resistant_child_is_reaped(self):
        with self.stack:
            child = self.start(
                "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)",
                ready="ready",
                timeout=3,
            )
            before = time.monotonic()
        self.assertLess(time.monotonic() - before, 12)
        self.assertEqual(child.returncode, -signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
