"""One disposable test-only write between startup attestation and native collection."""

import socket

import yaml
from pair import read, require, write


def select_redis(src):
    f = src / "derived/kind-suite.yaml"
    doc = yaml.safe_load(f.read_bytes())
    doc["spec"]["scenarios"] = ["../spex/examples/providers/redis/redis-cache-value.yaml"]
    f.write_text(yaml.safe_dump(doc, sort_keys=False))


def disturb(root):
    ports = read(root / "runtime.json")["ports"]
    requests = read(root / "managed/provision.json")["requests"]
    require(
        set(ports) == {"redis"}
        and requests == {"cache": dict(key="cache:user-123", value="active")},
        "requires disposable isolated control",
    )
    with socket.create_connection(("127.0.0.1", ports["redis"]), timeout=3) as c:
        with c.makefile("rb") as stream:
            c.sendall(b"GET cache:user-123\r\nSET cache:user-123 expired\r\nGET cache:user-123\r\n")
            require(
                stream.read(30) == b"$6\r\nactive\r\n+OK\r\n$7\r\nexpired\r\n",
                "unexpected drift control response",
            )
    write(
        root / "drift.json",
        dict(before="active", after="expired", key="cache:user-123", port=ports["redis"]),
    )
