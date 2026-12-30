"""Disposable PostgreSQL single-user backend for the supported SQL projection."""

import json
import re
import subprocess as sp
import tempfile

from provision import name, require
from stores import pg_bin

SQL = "select scenario_run_id, id from users where id = $1"


def query(request, inputs):
    require(isinstance(request, dict) and request.keys() == {"id", "run"}, "unsupported seed")
    require(
        isinstance(inputs, dict)
        and inputs.keys() == {"query", "args", "correlationId", "match"}
        and inputs["query"] == SQL,
        "unsupported SQL operation",
    )
    user, run = name(request["id"]), request["run"]
    require(isinstance(run, str) and re.fullmatch("[a-z0-9-]{1,128}", run), "invalid fixture ID")
    args = inputs["args"]
    require(
        isinstance(args, list) and len(args) == 1 and args[0] == inputs["correlationId"],
        "bad SQL args",
    )
    arg = name(args[0])
    # Standalone PostgreSQL has no client bind protocol. Only allowlisted tokens
    # enter the script. Neither seed value comes from the assertion matchers.
    script = f"""CREATE TABLE users (id text NOT NULL, scenario_run_id text NOT NULL);
INSERT INTO users VALUES ('{user}', '{run}');
CREATE ROLE spex_reader LOGIN;
GRANT SELECT ON users TO spex_reader;
SET ROLE spex_reader;
PREPARE spex(text) AS {SQL};
CREATE TEMP TABLE observed AS EXECUTE spex('{arg}');
COPY (SELECT 'spex-json:' || coalesce(json_agg(t), '[]'::json)::text FROM observed t) TO STDOUT;
"""
    pg = pg_bin().resolve()
    with tempfile.TemporaryDirectory() as work:

        def execute(tool, *argv, data=""):
            return sp.run(
                [pg / tool, *argv],
                cwd=work,
                input=data,
                text=True,
                capture_output=True,
                check=True,
                timeout=30,
            ).stdout

        execute(
            "initdb",
            "-D",
            "db",
            "-U",
            "postgres",
            "--auth=reject",
            "--no-locale",
            "--encoding=UTF8",
            "--no-sync",
        )
        output = execute(
            "postgres", "--single", "-D", "db", "-c", "exit_on_error=on", "postgres", data=script
        )
    require(output.count("spex-json:") == 1, "missing or duplicated SQL result")
    rows = json.loads(output.partition("spex-json:")[2].partition("\n")[0])
    require(
        isinstance(rows, list)
        and all(
            isinstance(r, dict)
            and r.keys() == {"scenario_run_id", "id"}
            and all(isinstance(v, str) for v in r.values())
            for r in rows
        ),
        "invalid SQL rows",
    )
    return rows
