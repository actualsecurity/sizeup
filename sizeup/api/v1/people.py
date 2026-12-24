"""Whether a signed-in person may have a device (#558, docs/mobile-api.md section 3.3 "Per-request check"): are they
on Settings > Users, and active. Cached by the CAD's settings rev, so a deactivation or an email edit takes effect on the
very next request (the rev moves on every write).

No role here: what a person may do is the handler's one check, from Settings (handler.py, rbac.allows).

Read only, on purpose. The console's `settings.standing()` ADDS an operator for an email it has not seen (a first Access
sign-in); a device token must never do that (an admin who edits a person's email would otherwise leave the old email's
devices minting a new dispatcher). So an email that is not on the list is `None`, and the sign-in refuses it.

lookup(email) -> {id, name, active} | None is settings.known_person; rev() is the settings rev. Both are the app's
(sizeup/api/v1/wire.py): this package never imports the CAD."""

from __future__ import annotations

import threading
from typing import Callable, NamedTuple

MAX_CACHED = 2048


class Person(NamedTuple):
    id: int  # the operators row: a device belongs to it, not to the email alone
    email: str
    name: str
    active: bool


class People:
    def __init__(self, lookup: Callable[[str], dict | None], rev: Callable[[], object]):
        self._lookup, self._rev = lookup, rev
        self._seen: object = object()
        self._cache: dict[str, Person | None] = {}
        self._lock = threading.Lock()

    def get(self, email: str) -> Person | None:
        email = (email or "").strip().lower()
        rev = self._rev()
        with self._lock:
            if rev != self._seen or len(self._cache) >= MAX_CACHED:
                self._cache.clear()
                self._seen = rev
            if email in self._cache:
                return self._cache[email]
        row = self._lookup(email)
        person = None
        if row is not None:
            person = Person(int(row["id"]), email, str(row.get("name") or email), bool(row.get("active")))
        with self._lock:
            if rev == self._seen:
                self._cache[email] = person
        return person
