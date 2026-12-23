"""The User Engine's release files (used by .github/workflows/images.yml and tests/packaging):

  dist/kairocraft-engine-<version>.tar.gz   deploy/ with every image pinned by its digest (docker-compose.yml, …)
  dist/install.sh                           deploy/install.sh for this release: the repository, the version and the
                                            tar.gz's sha256 written in (it installs only that file)
  dist/SHA256SUMS                           both files' sha256

The tar.gz is deterministic (sorted names, owner 0, the mtime SOURCE_DATE_EPOCH, gzip without a time): the same
commit and images give the same sha256.

  python3 tools/release_bundle.py --version 1.0.0 --repo kairocrafthq/charts-engine \\
    --image engine=ghcr.io/kairocrafthq/charts-engine@sha256:… --image jsworker=… --image backtester=… --image ml=… --out dist
"""
import argparse
import gzip
import hashlib
import io
import os
import re
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ("docker-compose.yml", "Caddyfile", "Caddyfile.lan", "tailscale-serve.json", ".env.example")
NOTICES = ("LICENSE", "THIRD-PARTY-NOTICES.md")   # from the repository's root: the terms go with every copy
IMAGES = ("engine", "jsworker", "backtester", "ml")
IMAGE_LINE = re.compile(r"^(\s*image:\s*)\$\{IMAGE_PREFIX:-[^}]+\}-(engine|jsworker|backtester|ml):\$\{VERSION:-latest\}\s*$", re.M)


def compose(images: dict) -> str:
    s = (ROOT / "deploy" / "docker-compose.yml").read_text()
    seen = set()

    def sub(m):
        seen.add(m.group(2))
        return m.group(1) + images[m.group(2)]
    s = IMAGE_LINE.sub(sub, s)
    if seen != set(IMAGES):
        raise SystemExit(f"docker-compose.yml: image lines not found for {sorted(set(IMAGES) - seen)}")
    return s


def bundle(version: str, images: dict, epoch: int) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as t:
        entries = [("VERSION", (version + "\n").encode())]
        for f in FILES:
            entries.append((f, compose(images).encode() if f == "docker-compose.yml" else (ROOT / "deploy" / f).read_bytes()))
        for f in NOTICES:
            entries.append((f, (ROOT / f).read_bytes()))
        for name, data in sorted(entries):
            ti = tarfile.TarInfo("kairocraft-engine/" + name)
            ti.size, ti.mtime, ti.mode, ti.uid, ti.gid, ti.uname, ti.gname = len(data), epoch, 0o644, 0, 0, "", ""
            t.addfile(ti, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0, filename="") as g:
        g.write(raw.getvalue())
    return out.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--image", action="append", required=True, help="name=reference (engine, jsworker, backtester, ml)")
    ap.add_argument("--out", default="dist")
    a = ap.parse_args()
    images = dict(x.split("=", 1) for x in a.image)
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    name = f"kairocraft-engine-{a.version}.tar.gz"
    data = bundle(a.version, images, epoch)
    (out / name).write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    inst = (ROOT / "deploy" / "install.sh").read_text()
    for k, v in (("@REPO@", a.repo), ("@VERSION@", a.version), ("@BUNDLE_SHA256@", digest)):
        if inst.count(f'"{k}"') != 1:
            raise SystemExit(f"install.sh: placeholder {k} not found once")
        inst = inst.replace(f'"{k}"', f'"{v}"')
    (out / "install.sh").write_text(inst)
    sums = "".join(f"{hashlib.sha256((out / n).read_bytes()).hexdigest()}  {n}\n" for n in (name, "install.sh"))
    (out / "SHA256SUMS").write_text(sums)
    print(sums, end="")


if __name__ == "__main__":
    main()
