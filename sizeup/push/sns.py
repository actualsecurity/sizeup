"""Amazon SNS mobile push to APNs over the stdlib SigV4 (sizeup/aws.py `sign`: the outbound guard refuses a
hand-started or local hub before anything leaves). The Query API (form POST, XML answers), no boto3.

    Sns(region, endpoint="")                          endpoint: another base URL (tests: a fake on this machine)
    sns.create_endpoint(app_arn, token, user_data)    -> the endpoint's ARN (the same one for the same token)
    sns.set_attributes(endpoint_arn, {...})           Token / Enabled
    sns.delete_endpoint(endpoint_arn)
    sns.publish(endpoint_arn, message, attributes)    message: {"APNS": "<json>"} (MessageStructure=json)
    sns.warm(n)                                       n connections open and waiting: an alert pays for no handshake

Apps.from_env(): the platform applications, from OPTIONAL environment variables (not in this repository):

    SIZEUP_SNS_APNS_SANDBOX_ARN   arn:aws:sns:<region>:<account>:app/APNS_SANDBOX/<name>   debug builds
    SIZEUP_SNS_APNS_ARN           arn:aws:sns:<region>:<account>:app/APNS/<name>           TestFlight / store builds
    SIZEUP_SNS_ENDPOINT           a loopback URL only (a local fake for a demo); never an outside host

A variable that is empty, missing or not an ARN of the right platform leaves that environment off, so a sandbox token
can never go to the production application (and the reverse)."""
from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from typing import Callable

from sizeup import aws, httpkeep

VERSION = "2010-03-31"
ARN = re.compile(r"^arn:aws:sns:(?P<region>[a-z0-9-]{4,20}):\d{12}:app/(?P<platform>APNS_SANDBOX|APNS|GCM)/"
                 r"[\w.-]{1,256}$")
# An idle connection is used for this long at most (measured 2027-01-01: SNS closes one after about 23 s), and no more
# than this many are kept
KEPT_S = 15.0
KEEP = 40
LOCAL = ("127.0.0.1", "::1", "localhost")


class SnsError(aws.AwsError):
    """SNS refused or couldn't be reached. code: SNS's own ("EndpointDisabled", "NotFound") or ours ("OutboundOff",
    "Network")."""


def _local(name: str) -> str:
    return name.rsplit("}", 1)[-1]


def _xml(raw: bytes) -> ET.Element:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        raise SnsError("sns: an answer that isn't XML", "BadAnswer") from None
    for el in root.iter():
        el.tag = _local(el.tag)
    return root


class Sns:
    def __init__(self, region: str, endpoint: str = "", creds: Callable[[], aws.Credentials] = aws.credentials,
                 timeout: float = 5.0):
        """creds: the credentials to sign with, fetched per call (the task role's, cached in sizeup/aws.py): the same
        seam as sizeup/attachments.py and sizeup/audiostore.py."""
        self.region, self.creds, self.timeout = aws.region(region), creds, timeout
        self.endpoint = (endpoint or f"https://sns.{self.region}.amazonaws.com").rstrip("/") + "/"
        self._idle: list[tuple[float, http.client.HTTPConnection]] = []      # (since when, the connection)
        self._idle_lock = threading.Lock()
        u = urllib.parse.urlsplit(self.endpoint)
        self._proxied = bool(urllib.request.getproxies().get(u.scheme)) and not urllib.request.proxy_bypass(u.hostname)

    def _new(self) -> http.client.HTTPConnection:
        u = urllib.parse.urlsplit(self.endpoint)
        if u.scheme == "https":
            return http.client.HTTPSConnection(u.hostname, u.port, timeout=self.timeout, context=httpkeep.context())
        return http.client.HTTPConnection(u.hostname, u.port, timeout=self.timeout)

    def _open(self, conn: http.client.HTTPConnection) -> bool:
        """Has SNS left this idle connection open? (Nothing is asked yet, so anything but silence says no.)"""
        try:
            conn.sock.settimeout(0)
            conn.sock.recv(1)
        except (ssl.SSLWantReadError, BlockingIOError):
            conn.sock.settimeout(self.timeout)
            return True
        except (OSError, AttributeError):
            pass
        return False

    def _take(self) -> http.client.HTTPConnection | None:
        """An idle connection SNS has not closed; None: there is none."""
        while True:
            with self._idle_lock:
                if not self._idle:
                    return None
                at, conn = self._idle.pop()
            if time.monotonic() - at < KEPT_S and self._open(conn):
                return conn
            conn.close()

    def _give(self, conn: http.client.HTTPConnection) -> None:
        with self._idle_lock:
            if len(self._idle) < KEEP:
                self._idle.append((time.monotonic(), conn))
                return
        conn.close()

    def warm(self, n: int, every_s: float) -> None:
        """Called every every_s: n connections stay open, each replaced before it is too old to use. Asks SNS nothing."""
        aws._outbound("sns", self.endpoint)
        if self._proxied:
            return
        with self._idle_lock:
            old = [x for x in self._idle if time.monotonic() - x[0] >= KEPT_S - every_s]
            missing = n - len(self._idle) + len(old)
        for _ in range(missing):                       # (the new ones first: there is always one to take)
            conn = self._new()
            conn.connect()
            self._give(conn)
        with self._idle_lock:
            old = [x for x in old if x in self._idle]
            self._idle = [x for x in self._idle if x not in old]
        for _, conn in old:
            conn.close()

    def _ask(self, data: bytes, headers: dict) -> tuple[int, bytes]:
        """One request, one answer. A kept connection that breaks while the request is being written: SNS can't have all
        of it, so it goes again on a new one. Once it is written, no answer may mean it was taken: never again here (the
        caller decides, and knows about the sound)."""
        if self._proxied:                              # (as ever: a connection of its own, by urllib)
            try:
                with urllib.request.urlopen(urllib.request.Request(self.endpoint, data, headers, method="POST"),
                                            timeout=self.timeout) as r:
                    return r.status, r.read(1 << 20)
            except urllib.error.HTTPError as e:
                return e.code, e.read(8192)
        path, conn = urllib.parse.urlsplit(self.endpoint).path, self._take()
        if conn is not None:
            try:
                conn.request("POST", path, data, headers)
            except (ConnectionError, ssl.SSLError):
                conn.close()
                conn = None
            except BaseException:
                conn.close()
                raise
        try:
            if conn is None:
                conn = self._new()
                conn.request("POST", path, data, headers)
            r = conn.getresponse()
            raw = r.read(1 << 20)
        except BaseException:
            if conn is not None:
                conn.close()
            raise
        if r.will_close or not r.isclosed():
            conn.close()
        else:
            self._give(conn)
        return r.status, raw

    def _call(self, action: str, params: dict) -> ET.Element:
        form = {"Action": action, "Version": VERSION, **params}
        data = urllib.parse.urlencode(sorted(form.items())).encode()
        try:
            c = self.creds()
            hdrs = aws.sign("POST", self.endpoint, {"Content-Type": "application/x-www-form-urlencoded; charset=utf-8"},
                            data, c, self.region, "sns")
        except aws.AwsError as e:                       # OutboundOff, NoCredentials: nothing was sent
            raise SnsError(str(e), e.code, e.status) from None
        try:
            status, raw = self._ask(data, {k: v for k, v in hdrs.items() if k != "Host"})
        except (OSError, http.client.HTTPException) as e:      # (IncompleteRead is not an OSError)
            raise SnsError(f"sns: {type(e).__name__}", "Network") from None
        if status >= 300:
            if status == 403 and self.creds is aws.credentials:
                aws.forget_credentials()
            code, msg = "", ""
            try:
                err = _xml(raw).find(".//Error")
                code, msg = (err.findtext("Code") or ""), (err.findtext("Message") or "")
            except (SnsError, AttributeError):
                pass
            raise SnsError(f"{code or 'HTTP ' + str(status)}: {msg}"[:300], code or f"HTTP {status}", status)
        return _xml(raw)

    def create_endpoint(self, app_arn: str, token: str, user_data: str = "") -> str:
        p = {"PlatformApplicationArn": app_arn, "Token": token}
        if user_data:
            p["CustomUserData"] = user_data[:2048]
        arn = self._call("CreatePlatformEndpoint", p).findtext(".//EndpointArn") or ""
        if not arn:
            raise SnsError("sns: no endpoint in the answer", "BadAnswer")
        return arn

    def set_attributes(self, endpoint_arn: str, attrs: dict[str, str]) -> None:
        p = {"EndpointArn": endpoint_arn}
        for i, (k, v) in enumerate(sorted(attrs.items()), 1):
            p[f"Attributes.entry.{i}.key"], p[f"Attributes.entry.{i}.value"] = k, v
        self._call("SetEndpointAttributes", p)

    def delete_endpoint(self, endpoint_arn: str) -> None:
        self._call("DeleteEndpoint", {"EndpointArn": endpoint_arn})

    def publish(self, endpoint_arn: str, message: dict[str, str], attributes: dict[str, str] | None = None) -> str:
        """One Publish to one endpoint. message: platform key -> its JSON string (MessageStructure=json needs a
        "default" too: the title). attributes: SNS message attributes (String), e.g. AWS.SNS.MOBILE.APNS.PRIORITY."""
        p = {"TargetArn": endpoint_arn, "MessageStructure": "json",
             "Message": json.dumps(message, separators=(",", ":"))}
        for i, (k, v) in enumerate(sorted((attributes or {}).items()), 1):
            p[f"MessageAttributes.entry.{i}.Name"] = k
            p[f"MessageAttributes.entry.{i}.Value.DataType"] = "String"
            p[f"MessageAttributes.entry.{i}.Value.StringValue"] = str(v)
        return self._call("Publish", p).findtext(".//MessageId") or ""


@dataclass(frozen=True)
class Apps:
    """The two APNs platform applications this hub knows: app(environment) -> its ARN, or "" (push off for it)."""
    apns_sandbox: str = ""
    apns: str = ""
    endpoint: str = ""

    @classmethod
    def from_env(cls, env=None) -> "Apps":
        env = os.environ if env is None else env

        def arn(name: str, platform: str) -> str:
            v = str(env.get(name, "")).strip()
            m = ARN.match(v)
            return v if m and m.group("platform") == platform else ""     # a wrong-platform ARN leaves it off
        endpoint = str(env.get("SIZEUP_SNS_ENDPOINT", "")).strip()
        if endpoint and (urllib.parse.urlsplit(endpoint).hostname or "") not in LOCAL:
            endpoint = ""
        return cls(arn("SIZEUP_SNS_APNS_SANDBOX_ARN", "APNS_SANDBOX"), arn("SIZEUP_SNS_APNS_ARN", "APNS"), endpoint)

    def app(self, environment: str) -> str:
        return {"sandbox": self.apns_sandbox, "production": self.apns}.get(environment, "")

    def configured(self) -> bool:
        return bool(self.apns_sandbox or self.apns)

    def region(self) -> str:
        a = self.apns or self.apns_sandbox
        return a.split(":")[3] if a else ""


def transient(e: "SnsError") -> bool:
    """Worth one more try: no answer (the network) or an SNS 5xx; never a 4xx, a disabled endpoint or the guard."""
    return e.code == "Network" or e.status >= 500
