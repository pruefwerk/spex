"""Static images for Kind. Build an uncompressed Docker-load archive without changing host tags."""

import argparse
import hashlib
import io
import json
import os
import subprocess as sp
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = "spex-probe:dev"
HTTP = "spex-http-probe:v0.1.0"
ECHO = "ghcr.io/pruefwerk/spex-probe-custom-echo:0.1.0"
REPO = ROOT.parents[1]
IMAGES = {
    MAIN: (REPO, "./cmd/spex-probe"),
    HTTP: (REPO / "bundles/http/probe", "."),
    ECHO: (ROOT, "./cmd/echo"),
}


def add(tar, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    tar.addfile(entry, io.BytesIO(data))


def build(output, arch):
    manifest, configs = [], {}
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(output, "w") as archive:
        for image, (wd, source) in IMAGES.items():
            f = Path(tmp) / "run"
            sp.run(
                ["go", "build", "-buildvcs=false", "-trimpath", "-ldflags=-s -w", "-o", f, source],
                env=dict(os.environ, CGO_ENABLED="0", GOOS="linux", GOARCH=arch),
                cwd=wd,
                check=True,
            )
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w") as layer:
                d = tarfile.TarInfo("tmp")
                d.type, d.mode = tarfile.DIRTYPE, 0o1777
                layer.addfile(d)
                item = tarfile.TarInfo("run")
                item.size, item.mode = f.stat().st_size, 0o755
                with f.open("rb") as binary:
                    layer.addfile(item, binary)
            raw = data.getvalue()
            digest = hashlib.sha256(raw).hexdigest()
            config = json.dumps(
                dict(
                    architecture=arch,
                    os="linux",
                    config={"Entrypoint": ["/run"], "User": "65532:65532"},
                    rootfs={"type": "layers", "diff_ids": ["sha256:" + digest]},
                )
            ).encode()
            cid = hashlib.sha256(config).hexdigest()
            add(archive, cid + ".json", config)
            add(archive, digest + "/layer.tar", raw)
            manifest.append(
                dict(Config=cid + ".json", RepoTags=[image], Layers=[digest + "/layer.tar"])
            )
            configs[image] = "sha256:" + cid
        add(archive, "manifest.json", json.dumps(manifest).encode())
    return configs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--ids", required=True, type=Path)
    args = parser.parse_args()
    args.ids.write_text(json.dumps(build(args.out, args.arch), indent=2) + "\n")
