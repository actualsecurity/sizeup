#!/usr/bin/env python3
"""A LOCAL all-in-one sizeup whose /api/v1 answers the phone app before sign-in exists (docs/mobile-api.md, "How to work
on this"; #558 is the real sign-in).

    python tools/mobile_hub.py                       http://127.0.0.1:8090, its own empty state in state/mobile-dev
    python tools/dev_seed.py --building              in a second shell: invented calls, and a building with a size-up
    curl -H "Authorization: Bearer dev-local" http://127.0.0.1:8090/api/v1/snapshot

/api/v1 needs the `reads` flag, which no config key turns on, and a signed-in device, which nothing can be yet: both are
injected here, from outside, through the seams web/server.py already has (WebServer's `mobile` and `mobile_resolver`).
Nothing in sizeup/ knows of this file, so no deployed hub or station can answer this token.

Only ever on this machine: all-in-one, bound to 127.0.0.1, no radios, no camera recording, and a state folder of its own (never
the checkout's usual one). It takes no config file: config.example.toml, with the radios and the recording off."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "dev-local"                       # no secret: it opens invented data on this machine only
EMAIL = "phone@example.org"
HOST = "127.0.0.1"


def resolver(headers):
    """The one device there is: the dev token. Anything else is nobody (a 401), as on a real hub."""
    from sizeup.api.v1.principal import Principal
    return Principal("dev-phone", EMAIL) if headers.get("Authorization") == f"Bearer {TOKEN}" else None


def mobile():
    from sizeup.api.v1.switches import Switches
    return Switches(lambda: True, lambda: {"reads": True})


def config_text() -> str:
    """config.example.toml with nothing that reaches a radio or records a camera."""
    text = (ROOT / "config.example.toml").read_text()
    on = "\nauto_assign = true"
    if on not in text:
        raise SystemExit("config.example.toml: no `auto_assign = true` to turn off (a radio could be opened): fix this tool")
    return text.replace(on, "\nauto_assign = false") + "\n[roads]\ndvr = false\n"


def load():
    """The config, read from a file beside config.example.toml (its relative paths are resolved from its folder), gone
    once read. All-in-one only, whatever the example becomes."""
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
    return cfg


def local_only(web_server):
    """WebServer, always on the loopback address and with the app's API open to the dev token."""
    def make(host, port, *a, **kw):
        kw.update(mobile=mobile(), mobile_resolver=resolver)
        return web_server(HOST, port, *a, **kw)
    return make


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--state", default=str(ROOT / "state" / "mobile-dev"), help="its databases (default %(default)s)")
    args = ap.parse_args(argv)
    os.environ.update(SIZEUP_STATE_DIR=str(Path(args.state).resolve()), SIZEUP_HOST=HOST, SIZEUP_PORT=str(args.port),
                      SIZEUP_CACHE_S3="off")
    sys.path.insert(0, str(ROOT))
    from sizeup import app, outbound
    cfg = load()
    app.log(outbound.arm(cfg.cloud_role))
    app.WebServer = local_only(app.WebServer)
    print(f"the app's API: http://{HOST}:{args.port}/api/v1/  (Authorization: Bearer {TOKEN})", flush=True)
    return app.serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
