"""A call's site documents for the app (#1256, docs/mobile-api.md section 5.2): the list the size-up carries, a
document's file and one page of it as a small JPEG. Who may see one is the console's rule (sizeup/cad/preplan_docs.py):
anyone signed in, an admin-only one only admins; to anyone else it does not exist.

Downloads go as recordings do (audio.py): no v1 request slot while the bytes are sent, the file in an unnamed temporary
file, a cap of their own apart from the recordings', cut off when the phone's sign-in ends or the document is no longer theirs to see. A page is
drawn when asked, in docfiles' confined child, one at a time (anyone else is told to ask again, at once), and kept in memory (CACHE_BYTES at most) so that a tone-out
draws it once. Nothing is written to the CAD's records or the store; opening a document is one line in the person's
activity (LOG_OPENS)."""
from __future__ import annotations

import io
import re
import tempfile
import threading
import time
from collections import OrderedDict

from sizeup import docfiles

from . import paging
from .audio import Download
from .errors import error
from .paging import BadRequest

SIZES = {"screen": 2048, "thumb": 320}         # the longer side, at most
CACHE_BYTES = 32 * 1024 * 1024                 # drawn pages held in memory, all together
FAILED_S = 60.0                                # a page that could not be drawn is not tried again for this long
CACHE = "private, no-store"                    # the app keeps nothing past the call
LOG_OPENS = True                               # opening a document is a line in the person's activity: this one line decides
OPENED_AGAIN_S = 600.0                         # ... once for a document and a phone in this long, however many pages
DIFFERENT_A_DAY = 200                          # documents one person may open in 24 h with no call (opening one again doesn't
#                                                count; an open call's documents and thumbnails never do)
OPEN = ("queued", "pending", "active")        # a call's statuses while it is open
DAY_S = 86400.0
ON_CALL_S = 5.0                                # an open call's document, once seen, is not looked for again this long


class Pages:
    """One per Reads: the drawn pages, least recently used out first. The key holds the file's hash, so it never serves
    another file's picture; who may see the document is checked on every request, before this."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.drawing = threading.Lock()                       # one page at a time (the hub has one CPU)
        self._lock = threading.Lock()
        self._kept: OrderedDict[tuple, bytes] = OrderedDict()
        self._failed: dict[tuple, float] = {}
        self._opened: dict[tuple, float] = {}
        self._day: dict[str, dict[int, float]] = {}            # person: document: first opened
        self._on_call: dict[tuple, float] = {}                 # (document, role) an open call listed: when
        self._bytes = 0

    def first_open(self, key: tuple) -> bool:
        with self._lock:
            now = self.clock()
            if now - self._opened.get(key, -OPENED_AGAIN_S) < OPENED_AGAIN_S:
                return False
            if len(self._opened) >= 1000:
                self._opened.clear()
            self._opened[key] = now
            return True

    def on_open_call(self, cad, doc: int, may: str, log) -> bool:
        """_on_open_call, a yes remembered for ON_CALL_S: every page and Range request asks. A no is looked up again, so a
        new call's documents are never refused from memory. Only for the day's limit: who may see one is never cached."""
        now = self.clock()
        with self._lock:
            if now - self._on_call.get((doc, may), -ON_CALL_S) < ON_CALL_S:
                return True
        if not _on_open_call(cad, doc, may, log):
            return False
        with self._lock:
            if len(self._on_call) >= 1000:
                self._on_call.clear()
            self._on_call[(doc, may)] = now
        return True

    def within_day(self, person: str, doc: int, on_call) -> int:
        """0: this person may open this document (and it is counted, unless on_call() says an open call lists it). Else the
        seconds until one falls out of the day."""
        with self._lock:
            now = self.clock()
            seen = self._day.setdefault(person, {})
            for old in [d for d, at in seen.items() if now - at >= DAY_S]:
                del seen[old]
            if doc in seen:
                return 0
        if on_call():                                   # (asked outside the lock: it reads the CAD)
            return 0
        with self._lock:
            if doc not in seen:
                if len(seen) >= DIFFERENT_A_DAY:
                    return max(1, int(min(seen.values()) + DAY_S - now))
                seen[doc] = now
            return 0

    def get(self, key: tuple) -> bytes | None:
        with self._lock:
            jpeg = self._kept.get(key)
            if jpeg is not None:
                self._kept.move_to_end(key)
            return jpeg

    def put(self, key: tuple, jpeg: bytes) -> None:
        with self._lock:
            if key in self._kept or len(jpeg) > CACHE_BYTES:
                return
            self._kept[key] = jpeg
            self._bytes += len(jpeg)
            while self._bytes > CACHE_BYTES:
                self._bytes -= len(self._kept.popitem(last=False)[1])

    def failed(self, key: tuple) -> bool:
        with self._lock:
            return self.clock() - self._failed.get(key, -FAILED_S) < FAILED_S

    def fail(self, key: tuple) -> None:
        with self._lock:
            if len(self._failed) >= 1000:
                self._failed.clear()
            self._failed[key] = self.clock()


def drawable(mime: str) -> bool:
    """This hub can make a page picture of such a file (the hub image has the libraries)."""
    return docfiles.can_plan_images() and (mime != "application/pdf" or docfiles.can_render())


def _missing():
    return error(404, "not_found", "no such document")


def _on_open_call(cad, doc: int, may: str, log) -> bool:
    """Whether a call that is open now lists this document: those are never refused at a fire, nor counted. A call whose
    documents can't be read says nothing about the others."""
    try:
        calls = cad.store.q("SELECT bldg_key, lat, lon FROM incidents WHERE status IN (?, ?, ?)", OPEN)
    except Exception as e:  # noqa: BLE001 - not known at all: the document is given, not counted
        log(f"api v1: open calls not read ({type(e).__name__})")
        return True
    for inc in calls:
        try:
            if any(d["id"] == doc for d in cad.preplan_docs.for_incident(inc, may)):
                return True
        except Exception as e:  # noqa: BLE001 - this call's only
            log(f"api v1: an open call's documents not read ({type(e).__name__})")
    return False


def _busy(why: str):
    return error(503, "busy", why, 2)


def _enough(wait: int):
    return error(429, "rate_limited", f"{DIFFERENT_A_DAY} different documents in a day: try again later", wait)


def _unavailable():
    return error(503, "unavailable", "the document can't be read now: try again", 5)


def _row(cad, raw_id: str, may: str) -> dict | None:
    """The active document this person may see, else None."""
    if not re.fullmatch(r"[0-9]{1,9}", raw_id):
        return None
    return cad.preplan_docs.row(int(raw_id), may)


def _read(cad, row: dict, into, limits) -> tuple | None:
    """The stored file's pieces into a file object, holding one of documents' own store-read slots; the error to
    answer, else None."""
    if not limits.open_document_read():
        return _busy("documents are slow to read just now: try again")
    try:
        opened = cad.preplan_docs.original(row)
        try:
            n = 0
            for piece in opened.pieces():
                into.write(piece)
                n += len(piece)
        finally:
            opened.close()
        if n != opened.length:                       # cut short in the store: never sent as a whole file
            return _unavailable()
    except OSError:                                  # DocStoreError too
        return _unavailable()
    finally:
        limits.close_document_read()
    return None


def _opened(cad, pages: Pages, row: dict, principal, log) -> None:
    """The person opened a document: its number, never its title. Never in the way of the document."""
    if not LOG_OPENS or not pages.first_open((principal.device, row["id"])):
        return
    try:
        cad.activity.record(principal.email, "opened", "GET /api/v1/documents", f"Opened site document #{row['id']} in the app",
                            logged=f"app: opened site document #{row['id']}", log_who="-")
    except Exception as e:  # noqa: BLE001
        log(f"api v1: document activity not recorded ({type(e).__name__})")


def _still(cad, row: dict, principal, may, alive):
    """Asked while a body is being sent: still signed in, and the document still theirs to see."""
    return lambda: alive() and cad.preplan_docs.row(row["id"], may(principal)) is not None


def _headers(etag: str, name: str) -> dict:
    return {"ETag": etag, "Cache-Control": CACHE, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'inline; filename="{name}"'}          # the document's number, never its title


def _part(headers, etag: str, size: int, h: dict) -> tuple[int, int, int] | None:
    """(status, first, last) for this request's Range; None: past the end (416). h gets Content-Range."""
    rng = (headers.get("Range") or "").strip().replace(" ", "")
    if rng and (headers.get("If-Range") or etag) == etag:
        from sizeup.web.server import byte_range           # the console's own reading of RFC 9110
        part = byte_range(rng, size)
        if part == ():
            h["Content-Range"] = f"bytes */{size}"
            return None
        if part is not None:
            h["Content-Range"] = f"bytes {part[0]}-{part[1]}/{size}"
            return 206, *part
    return 200, 0, size - 1


def file(cad, pages: Pages, raw_id: str, principal, may, headers, limits, alive, log) -> tuple:
    row = _row(cad, raw_id, may(principal))
    if row is None:
        return _missing()
    if cad.preplan_docs.store is None:
        return _unavailable()
    etag = f'"{row["sha256"][:32]}"'
    h = _headers(etag, f"site-doc-{row['id']}.{docfiles.MIMES[row['mime']]}")
    if paging.matches(headers, etag.strip('"')):
        return 304, b"", row["mime"], h
    if wait := pages.within_day(principal.email.lower(), row["id"],
                                lambda: pages.on_open_call(cad, row["id"], may(principal), log)):
        return _enough(wait)
    if not limits.open_document(principal.device):
        return _busy("too many downloads at once: try again")
    release = lambda: limits.close_document(principal.device)
    spool = None
    try:
        spool = tempfile.TemporaryFile()
        if refused := _read(cad, row, spool, limits):
            return refused
        size = spool.tell()
        part = _part(headers, etag, size, h)
        if part is None:
            return 416, b"", row["mime"], h
        status, first, last = part
        _opened(cad, pages, row, principal, log)
        body = Download(spool, b"", 0, False, b"", size, first, last, release, _still(cad, row, principal, may, alive))
        spool = release = None                                  # the body's from here
        return status, body, row["mime"], h
    finally:
        if spool is not None:
            spool.close()
        if release is not None:
            release()


def _draw(cad, pages: Pages, row: dict, key: tuple, number: int, max_px: int, limits) -> tuple[bytes | None, tuple | None]:
    """(the page's JPEG, None) or (None, the error to answer)."""
    no_preview = error(422, "no_preview", "this document can't be drawn: open the file")
    if pages.failed(key):
        return None, no_preview
    if not pages.drawing.acquire(blocking=False):              # no waiting: a waiter would hold a request slot
        return None, _busy("another page is being drawn: try again")
    try:
        if jpeg := pages.get(key):                              # drawn while this one waited
            return jpeg, None
        data = io.BytesIO()
        if refused := _read(cad, row, data, limits):
            return None, refused
        try:
            jpeg = docfiles.page_image(data.getvalue(), row["mime"], number, max_px)
        except docfiles.Busy:
            return None, _busy("the hub is reading another file: try again")
        except docfiles.Refused:
            pages.fail(key)
            return None, no_preview
        pages.put(key, jpeg)
        return jpeg, None
    finally:
        pages.drawing.release()


def page(cad, pages: Pages, raw_id: str, raw_page: str, query: dict, principal, may, headers, limits, alive,
         log) -> tuple:
    size = paging.one(query, "size") or "screen"
    if size not in SIZES:
        raise BadRequest("bad_request", "size: screen or thumb")
    row = _row(cad, raw_id, may(principal))
    if row is None or not re.fullmatch(r"[1-9][0-9]{0,3}", raw_page) or int(raw_page) > (row["pages"] or 1):
        return _missing()
    if cad.preplan_docs.store is None:
        return _unavailable()
    if not drawable(row["mime"]):
        return error(422, "no_preview", "this document can't be drawn: open the file")
    number = int(raw_page)
    etag = f'"{row["sha256"][:24]}-{number}-{size}"'
    h = _headers(etag, f"site-doc-{row['id']}-{number}.jpg")
    if paging.matches(headers, etag.strip('"')):
        return 304, b"", "image/jpeg", h
    if size == "screen" and (wait := pages.within_day(principal.email.lower(), row["id"],
                                                      lambda: pages.on_open_call(cad, row["id"], may(principal), log))):
        return _enough(wait)
    if not limits.open_document(principal.device):
        return _busy("too many downloads at once: try again")
    release = lambda: limits.close_document(principal.device)
    try:
        key = (row["sha256"], number, size)
        jpeg = pages.get(key)
        if jpeg is None:
            jpeg, refused = _draw(cad, pages, row, key, number, SIZES[size], limits)
            if refused:
                return refused
        part = _part(headers, etag, len(jpeg), h)
        if part is None:
            return 416, b"", "image/jpeg", h
        status, first, last = part
        if size == "screen":
            _opened(cad, pages, row, principal, log)
        body = Download(io.BytesIO(jpeg), b"", 0, False, b"", len(jpeg), first, last, release,
                        _still(cad, row, principal, may, alive))
        release = None
        return status, body, "image/jpeg", h
    finally:
        if release is not None:
            release()
