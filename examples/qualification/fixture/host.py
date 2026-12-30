"""Protocol-specific disposable services. The session owns every child and data directory."""

import asyncio
import json
import os
import secrets
import shutil
from pathlib import Path

from images import ECHO
from provision import influx, mongo, rabbit, realm, tokencheck
from provision import name as valid

ROOT = Path(__file__).resolve().parents[1]


def supply(s, requests, images):
    folder, proof = s.folder, s.proofs
    from collections import defaultdict

    addr = defaultdict(s.port)

    def host(n):
        return "127.0.0.1:" + addr[n]

    def serve(name, *cmd, **env):
        work = folder / name
        work.mkdir(exist_ok=True)
        s.start(cmd, port=addr[name], cwd=work, env=env)

    def expose(endpoint, source, ref=None, **keys):
        s.ports[endpoint] = int(addr[source])
        if ref:
            s.credentials[ref] = keys

    if "documents" in requests:
        serve(
            "mongodb",
            "mongod",
            "--bind_ip",
            "127.0.0.1",
            "--port",
            addr["mongodb"],
            "--dbpath",
            str(folder / "mongodb"),
            "--nounixsocket",
            "--wiredTigerCacheSizeGB",
            "0.25",
            "--quiet",
        )
        proof["documents"] = mongo(host("mongodb"), **requests["documents"])
        expose("mongo", "mongodb")
    if "series" in requests:
        serve(
            "influxdb",
            "influxd",
            "--http-bind-address",
            host("influxdb"),
            "--bolt-path",
            "./influx.bolt",
            "--sqlite-path",
            "./influx.sqlite",
            "--engine-path",
            "./engine",
            "--reporting-disabled",
        )
        token = secrets.token_hex(32)
        proof["series"] = influx(host("influxdb"), token, **requests["series"])
        expose("influx", "influxdb", "influxdb-credentials", token=token)
    if "queue" in requests:
        password = secrets.token_hex(24)
        wd = folder / "rabbitapi"
        wd.mkdir()
        (wd / "enabled_plugins").write_text("[rabbitmq_management].\n")
        (wd / "rabbitmq.conf").write_text(
            f"listeners.tcp.1 = {host('rabbitmq')}\nmanagement.tcp.ip = 127.0.0.1\nmanagement.tcp.port = {addr['rabbitapi']}\n"
            f"default_user = spex\ndefault_pass = {password}\ndistribution.listener.interface = 127.0.0.1\n"
            "disk_free_limit.absolute = 100MB\n"
        )
        env = dict(
            HOME=str(wd),
            ERL_EPMD_ADDRESS="127.0.0.1",
            ERL_EPMD_PORT=addr["epmd"],
            RABBITMQ_DIST_PORT=addr["dist"],
            RABBITMQ_ENABLED_PLUGINS_FILE=str(wd / "enabled_plugins"),
            RABBITMQ_CONFIG_FILE=str(wd / "rabbitmq.conf"),
            RABBITMQ_LOG_BASE=str(wd),
            RABBITMQ_MNESIA_BASE=str(wd / "data"),
            RABBITMQ_NODENAME="spex@localhost",
            RABBITMQ_PID_FILE=str(wd / "rabbit.pid"),
            RABBITMQ_SERVER_ADDITIONAL_ERL_ARGS="+S 2:2 +SDcpu 1 +SDio 1",
            RABBITMQ_CONF_ENV_FILE=str(wd / "no-reuse"),
            RABBITMQ_PLUGINS_EXPAND_DIR=str(wd / "plugins"),
        )
        serve("epmd", "epmd", ERL_EPMD_ADDRESS="127.0.0.1", ERL_EPMD_PORT=addr["epmd"])
        serve("rabbitapi", "rabbitmq-server", **env)
        proof["queue"] = rabbit(host("rabbitapi"), "spex", password, **requests["queue"])
        expose("rabbit", "rabbitmq", "rabbitmq-credentials", username="spex", password=password)
    if "workflow" in requests:
        import workflow

        wid = valid(requests["workflow"]["id"])
        serve(
            "grpc",
            "temporal",
            "server",
            "start-dev",
            "--ip",
            "127.0.0.1",
            "--headless",
            "--port",
            addr["grpc"],
            "--http-port",
            addr["temporal"],
        )
        runid = asyncio.run(workflow.start(host("grpc"), wid))
        proof["workflow"] = f"Temporal worker returned settled for {wid} execution {runid}"
        s.workflow = runid
        expose("temporal", "temporal")
    if "echo" in requests:
        serve("echo", ROOT / "bin/echo", "serve", host("echo"))
        expose("echo", "echo")
        proof["echo"] = "HTTP echo service and preloaded probe " + images[ECHO]
    if "projection" in requests:
        keyhome = folder / "keycloak"
        shutil.copytree(os.environ["KEYCLOAK_HOME"], keyhome)
        key = secrets.token_hex(24)
        target = keyhome / "data/import"
        target.mkdir(parents=True, exist_ok=True)
        (target / "dev-realm.json").write_text(json.dumps(realm(key)))
        serve(
            "keycloak",
            keyhome / "bin/kc.sh",
            "start-dev",
            "--http-host=127.0.0.1",
            "--http-port=" + addr["keycloak"],
            "--cache=local",
            "--hostname-strict=false",
            "--import-realm",
            JAVA_OPTS_APPEND="-Xms64m -Xmx384m -XX:ActiveProcessorCount=2",
        )
        proof["projection"] = tokencheck(host("keycloak"), key)
        expose("keycloak", "keycloak", "keycloak-client", clientSecret=key)
