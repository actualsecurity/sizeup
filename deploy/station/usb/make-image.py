#!/usr/bin/env python3
"""Make the sizeup station USB image: the official Ubuntu Server 24.04 live ISO (pinned, SHA-256 checked) plus our
unattended setup. Linux with xorriso (GitHub builds it: .github/workflows/station-usb.yml). README.md.

    make-image.py --out sizeup-station-usb.iso [--iso FILE] [--cache DIR] [--commit SHA]

The result boots by BIOS and by UEFI (xorriso replays the ISO's own boot setup). It holds no secret.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

UBUNTU = "24.04.5"
ISO_NAME = f"ubuntu-{UBUNTU}-live-server-amd64.iso"
ISO_SHA256 = "97f3d7ffb032c3eb3b23d2c8be9cc76e60c2c1f2c0146ba5ba9fe01cafae0fd8"   # releases.ubuntu.com SHA256SUMS
ISO_URLS = (f"https://releases.ubuntu.com/{UBUNTU}/{ISO_NAME}",
            f"https://old-releases.ubuntu.com/releases/noble/{ISO_NAME}")   # where it goes after the next point release

HERE = Path(__file__).resolve().parent


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def fetch_iso(cache: Path, urls: tuple[str, ...] = ISO_URLS, want: str = ISO_SHA256) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    iso = cache / ISO_NAME
    if iso.is_file() and sha256(iso) == want:
        return iso
    part = cache / (ISO_NAME + ".part")
    errors = []
    for url in urls:
        try:
            print(f"downloading {url}", flush=True)
            with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
        except OSError as e:
            errors.append(f"{url}: {e}")
            continue
        part.replace(iso)
        return iso
    raise SystemExit("could not download the Ubuntu ISO:\n  " + "\n  ".join(errors))


def check_iso(iso: Path, want: str = ISO_SHA256) -> None:
    got = sha256(iso)
    if got != want:
        raise SystemExit(f"{iso}: SHA-256 is {got}, pinned {want}: refusing (not Ubuntu {UBUNTU}'s server ISO)")


def md5sums(old: str, changed: dict[str, Path]) -> str:
    """The ISO's md5sum.txt (checked by the live system at boot) with our files' sums."""
    keep = [ln for ln in old.splitlines() if ln and ln.split(None, 1)[-1].removeprefix("./") not in changed]
    ours = [f"{hashlib.md5(p.read_bytes()).hexdigest()}  ./{name}" for name, p in sorted(changed.items())]
    return "\n".join(keep + ours) + "\n"


def stage(into: Path, commit: str, date: str) -> dict[str, Path]:
    """The files put on the image: {path on the image: file in `into`}."""
    files: dict[str, Path] = {}

    def put(name: str, src: Path | None = None, text: str = "") -> None:
        dst = into / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src is not None:
            shutil.copyfile(src, dst)
        else:
            dst.write_text(text)
        files[name] = dst

    put("nocloud/user-data", HERE / "autoinstall" / "user-data")
    put("nocloud/meta-data", HERE / "autoinstall" / "meta-data")
    put("boot/grub/grub.cfg", HERE / "autoinstall" / "grub.cfg")
    for src in sorted((HERE / "stick").iterdir()):
        if src.is_file():
            put(f"sizeup/{src.name}", src)
    put("sizeup/VERSION", text=f"commit={commit}\ndate={date}\nubuntu={UBUNTU}\n")
    return files


def xorriso_argv(iso: Path, out: Path, files: dict[str, Path]) -> list[str]:
    argv = ["xorriso", "-indev", str(iso), "-outdev", str(out)]
    for name, src in sorted(files.items()):
        argv += ["-map", str(src), "/" + name]
    return argv + ["-boot_image", "any", "replay"]


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", "-c", "safe.directory=*", "-C", str(HERE), *args], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--iso", type=Path, help="an ISO already downloaded (still checked)")
    ap.add_argument("--cache", type=Path, default=Path("/var/tmp/sizeup-usb"), help="where the ISO is downloaded")
    ap.add_argument("--commit", default="", help="the commit these files are from (default: git HEAD)")
    a = ap.parse_args(argv)
    if not shutil.which("xorriso"):
        raise SystemExit("xorriso is missing (apt-get install xorriso)")
    commit = a.commit or git("rev-parse", "HEAD")
    if not commit:
        raise SystemExit("--commit: no git checkout to read it from")
    date = git("show", "-s", "--format=%cI", commit) or "unknown"
    iso = a.iso or fetch_iso(a.cache)
    check_iso(iso)
    with tempfile.TemporaryDirectory(prefix="sizeup-usb-") as tmp:
        t = Path(tmp)
        files = stage(t / "stage", commit, date)
        old = t / "md5sum.old"
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", "/md5sum.txt", str(old)],
                       check=True)
        new = t / "md5sum.txt"
        new.write_text(md5sums(old.read_text(), files))
        a.out.unlink(missing_ok=True)                       # (xorriso would add to an old one)
        env = dict(os.environ)
        epoch = git("show", "-s", "--format=%ct", commit)
        if epoch:
            env["SOURCE_DATE_EPOCH"] = epoch
        subprocess.run(xorriso_argv(iso, a.out, {**files, "md5sum.txt": new}), check=True, env=env)
    print(f"{a.out}: Ubuntu {UBUNTU} + sizeup station setup from commit {commit}")
    print(f"sha256 {sha256(a.out)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
