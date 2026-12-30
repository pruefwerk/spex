"""Time the unmodified driver command and sample declared localhost listeners on Linux."""

import json
import subprocess
import time
from pathlib import Path


def measure(cmd, dest):
    start = time.monotonic_ns()
    frames = []

    def sample():
        try:
            ports = json.loads((dest / "runtime.json").read_bytes())["ports"]
        except (FileNotFoundError, json.JSONDecodeError):
            return
        active = []
        for path, host in [
            ("/proc/net/tcp", "0100007F"),
            ("/proc/net/tcp6", "0000000000000000FFFF00000100007F"),
        ]:
            if not Path(path).exists():
                continue
            local = {f"{host}:{int(p):04X}": k for k, p in ports.items()}
            with Path(path).open() as f:
                next(f)
                for line in f:
                    columns = line.split()
                    if columns[1] in local and columns[3] == "0A":
                        active.append(local[columns[1]])
        active = sorted(set(active))
        now = time.monotonic_ns() - start
        if not frames or frames[-1]["active"] != active:
            frames.append(dict(active=active, first=now, count=0))
        frames[-1].update(last=now, count=frames[-1]["count"] + 1)

    with subprocess.Popen(cmd) as child:
        while child.poll() is None:
            sample()
            time.sleep(0.25)
        sample()
    (dest / "observed.json").write_text(
        json.dumps(dict(elapsedNs=time.monotonic_ns() - start, frames=frames), indent=2) + "\n"
    )
    return child
