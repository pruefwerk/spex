"""One owner for local services, readiness, forwarding and reverse-order cleanup."""

import multiprocessing
import os
import signal
import socket
import subprocess as sp
import tempfile
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from provision import require

PORTS = {
    "cache": "redis",
    "users": "postgres",
    "decision": "opa",
    "documents": "mongo",
    "series": "influx",
    "queue": "rabbit",
    "workflow": "temporal",
    "projection": "graphql keycloak",
    "echo": "echo",
    "ingress": "mqtt",
    "events": "kafka",
    "archive": "kafka",
}


def stop(p):
    p.terminate()
    try:
        p.wait(5)
    except sp.TimeoutExpired:
        p.kill()
        p.wait(5)


class Session:
    def __init__(self, folder, stack):
        self.folder, self.stack = folder, stack
        self.children = []
        self.ports, self.credentials, self.proofs = {}, {}, {}
        self.workflow = None
        self.allocated = set()

    def port(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            value = str(sock.getsockname()[1])
            if value in self.allocated:
                return self.port()
            self.allocated.add(value)
            return value

    def check(self):
        for p in self.children:
            require(p.poll() is None, "unexpected exit of " + str(p.args[0]))

    def start(self, cmd, *, port=None, ready=None, cwd=None, env=None, timeout=120):
        log = self.folder / f"child-{len(self.children)}.log"
        with log.open("wb") as out:
            p = sp.Popen(
                cmd,
                cwd=cwd or self.folder,
                stdin=sp.DEVNULL,
                stdout=out,
                stderr=sp.STDOUT,
                env=dict(os.environ, **(env or {})),
            )
        self.stack.callback(stop, p)
        self.children.append(p)
        end = time.monotonic() + timeout
        while ready or port:
            self.check()
            if ready:
                if ready in log.read_text(errors="replace"):
                    break
            else:
                try:
                    with socket.create_connection(("127.0.0.1", int(port)), timeout=1):
                        break
                except OSError:
                    pass
            if time.monotonic() >= end:
                raise TimeoutError("startup of " + str(cmd[0]))
            time.sleep(0.1)
        return p

    def forward(self, address, ssh):
        if ssh:
            cmd = [ssh, "-o", "ExitOnForwardFailure=yes", "-N"]
            for p in self.ports.values():
                cmd.extend(["-R", f"{address}:{p}:127.0.0.1:{p}"])
            self.start(cmd)
        else:
            for p in self.ports.values():
                self.start(
                    [
                        "socat",
                        f"TCP4-LISTEN:{p},bind={address},reuseaddr,fork",
                        f"TCP4:127.0.0.1:{p}",
                    ]
                )
        time.sleep(2)
        self.check()


def supervise(pipe, requests, policy, address, ssh, images, scope, broker, excluded):
    import host
    import stores
    import telemetry

    def shutdown(*_):
        raise SystemExit(1)

    signal.signal(signal.SIGTERM, shutdown)
    with pipe, tempfile.TemporaryDirectory() as work, ExitStack() as stack:
        s = Session(Path(work), stack)
        s.allocated.update(map(str, excluded))
        local = {k: v for k, v in requests.items() if set(PORTS[k].split()) <= scope}
        stores.supply(s, local, policy)
        host.supply(s, local, images)
        broker = telemetry.supply(s, requests, address, scope, broker)
        require(
            set(s.ports) == scope and len(set(s.ports.values())) == len(scope), "wrong endpoints"
        )
        # The stream proof comes from the live projection canary, not Kafka startup.
        proofs = set(local) - {"events"}
        if "mqtt" in scope:
            proofs.add("events")
        require(s.proofs.keys() == proofs, "wrong proof coverage")
        services = [Path(p.args[0]).name for p in s.children]
        pids = [p.pid for p in s.children]
        s.forward(address, ssh)
        pipe.send((s.ports, s.workflow, s.credentials, s.proofs, services, pids, broker))
        # EOF also releases services if the driver dies before normal shutdown.
        while not pipe.poll(0.25):
            s.check()


@contextmanager
def provision(requests, policy, address, ssh, images, scope, broker, excluded):
    ctx = multiprocessing.get_context("spawn")
    reader, writer = ctx.Pipe()
    owner = ctx.Process(
        target=supervise,
        args=(writer, requests, policy, address, ssh, images, scope, broker, excluded),
    )
    owner.start()
    writer.close()
    try:
        require(reader.poll(480), "provider startup timeout")
        state = reader.recv()
        yield owner, state
    finally:
        reader.close()
        owner.join(40)
        if owner.is_alive():
            owner.terminate()
            owner.join(30)
        require(owner.exitcode == 0, "provider startup or teardown failed")
