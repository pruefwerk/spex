"""One owner per common lifetime. Record local listener and process observations."""

import errno
import socket
import time
from contextlib import ExitStack, contextmanager

from pair import require, write
from session import provision


def observed(ports, active):
    opened = []
    for name, value in ports.items():
        with socket.socket() as sock:
            sock.settimeout(2)
            result = sock.connect_ex(("127.0.0.1", int(value)))
            require(result in (0, errno.ECONNREFUSED), "indeterminate endpoint " + name)
            if result == 0:
                opened.append(name)
    require(set(opened) == set(active), "unexpected listener inventory " + str(opened))
    return sorted(opened)


def dispatch(schedule, acquire, run, retired):
    """Drive the same lease protocol for any provider. Call only with a validated plan."""
    waves = schedule["waves"]
    end = {name: i for i, w in enumerate(waves) for name in w["stop"]}
    live = {}
    with ExitStack() as all_owners:
        for i, w in enumerate(waves):
            record = dict(begin=time.monotonic_ns(), opened=[])
            groups = {}
            for name in w["start"]:
                groups.setdefault(end[name], set()).add(name)
            # Longer lifetimes enclose shorter dependent ones.
            for last, scope in sorted(groups.items(), reverse=True):
                stack = all_owners.enter_context(ExitStack())
                grant = stack.enter_context(acquire(scope, last, record))
                live[i, last] = (stack, grant)
            run(w, [grant for _, grant in live.values()], record)
            record["cases"] = w["cases"]
            record["collected"] = time.monotonic_ns()
            record["closed"] = []
            for key in reversed(list(live)):
                if key[1] == i:
                    stack, grant = live.pop(key)
                    stack.close()
                    record["closed"].append(list(key))
            retired(w, record)
        require(not live, "incomplete lifetime")


def execute(schedule, requests, policy, runtime, ssh, images, root, collect):
    trace = []
    ports = runtime["ports"]
    broker = None

    @contextmanager
    def acquire(scope, last, record):
        nonlocal broker
        with provision(
            requests, policy, runtime["address"], ssh, images, scope, broker, list(ports.values())
        ) as (owner, state):
            new, workflow, credentials, proofs, services, pids, internal = state
            require(
                new.keys() == scope
                and not scope.intersection(ports)
                and not set(new.values()).intersection(ports.values()),
                "duplicate endpoint",
            )
            if "kafka" in scope:
                broker = internal
            if workflow:
                require(not runtime["workflow"], "duplicate workflow")
                runtime["workflow"] = workflow
            ports.update(new)
            runtime["services"].extend(services)
            record["opened"].append(
                dict(owner=owner.pid, ports=new, services=services, pids=pids, through=last)
            )
            yield owner, credentials, proofs
            require(owner.is_alive(), "owner exited before release")

    def run(w, grants, record):
        print(
            "wave",
            len(trace) + 1,
            "active",
            w["active"],
            "stop after collection",
            w["stop"],
            flush=True,
        )
        write(root / "runtime.json", runtime)
        record["before"] = observed(ports, w["active"])
        record["ready"] = time.monotonic_ns()
        owners, creds, attest = [], {}, {}
        for owner, credentials, proofs in grants:
            require(
                owner.is_alive()
                and not creds.keys() & credentials.keys()
                and not attest.keys() & proofs.keys(),
                "dead or ambiguous service owner",
            )
            owners.append(owner)
            creds.update(credentials)
            attest.update(proofs)
        record["owners"] = [p.pid for p in owners]
        required = {role for k in w["cases"] for role in schedule["roles"][k]}
        collect(w, owners, creds, {r: attest[r] for r in required})
        record["after"] = observed(ports, w["active"])

    def retired(w, record):
        record["remaining"] = observed(ports, set(w["active"]) - set(w["stop"]))
        record["end"] = time.monotonic_ns()
        trace.append(record)
        write(root / "execution.json", trace)

    dispatch(schedule, acquire, run, retired)
