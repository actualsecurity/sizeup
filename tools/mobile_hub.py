#!/usr/bin/env python3
"""A LOCAL all-in-one sizeup whose /api/v1 answers the phone app before sign-in exists (docs/mobile-api.md, "How to work
on this"; #558 is the real sign-in).

    python tools/mobile_hub.py                       http://127.0.0.1:8090, its own empty state in state/mobile-dev
    python tools/dev_seed.py --building              in a second shell: invented calls, and a building with a size-up
    curl -H "Authorization: Bearer dev-local" http://127.0.0.1:8090/api/v1/snapshot
    curl -N -H "Authorization: Bearer dev-local" http://127.0.0.1:8090/api/v1/stream

/api/v1 needs the `reads` and `stream` flags, which no config key turns on, a signed-in device, which nothing can be yet,
and for the change log a check of what that device may see and that it is not revoked: all are injected here, from
outside, through the seams web/server.py already has (WebServer's `mobile` and `mobile_resolver`, and the handler's
`v1.changes`). Nothing in sizeup/ knows of this file, so no deployed hub or station can answer this token.

Only ever on this machine: all-in-one, bound to 127.0.0.1, no radios, no camera recording, and a state folder of its own (never
the checkout's usual one). It takes no config file: config.example.toml, with the radios and the recording off."""

from __future__ import annotations

import argparse
import dataclasses
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "dev-local"                       # no secret: it opens invented data on this machine only
EMAIL = "phone@example.org"
DEVICE = "dev-phone"
HOST = "127.0.0.1"


def resolver(headers):
    """The one device there is: the dev token. Anything else is nobody (a 401), as on a real hub."""
    from sizeup.api.v1.principal import Principal
    return Principal(DEVICE, EMAIL) if headers.get("Authorization") == f"Bearer {TOKEN}" else None


def mobile():
    from sizeup.api.v1.switches import Switches
    return Switches(lambda: True, lambda: {"reads": True, "stream": True})


def fake_device_only(server) -> None:
    """The change log fails closed until sign-in says what a device may see and whether it is revoked (changelog.Feed).
    Here there is one made-up device: it sees every reference, and nothing else is valid."""
    feed = server.httpd.RequestHandlerClass.v1.changes
    if feed is None:
        raise SystemExit("no change log on this server: fix this tool")
    feed.visible = lambda principal, change: principal.device == DEVICE
    feed.valid = lambda principal: principal.device == DEVICE


def config_text() -> str:
    """config.example.toml with nothing that reaches a radio or records a camera."""
    text = (ROOT / "config.example.toml").read_text()
    on = "\nauto_assign = true"
    if on not in text:
        raise SystemExit("config.example.toml: no `auto_assign = true` to turn off (a radio could be opened): fix this tool")
    return text.replace(on, "\nauto_assign = false") + "\n[roads]\ndvr = false\n"


def clean_env(state: Path, port: int) -> None:
    """Only this tool's own settings: whatever the shell exports for a real station or hub (adapters, topics, tokens,
    buckets, AWS, a lease) is dropped first, so none of it can reach this process."""
    for k in [k for k in os.environ if k.startswith(("SIZEUP_", "AWS_", "LITESTREAM_"))]:
        del os.environ[k]
    os.environ.update(SIZEUP_STATE_DIR=str(state), SIZEUP_HOST=HOST, SIZEUP_PORT=str(port), SIZEUP_CACHE_S3="off")


def load(state: Path):
    """The config, read from a file beside config.example.toml (its relative paths are resolved from its folder), gone
    once read. No radio channel, dongle or recorder; the P25 captures, which SIZEUP_STATE_DIR does not move and the app
    prunes at start, are this tool's own folder. All-in-one only, whatever the example becomes."""
    from sizeup import app
    fd, path = tempfile.mkstemp(prefix=".mobile-dev-", suffix=".toml", dir=ROOT)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(config_text())
        cfg = app.load(path)
    finally:
        os.unlink(path)
    if cfg.cloud_role:
        raise SystemExit(f"refused: [cloud] role = {cfg.cloud_role!r}: all-in-one only")
    return dataclasses.replace(cfg, channels=(), sdrs=(), sdr_auto=False, sdr_auto_assign=False, p25_systems=(),
                               p25_recorder="", p25_dir=str(state / "p25"))


def local_only(web_server):
    """WebServer, always on the loopback address and with the app's API open to the dev token."""
    def make(host, port, *a, **kw):
        kw.update(mobile=mobile(), mobile_resolver=resolver)
        server = web_server(HOST, port, *a, **kw)
        fake_device_only(server)
        return server
    return make


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--state", default=str(ROOT / "state" / "mobile-dev"), help="its databases (default %(default)s)")
    args = ap.parse_args(argv)
    state = Path(args.state).resolve()
    clean_env(state, args.port)
    sys.path.insert(0, str(ROOT))
    from sizeup import app, outbound
    cfg = load(state)
    app.log(outbound.arm(cfg.cloud_role))
    app.WebServer = local_only(app.WebServer)
    print(f"the app's API: http://{HOST}:{args.port}/api/v1/  (Authorization: Bearer {TOKEN})", flush=True)
    return app.serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
