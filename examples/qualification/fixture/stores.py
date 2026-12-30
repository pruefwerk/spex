"""Prepare independent data before handing a read-only PostgreSQL identity to probes."""

import hashlib
import json
import os
import re
import secrets
import socket
import subprocess as sp
import urllib.request
from importlib.metadata import distribution
from pathlib import Path

from provision import name, require


def pg_bin():
    return (
        Path(os.environ["PG_BIN"])
        if "PG_BIN" in os.environ
        else distribution("pgserver").locate_file("pgserver/pginstall/bin")
    )


def pgsql(db, sql, config, user="postgres", password=None):
    cmd = [
        pg_bin() / "psql",
        "-X",
        "-A",
        "-q",
        "-t",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        "127.0.0.1",
        "-p",
        str(config["port"]),
        "-U",
        user,
        "-d",
        db,
    ]
    return sp.check_output(
        cmd,
        input=sql,
        text=True,
        env=dict(os.environ, PGPASSWORD=password or config["admin"]),
        timeout=15,
    ).strip()


def seed(config, run, user_id):
    name(user_id)
    if not re.fullmatch("[a-z0-9-]+", run):
        raise ValueError("invalid fixture ID")
    pgsql("app", f"TRUNCATE users; INSERT INTO users VALUES ('{user_id}','{run}');", config)
    got = pgsql(
        "app",
        "select id, scenario_run_id, has_table_privilege('users','UPDATE'),has_table_privilege('users','DELETE'),has_table_privilege('users','INSERT') from users;",
        config,
        config["username"],
        config["password"],
    )
    if got != user_id + "|" + run + "|f|f|f":
        raise ValueError("unexpected row or database role")
    return "Single isolated row read as spex_reader, update/delete/insert denied: " + got


def policy_check(addr, digest):
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with op.open("http://127.0.0.1:" + str(addr) + "/v1/policies", timeout=4) as r:
        policies = json.load(r)["result"]
    if len(policies) != 1 or hashlib.sha256(policies[0]["raw"].encode()).hexdigest() != digest:
        raise ValueError("deployed Rego differs from source")
    return "OPA /v1/policies returned one module matching sha256 " + digest


def supply(s, requests, policy):
    root, proofs = s.folder, s.proofs
    if "decision" in requests:
        digest = requests["decision"]["sha256"]
        require(
            hashlib.sha256(policy.read_bytes()).hexdigest() == digest,
            "wrong policy source for plan",
        )
        a = s.port()
        s.start(
            ["opa", "run", "--server", "--skip-version-check", "--addr", "127.0.0.1:" + a, policy],
            port=a,
        )
        s.ports["opa"] = int(a)
        proofs["decision"] = policy_check(a, digest)
    if "users" in requests:
        pg = dict(
            port=s.port(),
            username="spex_reader",
            admin=secrets.token_hex(24),
            password=secrets.token_hex(24),
        )

        def run(*cmd):
            sp.run(
                [pg_bin() / cmd[0], *cmd[1:]], cwd=root, stdout=sp.DEVNULL, timeout=30, check=True
            )

        (root / "pw").write_text(pg["admin"] + "\n")
        run(
            "initdb",
            "-D",
            "db",
            "-U",
            "postgres",
            "--pwfile=pw",
            "-A",
            "scram-sha-256",
            "--no-locale",
            "--encoding=UTF8",
            "--no-sync",
        )
        (root / "pw").unlink()
        with (root / "db/postgresql.conf").open("a") as f:
            f.write(
                "\nlisten_addresses = '127.0.0.1'\nunix_socket_directories = ''\nport = "
                + pg["port"]
                + "\n"
            )
        s.start(
            [pg_bin() / "postgres", "-D", "db"],
            ready="database system is ready to accept connections",
        )
        pgsql("postgres", "CREATE DATABASE app;", pg)
        pgsql(
            "app",
            f"CREATE TABLE users (id text NOT NULL, scenario_run_id text NOT NULL); CREATE ROLE spex_reader LOGIN PASSWORD '{pg['password']}'; GRANT SELECT ON users TO spex_reader;",
            pg,
        )
        u = requests["users"]
        proofs["users"] = seed(pg, u["run"], u["id"])
        s.ports["postgres"] = int(pg["port"])
        s.credentials["postgres-credentials"] = {k: pg[k] for k in ("username", "password")}
    if "cache" in requests:
        cache = requests["cache"]
        key, value = cache["key"], cache["value"]
        require(
            isinstance(key, str) and isinstance(value, str) and key and value, "missing Redis seed"
        )

        def bulk(s):
            raw = s.encode()
            return b"$" + str(len(raw)).encode() + b"\r\n" + raw + b"\r\n"

        r = s.port()
        s.start(
            [
                "redis-server",
                "--port",
                r,
                "--bind",
                "127.0.0.1",
                "--appendonly",
                "no",
                "--save",
                "",
            ],
            port=r,
        )
        with (
            socket.create_connection(("127.0.0.1", int(r)), timeout=2) as c,
            c.makefile("rb") as stream,
        ):
            c.sendall(
                b"*3\r\n"
                + bulk("SET")
                + bulk(key)
                + bulk(value)
                + b"*2\r\n"
                + bulk("GET")
                + bulk(key)
            )
            expected = b"+OK\r\n" + bulk(value)
            require(stream.read(len(expected)) == expected, "Redis seed failed")
        s.ports["redis"] = int(r)
        proofs["cache"] = "SET and GET " + key + " returned " + value
