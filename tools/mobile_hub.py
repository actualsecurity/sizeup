#!/usr/bin/env python3
"""A LOCAL all-in-one sizeup whose /api/v1 answers the phone app (docs/mobile-api.md, "How to work on this"), with a
made-up token and with the real sign-in (#558) as a made-up person.

    python tools/mobile_hub.py                       http://127.0.0.1:8090, its own empty state in state/mobile-dev
    python tools/dev_seed.py --building              in a second shell: invented calls, and a building with a size-up
    curl -H "Authorization: Bearer dev-local" http://127.0.0.1:8090/api/v1/snapshot
    curl -N -H "Authorization: Bearer dev-local" http://127.0.0.1:8090/api/v1/stream

The sign-in (#558) is the real one: /auth/v1/authorize, /auth/v1/token and /auth/v1/revoke, client `sizeup-ios`, redirect
`org.example.sizeup:/callback` (or --redirect yours). Only Cloudflare Access is stood in for: every authorize is the
made-up person phone@example.org. Its token key is made on first start and kept in the state folder.

The `reads`, `stream` and `documents` flags, the dev token and the stand-in for Access are injected here, from
outside, through the seams web/server.py already has (WebServer's `mobile`, `mobile_resolver` and `mobile_auth`), and the change log's two checks are widened on the handler's `v1.changes` for the
dev token.
Nothing in sizeup/ knows of this file, so no deployed hub or station can answer this token.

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
CLIENT, REDIRECT = "sizeup-ios", "org.example.sizeup:/callback"


def resolver(headers):
    """The one device there is: the dev token. Anything else is nobody (a 401), as on a real hub."""
    from sizeup.api.v1.principal import Principal
    return Principal(DEVICE, EMAIL) if headers.get("Authorization") == f"Bearer {TOKEN}" else None


def mobile():
    from sizeup.api.v1.switches import Switches
    return Switches(lambda: True, lambda: {"reads": True, "auth": True, "stream": True, "around": True,
                                            "lookup": True, "documents": True})


def fake_device_too(server) -> None:
    """The change log asks sign-in what a device may see and whether it is still signed in. The dev token's device was
    never signed in: here it sees every reference and stays valid. Every other device is asked of the sign-in (with no
    state folder there is none: nothing else is valid)."""
    feed = server.httpd.RequestHandlerClass.v1.changes
    if feed is None:
        raise SystemExit("no change log on this server: fix this tool")
    visible, valid = feed.visible, feed.valid
    feed.visible = lambda p, change: p.device == DEVICE or bool(visible and visible(p, change))
    feed.valid = lambda p: p.device == DEVICE or bool(valid and valid(p))


class MadeUpAccess:
    """Cloudflare Access's stand-in: whoever asks to authorize is the made-up person."""

    def identify(self, headers):
        from sizeup.cloud.access import Identity
        return Identity(email=EMAIL, session="dev")


def sign_in(cad, state: Path, switches, redirects=(REDIRECT,)):
    """The real sign-in service over this tool's own files: the made-up person is put on Settings > Users (as their
    first visit to a console would), a token key is made once and kept."""
    from types import SimpleNamespace

    from sizeup.api.v1.tokens import ENV, opaque
    from sizeup.api.v1.wire import make_auth
    from sizeup.cloud.hubstore import MonitorDb

    state.mkdir(parents=True, exist_ok=True)
    key = state / "mobile-dev.key"
    if not key.exists():
        key.touch(mode=0o600)
        key.write_text("dev:" + opaque())
    cad.settings.person(EMAIL)
    cfg = SimpleNamespace(cloud_role="hub", mobile_clients=((CLIENT, "ios", tuple(redirects)),),
                          mobile_apple_team_id="", mobile_apple_bundle_ids=(), mobile_android_package="",
                          mobile_android_sha256=())
    app = SimpleNamespace(cad=cad, mdb=MonitorDb(state / "mobile-hub.sqlite"))
    # a custom-scheme redirect is for this loopback tool alone: a deployed hub takes https app links
    return make_auth(cfg, app, MadeUpAccess(), switches, env={ENV: key.read_text()}, allow_schemes=True)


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


def local_only(web_server, state: Path | None = None, redirects=(REDIRECT,)):
    """WebServer, always on the loopback address and with the app's API open to the dev token; with a state folder, the
    sign-in too."""
    def make(host, port, *a, **kw):
        switches = mobile()
        kw.update(mobile=switches, mobile_resolver=resolver)
        if state is not None and kw.get("cad") is not None:
            svc = sign_in(kw["cad"].cad, state, switches, redirects)
            kw.update(mobile_auth=svc, mobile_resolver=lambda h: resolver(h) or svc.resolve(h))
        server = web_server(HOST, port, *a, **kw)
        fake_device_too(server)
        return server
    return make


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--state", default=str(ROOT / "state" / "mobile-dev"), help="its databases (default %(default)s)")
    ap.add_argument("--redirect", action="append", help=f"the app's return address (default {REDIRECT})")
    args = ap.parse_args(argv)
    state = Path(args.state).resolve()
    clean_env(state, args.port)
    sys.path.insert(0, str(ROOT))
    from sizeup import app, outbound
    cfg = load(state)
    app.log(outbound.arm(cfg.cloud_role))
    app.WebServer = local_only(app.WebServer, state, args.redirect or (REDIRECT,))
    print(f"the app's API: http://{HOST}:{args.port}/api/v1/  (Authorization: Bearer {TOKEN})", flush=True)
    return app.serve(cfg)


if __name__ == "__main__":
    sys.exit(main())
