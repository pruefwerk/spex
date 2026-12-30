"""Exercise the fixed SQL shape, independent seed and failure boundaries."""

import subprocess
import sys
import unittest
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fixture"))
from standalone import SQL, pg_bin, query

SEED = dict(id="user-123", run="check-01")
OP = dict(
    query=SQL,
    args=["user-123"],
    correlationId="user-123",
    match=[dict(path="$.id", equalsString="other")],
)


class StandaloneTests(unittest.TestCase):
    def test_real_postgres(self):
        try:
            pg_bin()
        except PackageNotFoundError:
            self.skipTest("set PG_BIN or install pgserver to exercise PostgreSQL")
        # A conflicting matcher cannot change which row PostgreSQL returns.
        self.assertEqual(query(SEED, OP), [dict(id="user-123", scenario_run_id="check-01")])
        self.assertEqual(query(dict(SEED, id="other"), OP), [])

    def test_reject_unsupported_before_spawn(self):
        bad = "bad'value"
        cases = [
            (dict(SEED, id=bad), OP),
            (dict(SEED, run="bad\nrun"), OP),
            (SEED, dict(OP, query=SQL + "; SELECT 1")),
            (SEED, dict(OP, args=[])),
            (SEED, dict(OP, args=[bad], correlationId=bad)),
            (SEED, dict(OP, args=["other"])),
            (SEED, dict(OP, extra=True)),
        ]
        with patch("standalone.sp.run") as start:
            for request, inputs in cases:
                with self.subTest(request=request, inputs=inputs), self.assertRaises(ValueError):
                    query(request, inputs)
            start.assert_not_called()

    @patch("standalone.pg_bin", return_value=Path("/unused"))
    @patch("standalone.sp.run")
    def test_backend_errors_never_become_empty_rows(self, start, _):
        for output in [
            "",
            "spex-json:",
            "spex-json:[]\nspex-json:[]",
            "spex-json:null",
            "spex-json:[{}]",
        ]:
            start.return_value.stdout = output
            with self.assertRaises(ValueError):
                query(SEED, OP)
        start.side_effect = subprocess.CalledProcessError(1, "initdb")
        with self.assertRaises(subprocess.CalledProcessError):
            query(SEED, OP)


if __name__ == "__main__":
    unittest.main()
