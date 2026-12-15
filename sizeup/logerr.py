"""What a log line may say about an exception: its type and a status or code, never its message.

An exception's text can quote what it was working on (a transcript, a phrase, an address, a URL), and the log goes to
CloudWatch. kind(e) is "HTTPError 503", "AwsError AccessDeniedException 400", "OSError errno 111", "ValueError".
Never raises (it runs inside handlers)."""

from __future__ import annotations

import re

_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_.]{0,39}")      # an error code such as AccessDeniedException; no spaces, so prose never passes


def kind(e: BaseException | None) -> str:
    try:
        if e is None:
            return "none"
        parts = [type(e).__name__]
        code = getattr(e, "code", None)
        if isinstance(code, str) and _IDENT.fullmatch(code):
            parts.append(code)
        status = getattr(e, "status", None)
        if not (isinstance(status, int) and not isinstance(status, bool)) and isinstance(code, int) \
                and not isinstance(code, bool):
            status = code
        if isinstance(status, int) and not isinstance(status, bool) and status:
            parts.append(str(status))
        err = getattr(e, "errno", None)
        if isinstance(err, int) and not isinstance(err, bool):
            parts.append(f"errno {err}")
        return " ".join(parts)
    except Exception:  # noqa: BLE001 - a log call never raises
        return "error"
