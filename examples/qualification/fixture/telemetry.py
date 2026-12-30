"""Loopback Mosquitto and Kafka with the repository's ingestor and GraphQL fixture."""

import base64
import json
import os
import secrets
import subprocess as sp
import time
import urllib.request
from pathlib import Path

from provision import name, require

BIN = Path(__file__).resolve().parents[1] / "bin"
HOST = "127.0.0.1"


def readiness(s, ports, publish_env):
    folder = s.folder
    # A unique, unrelated sentinel proves the subscription and projection are ready.
    event = dict(
        scenarioRunId="preflight-" + secrets.token_hex(8),
        correlationId="heartbeat",
        deviceId="canary",
        tenantId="tenant-dev",
        measurement="energy.total",
        unit="kWh",
        value=7,
    )
    op = dict(
        operationType="mqtt.publish",
        operationId="canary",
        provider="mqtt",
        timeout="5s",
        binding={"with": {"brokerURL": publish_env["MQTT_BROKER_URL"]}},
        **{
            "with": dict(
                topic="telemetry/tenant-dev/canary/readings",
                clientId="canary",
                payload=json.dumps(event),
            )
        },
    )
    (folder / "op.json").write_text(json.dumps(op))
    sp.run(
        [
            BIN / "spex-probe",
            "mqtt",
            "run",
            "--operation-file",
            folder / "op.json",
            "--result-file",
            folder / "out.json",
        ],
        check=True,
        stdout=sp.DEVNULL,
        env=dict(
            os.environ,
            SPEX_MQTT_USERNAME=publish_env["MQTT_USERNAME"],
            SPEX_MQTT_PASSWORD=publish_env["MQTT_PASSWORD"],
        ),
        timeout=12,
    )
    request = urllib.request.Request(
        f"http://{HOST}:{ports['graphql']}/graphql",
        data=json.dumps(dict(variables=event)).encode(),
        headers={"Authorization": "Bearer preflight"},
    )
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(150):
        s.check()
        with client.open(request, timeout=2) as r:
            if json.load(r)["data"]["latestDeviceReading"] == event:
                return event["scenarioRunId"]
        time.sleep(0.2)
    raise RuntimeError("MQTT canary absent from projection")


def supply(s, q, address, scope, broker):
    folder = s.folder
    if not {"kafka", "mqtt"}.intersection(scope):
        return
    flow = {"ingress", "projection", "events"}
    require(not flow.intersection(q) or flow.issubset(q), "partial telemetry request")
    stream = name(q["events"]["topic"]) if "events" in q else ""
    history = name(q["archive"]["topic"]) if "archive" in q else ""
    seed_id = name(q["archive"]["id"]) if history else ""
    require(stream != history, "distinct Kafka topics required")
    if "kafka" in scope:
        external, local, control = (int(s.port()) for _ in range(3))
        broker = f"{HOST}:{local}"
        conf = folder / "kafka.properties"
        conf.write_text(f"""process.roles=broker,controller
node.id=1
controller.quorum.voters=1@{HOST}:{control}
listeners=LOCAL://{broker},POD://{HOST}:{external},CONTROLLER://{HOST}:{control}
advertised.listeners=LOCAL://{broker},POD://{address}:{external}
inter.broker.listener.name=LOCAL
controller.listener.names=CONTROLLER
listener.security.protocol.map=LOCAL:PLAINTEXT,POD:PLAINTEXT,CONTROLLER:PLAINTEXT
log.dirs={folder}/data
num.network.threads=1
num.io.threads=2
num.partitions=1
offsets.topic.num.partitions=1
offsets.topic.replication.factor=1
group.initial.rebalance.delay.ms=0
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1
log.cleaner.enable=false
auto.create.topics.enable=false
    """)
        java = [
            "java",
            "-Xms48m",
            "-Xmx132m",
            "-XX:ActiveProcessorCount=2",
            "-XX:+UseSerialGC",
            "-Dlog4j.configuration=file:"
            + str(Path(os.environ["KAFKA_HOME"]) / "config/tools-log4j.properties"),
            "-cp",
            os.environ["KAFKA_HOME"] + "/libs/*",
        ]
        uid = base64.urlsafe_b64encode(secrets.token_bytes(16)).decode().rstrip("=")
        sp.run(
            [*java, "kafka.tools.StorageTool", "format", "-t", uid, "-c", conf],
            cwd=folder,
            stdout=sp.DEVNULL,
            check=True,
            timeout=30,
        )
        (folder / "log4j.properties").write_text(
            "log4j.rootLogger=INFO, console\nlog4j.appender.console=org.apache.log4j.ConsoleAppender\nlog4j.appender.console.layout=org.apache.log4j.PatternLayout\n"
        )
        java[5] = "-Dlog4j.configuration=file:" + str(folder / "log4j.properties")
        s.start([*java, "kafka.Kafka", conf], ready="Kafka Server started")
        seed = sp.check_output(
            [BIN / "telemetry-seed", broker, stream, history, seed_id], text=True, timeout=30
        )
        s.ports["kafka"] = external
        if history:
            s.proofs["archive"] = "Wrote and reread " + seed_id + " at " + seed
    if "mqtt" in scope:
        require(stream and broker, "missing live broker")
        mqtt, graphql = int(s.port()), int(s.port())
        secret = secrets.token_urlsafe(24)
        auth = folder / "passwords"
        auth.write_text("spex:" + secret + "\n")
        auth.chmod(0o600)
        sp.run(["mosquitto_passwd", "-U", auth], check=True)
        (folder / "mqtt.conf").write_text(
            f"listener {mqtt} {HOST}\npassword_file {auth}\nallow_anonymous false\n"
        )
        s.start(["mosquitto", "-c", "mqtt.conf"], ready="running")

        env = dict(
            MQTT_BROKER_URL=f"tcp://{HOST}:{mqtt}",
            MQTT_USERNAME="spex",
            MQTT_PASSWORD=secret,
            REDPANDA_BROKERS=broker,
            GRAPHQL_ADDRESS=f"{HOST}:{graphql}",
            GRAPHQL_REQUIRE_AUTH="true",
            REDPANDA_TOPIC=stream,
            MQTT_TOPIC_FILTER="telemetry/+/+/readings",
        )
        log = folder / f"child-{len(s.children)}.log"
        s.start([BIN / "spex-demo-stack", "telemetry"], env=env)
        signals = (
            "ingesting MQTT " + env["MQTT_TOPIC_FILTER"] + " into Redpanda topic " + stream,
            "serving GraphQL on " + env["GRAPHQL_ADDRESS"],
        )
        deadline = time.monotonic() + 120
        while True:
            s.check()
            lines = log.read_text(errors="replace").splitlines()
            if all(any(line.endswith(msg) for line in lines) for msg in signals):
                break
            if time.monotonic() >= deadline:
                raise TimeoutError("telemetry subscription or GraphQL listener unavailable")
            time.sleep(0.1)
        bridge = readiness(s, dict(graphql=graphql), env)
        s.ports.update(mqtt=mqtt, graphql=graphql)
        s.credentials["mqtt-credentials"] = dict(username="spex", password=secret)
        s.proofs["ingress"] = "Authenticated canary reached projection " + bridge
        s.proofs["events"] = "Single partition " + stream + " with independent canary " + bridge
    return broker
