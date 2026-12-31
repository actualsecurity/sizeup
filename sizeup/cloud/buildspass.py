"""A station's pass for the storage of the finished NixOS builds (GET /api/station/builds, #1571). The storage is private.
No station keeps a key for it: with its own token it asks the hub, and gets Amazon's temporary credentials of a role that
may only read that storage. They end by themselves after an hour, and a revoked station gets no new ones.

SIZEUP_STATION_BUILDS_ROLE names the role (sizeup-aws step 43 makes it); without it the hub has no pass to give."""

from __future__ import annotations

import os
import threading
import time

LASTS_S = 3600              # the most Amazon gives a role that is itself using one
AGAIN_S = 3000              # an earlier one is handed out again while it has this long left
FAILED_S = 30               # Amazon didn't answer: not asked again for this long (nobody waits behind the one asking)


class BuildsPass:
    def __init__(self, role: str | None = None, sts=None, clock=time.time):
        self.role = os.environ.get("SIZEUP_STATION_BUILDS_ROLE", "").strip() if role is None else role
        self._sts, self.clock = sts, clock
        self._lock = threading.Lock()
        self._given: dict[str, dict] = {}
        self._account, self._failed = "", -1e18

    def give(self, sid: str) -> dict | None:
        """{key, secret, token, until} for station sid; None when this hub has none to give. Raises when Amazon doesn't
        answer. (Amazon's log names the station.)"""
        if not self.role:
            return None
        with self._lock:
            had = self._given.get(sid)
            if had and had["until"] - self.clock() > AGAIN_S:
                return had
            if 0 <= self.clock() - self._failed < FAILED_S:
                raise RuntimeError("Amazon didn't answer a moment ago")
            self._failed = self.clock()                      # (until it has)
            if self._sts is None:
                import boto3
                from botocore.config import Config
                self._sts = boto3.client("sts", config=Config(connect_timeout=2, read_timeout=4, retries={"max_attempts": 2}))
            self._account = account = self._account or self._sts.get_caller_identity()["Account"]
            c = self._sts.assume_role(RoleArn=f"arn:aws:iam::{account}:role/{self.role}", RoleSessionName=f"station-{sid}"[:64],
                                      DurationSeconds=LASTS_S)["Credentials"]
            out = {"key": c["AccessKeyId"], "secret": c["SecretAccessKey"], "token": c["SessionToken"],
                   "until": round(c["Expiration"].timestamp())}
            self._given[sid], self._failed = out, -1e18
            return out
