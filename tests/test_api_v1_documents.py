"""A call's site documents for the app (#1256, sizeup/api/v1/documents.py): the size-up's list, the file and a page
picture, by role. Everything is invented."""
from __future__ import annotations

import io
import json
import struct
import subprocess
import time

import pytest

from sizeup import docfiles, docstore
from sizeup.api.v1 import documents
from sizeup.api.v1.limits import (DOCUMENT_READS, DOCUMENTS, DOCUMENTS_PER_DEVICE, DOWNLOADS, DOWNLOADS_PER_DEVICE, STORE_READS,
                                    Limits)
from tests.test_api_v1_reads import conforms, get, hdr, seed, v1_for
from tests.test_preplan_docs import pdf, png

FILE = "/api/v1/documents/{id}/file"
PAGE = "/api/v1/documents/{id}/pages/{page}"
SIZE_UP = "/api/v1/incidents/{id}/size-up"


@pytest.fixture
def cad(tmp_path):
    """The first call's building with a two-page sheet, a photo and an admin-only sheet."""
    pytest.importorskip("pypdf"), pytest.importorskip("pypdfium2"), pytest.importorskip("PIL.Image")
    c, ids = seed(tmp_path, calls=2)
    c.ids = ids
    c.preplan_docs.store = docstore.FsDocStore(tmp_path / "docs")

    def up(kind, title, data, **kw):
        return str(c.preplan_docs.upload({"kind": kind, "title": title, "incident_id": ids[0], **kw}, data)["doc"]["id"])
    c.sheet = up("preplan", "Example sheet", pdf(pages=2))
    c.photo = up("photo", "Example photo", png(3000, 1500))
    c.secret = up("contacts", "Example contacts", png(), admin_only=True, _may="admin")
    return c


def v1(cad, **flags):
    return v1_for(cad, documents=True, **flags)


def fetch(api, path, who="val", query="", **h):
    """(status, the body's bytes, headers): a streamed body is read and closed, as the server does."""
    status, body, _, headers = api.respond("GET", path, query, {**(hdr(who) if who else {}), **h})
    if isinstance(body, bytes):
        return status, body, headers
    try:
        return status, b"".join(body), headers
    finally:
        body.close()


def listed(api, cad, who):
    status, body, headers = get(api, SIZE_UP.format(id=cad.ids[0]), who=who)
    assert status == 200
    conforms(body, "GET", SIZE_UP)
    return body, headers


def test_the_list_is_the_consoles_for_each_role(cad):
    api = v1(cad)
    seen, _ = listed(api, cad, "val")
    assert [d["id"] for d in seen["documents"]] == [cad.sheet, cad.photo]
    sheet, photo = seen["documents"]
    assert (sheet["pages"], sheet["content_type"], sheet["page_images"], sheet["admin_only"]) == \
        (2, "application/pdf", True, False)
    assert (photo["pages"], photo["plan_page"], photo["title"]) == (1, None, "Example photo")
    admin, _ = listed(api, cad, "casey")
    assert [d["id"] for d in admin["documents"]] == [cad.sheet, cad.secret, cad.photo]
    assert admin["rev"] != seen["rev"]
    assert "created_by" not in json.dumps(admin) and "Example contacts" not in json.dumps(seen)


def test_with_the_flag_off_there_is_no_list_and_no_path(cad):
    api = v1_for(cad)
    body, _ = listed(api, cad, "val")
    assert "documents" not in body
    for path in (FILE.format(id=cad.sheet), PAGE.format(id=cad.sheet, page=1)):
        assert fetch(api, path)[0] == 404


def test_no_storage_is_not_known_and_a_fault_is_failed(cad, monkeypatch):
    api = v1(cad)
    monkeypatch.setattr(cad.preplan_docs, "for_incident", lambda *a: 1 / 0)
    body, _ = listed(api, cad, "val")
    assert body["documents"] is None and "documents" in body["failed"]
    cad.preplan_docs.store = None
    body, _ = listed(api, cad, "val")
    assert body["documents"] is None and "documents" not in body["failed"]
    assert fetch(api, FILE.format(id=cad.sheet))[0] == 503


def test_the_file_resumes_and_is_never_kept(cad):
    api = v1(cad)
    status, whole, h = fetch(api, FILE.format(id=cad.sheet))
    assert status == 200 and whole.startswith(b"%PDF-") and h["Cache-Control"] == "private, no-store"
    assert h["Content-Disposition"] == f'inline; filename="site-doc-{cad.sheet}.pdf"'
    status, rest, h2 = fetch(api, FILE.format(id=cad.sheet), Range="bytes=100-", **{"If-Range": h["ETag"]})
    assert status == 206 and whole[:100] + rest == whole and h2["Content-Range"] == f"bytes 100-{len(whole) - 1}/{len(whole)}"
    assert fetch(api, FILE.format(id=cad.sheet), Range=f"bytes={len(whole)}-")[0] == 416
    assert fetch(api, FILE.format(id=cad.sheet), **{"If-None-Match": h["ETag"]})[0] == 304
    assert api.limits.documents() == 0


def test_an_admin_only_or_deleted_document_does_not_exist(cad):
    api = v1(cad)
    for path in (FILE.format(id=cad.secret), PAGE.format(id=cad.secret, page=1)):
        assert fetch(api, path, "val")[0] == 404 and fetch(api, path, "jordan")[0] == 404
        assert fetch(api, path, "casey")[0] == 200
        assert fetch(api, path, None)[0] == 401
        assert fetch(api, path, "val")[0] == 404                       # nor from what the admin's request drew
    assert fetch(api, PAGE.format(id=cad.photo, page=1))[0] == 200
    cad.preplan_docs.edit(int(cad.photo), {"action": "delete", "_may": "admin"})
    for path in (FILE.format(id=cad.photo), PAGE.format(id=cad.photo, page=1), FILE.format(id="x"), FILE.format(id=999)):
        assert fetch(api, path)[0] == 404


def test_a_page_is_a_small_jpeg_drawn_once(cad, monkeypatch):
    from PIL import Image
    api = v1(cad)
    drawn = []
    real = docfiles.page_image
    monkeypatch.setattr(docfiles, "page_image", lambda *a: drawn.append(a[2:]) or real(*a))
    for size, side in (("screen", 2048), ("thumb", 320)):
        for _ in range(2):
            status, jpeg, h = fetch(api, PAGE.format(id=cad.photo, page=1), query=f"size={size}")
            assert status == 200 and Image.open(io.BytesIO(jpeg)).size == (side, side // 2)
    status, second, _ = fetch(api, PAGE.format(id=cad.sheet, page=2))
    assert status == 200 and second.startswith(b"\xff\xd8\xff") and max(Image.open(io.BytesIO(second)).size) <= 2048
    assert drawn == [(1, 2048), (1, 320), (2, 2048)]
    assert fetch(api, PAGE.format(id=cad.sheet, page=3))[0] == 404
    assert fetch(api, PAGE.format(id=cad.sheet, page=0))[0] == 404
    assert fetch(api, PAGE.format(id=cad.sheet, page=1), query="size=huge")[0] == 400
    assert api.limits.documents() == 0


def test_a_page_being_drawn_is_busy_and_a_bad_file_is_not_retried_at_once(cad, monkeypatch):
    api = v1(cad)
    calls = []

    def bad(*a):
        calls.append(1)
        raise docfiles.Refused("no")
    monkeypatch.setattr(docfiles, "page_image", bad)
    path = PAGE.format(id=cad.sheet, page=1)
    assert [fetch(api, path)[0] for _ in range(2)] == [422, 422] and len(calls) == 1
    api.reads._pages.drawing.acquire()
    try:
        began = time.monotonic()
        status, _, headers = fetch(api, PAGE.format(id=cad.photo, page=1))
        assert status == 503 and headers["Retry-After"] and time.monotonic() - began < 0.5       # no waiting
    finally:
        api.reads._pages.drawing.release()
    assert api.limits.documents() == 0


def test_the_pages_kept_are_bounded(monkeypatch):
    monkeypatch.setattr(documents, "CACHE_BYTES", 10)
    pages = documents.Pages()
    for n in range(4):
        pages.put((n,), bytes(4))
    assert [pages.get((n,)) is not None for n in range(4)] == [False, False, True, True]
    pages.put((9,), bytes(11))
    assert pages.get((9,)) is None


def test_a_see_through_picture_is_drawn_on_white():
    Image = pytest.importorskip("PIL.Image")
    buf = io.BytesIO()
    Image.new("RGBA", (40, 40), (0, 0, 0, 0)).save(buf, "PNG")
    jpeg = docfiles.page_image(buf.getvalue(), "image/png", 1, 320)
    assert Image.open(io.BytesIO(jpeg)).convert("L").getpixel((20, 20)) > 250


def test_the_feature_needs_the_sign_in():
    from sizeup.config import ConfigError, _mobile
    with pytest.raises(ConfigError, match="auth"):
        _mobile({"mobile": {"enabled": True, "features": ["documents"]}}, "hub")
    assert _mobile({"mobile": {"enabled": True, "features": ["auth", "documents"]}}, "hub")["mobile_features"] == \
        ("auth", "documents")


def activity(cad) -> list[tuple]:
    return [(r["email"], r["kind"], r["summary"]) for r in
            cad.store.q("SELECT * FROM user_activity WHERE kind = 'opened' ORDER BY id")]


def test_opening_a_document_is_one_line_in_the_persons_activity(cad):
    api = v1(cad)
    assert fetch(api, PAGE.format(id=cad.sheet, page=1), query="size=thumb")[0] == 200
    assert activity(cad) == []                                      # a thumbnail in the list is not opening it
    for page in (1, 2):
        assert fetch(api, PAGE.format(id=cad.sheet, page=page))[0] == 200
    assert fetch(api, FILE.format(id=cad.sheet))[0] == 200
    assert activity(cad) == [("val@example.org", "opened", f"Opened site document #{cad.sheet} in the app")]
    assert fetch(api, FILE.format(id=cad.photo), who="jordan")[0] == 200
    assert activity(cad)[-1] == ("jordan@example.org", "opened", f"Opened site document #{cad.photo} in the app")
    assert fetch(api, FILE.format(id=cad.secret))[0] == 404 and len(activity(cad)) == 2


def test_one_line_turns_the_activity_record_off(cad, monkeypatch):
    monkeypatch.setattr(documents, "LOG_OPENS", False)
    assert fetch(v1(cad), FILE.format(id=cad.sheet))[0] == 200
    assert activity(cad) == []


def test_a_download_is_cut_off_when_the_document_is_no_longer_theirs(cad, monkeypatch):
    from sizeup.api.v1 import audio
    monkeypatch.setattr(audio, "RECHECK_S", 0.0)
    status, body, _, _ = v1(cad).respond("GET", FILE.format(id=cad.sheet), "", hdr("val"))
    assert status == 200
    cad.preplan_docs.row = lambda did, may: None
    with pytest.raises(TimeoutError):
        b"".join(body)
    body.close()


@pytest.mark.parametrize("path", [FILE, PAGE])
def test_an_opening_that_starts_past_the_first_byte_is_recorded(cad, path):
    api = v1(cad)
    status = fetch(api, path.format(id=cad.sheet, page=1), Range="bytes=1-")[0]
    assert status == 206 and [a[1] for a in activity(cad)] == ["opened"]
    assert fetch(api, path.format(id=cad.sheet, page=1))[0] == 200 and len(activity(cad)) == 1


def test_documents_and_recordings_never_take_each_others_slots():
    lim = Limits()
    for n in range(DOCUMENTS):
        assert lim.open_document(f"d{n // DOCUMENTS_PER_DEVICE}")
    assert not lim.open_document("one-more") and lim.open_download("d0")
    lim.close_download("d0")
    lim.close_document("d0")
    for n in range(DOWNLOADS):
        assert lim.open_download(f"r{n // DOWNLOADS_PER_DEVICE}")
    assert lim.open_document("d0")


def test_with_no_call_one_person_opens_so_many_different_documents_a_day(cad, monkeypatch):
    monkeypatch.setattr(documents, "DIFFERENT_A_DAY", 2)
    third = str(cad.preplan_docs.upload({"kind": "photo", "title": "Example yard", "incident_id": cad.ids[0]},
                                        png(40, 40))["doc"]["id"])
    api = v1(cad)
    call_status(cad, "closed")
    now = [1000.0]
    api.reads._pages.clock = lambda: now[0]
    for doc in (cad.sheet, cad.photo, cad.sheet):                   # one opened again doesn't count
        assert fetch(api, FILE.format(id=doc), who="jordan")[0] == 200
    status, body, headers = fetch(api, FILE.format(id=third), who="jordan")
    assert status == 429 and json.loads(body)["error"]["code"] == "rate_limited" and headers["Retry-After"] == "86400"
    assert fetch(api, PAGE.format(id=third, page=1), who="jordan")[0] == 429
    assert fetch(api, FILE.format(id=cad.sheet), who="jordan")[0] == 200
    assert fetch(api, FILE.format(id=cad.sheet), who="val")[0] == 200                             # each their own
    now[0] += documents.DAY_S
    assert fetch(api, FILE.format(id=third), who="jordan")[0] == 200


def call_status(cad, status: str) -> None:
    with cad.store.tx() as db:
        db.execute("UPDATE incidents SET status = ?", (status,))


def test_an_open_calls_documents_are_never_refused_or_counted(cad, monkeypatch):
    monkeypatch.setattr(documents, "DIFFERENT_A_DAY", 1)
    api = v1(cad)
    now = [1000.0]
    api.reads._pages.clock = lambda: now[0]
    for doc in (cad.sheet, cad.photo):                              # more than the day's limit, on the call: none counted
        assert fetch(api, FILE.format(id=doc), who="jordan")[0] == 200
        assert fetch(api, PAGE.format(id=doc, page=1), who="jordan")[0] == 200
    call_status(cad, "closed")
    now[0] += documents.ON_CALL_S                                   # (what was seen on the call is forgotten)
    assert fetch(api, FILE.format(id=cad.sheet), who="jordan")[0] == 200      # the first with no call
    assert fetch(api, FILE.format(id=cad.photo), who="jordan")[0] == 429
    assert fetch(api, PAGE.format(id=cad.photo, page=1), who="jordan", query="size=thumb")[0] == 200
    call_status(cad, "active")                                      # a fire there: the limit is out of the way
    assert fetch(api, FILE.format(id=cad.photo), who="jordan")[0] == 200
    assert fetch(api, PAGE.format(id=cad.photo, page=1), who="jordan")[0] == 200


def test_one_calls_fault_does_not_take_the_others_off_the_limit(cad, monkeypatch):
    real, broken = cad.preplan_docs.for_incident, []

    def for_incident(inc, may):
        if not broken:
            broken.append(True)
            raise ValueError("example")
        return real(inc, may)
    monkeypatch.setattr(cad.preplan_docs, "for_incident", for_incident)
    lines = []
    # the first call's look-up raises: the next one still lists the document, and one nobody lists is not exempt
    assert documents._on_open_call(cad, int(cad.sheet), "view", lines.append) is True
    broken.clear()
    assert documents._on_open_call(cad, 999999, "view", lines.append) is False
    assert lines == ["api v1: an open call's documents not read (ValueError)"] * 2


def test_an_open_calls_document_is_remembered_a_few_seconds(cad, monkeypatch):
    now, asked = [1000.0], []
    pages = documents.Pages(clock=lambda: now[0])
    monkeypatch.setattr(documents, "_on_open_call", lambda c, doc, may, log: asked.append(doc) or doc == 1)
    for doc in (1, 1, 2, 2):                                        # a yes is remembered, a no is asked again
        assert pages.on_open_call(cad, doc, "view", print) is (doc == 1)
    assert asked == [1, 2, 2]
    now[0] += documents.ON_CALL_S
    assert pages.on_open_call(cad, 1, "view", print) and asked == [1, 2, 2, 1]


def test_document_reads_have_places_of_their_own(cad):
    lim = Limits()
    for _ in range(STORE_READS):
        assert lim.open_store_read()
    for _ in range(DOCUMENT_READS):
        assert lim.open_document_read()
    assert not lim.open_document_read() and not lim.open_store_read()
    api = v1(cad)
    for _ in range(STORE_READS):                                    # clips' places all taken: a document still opens
        assert api.limits.open_store_read()
    assert fetch(api, FILE.format(id=cad.sheet))[0] == 200
    for _ in range(DOCUMENT_READS):
        assert api.limits.open_document_read()
    status, _, headers = fetch(api, FILE.format(id=cad.photo))
    assert status == 503 and headers["Retry-After"] == "2"


@pytest.mark.parametrize("mime", ["image/png", "image/jpeg"])
def test_a_picture_with_too_many_pixels_is_refused_before_it_is_drawn(mime, monkeypatch):
    Image = pytest.importorskip("PIL.Image")
    if mime == "image/png":
        data = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 8000, 7000) + bytes(9)
    else:
        small = io.BytesIO()
        Image.new("RGB", (8, 8)).save(small, "JPEG")
        data = bytearray(small.getvalue())
        at = data.index(b"\xff\xc0") + 5                             # the frame header's height and width
        data[at:at + 4] = struct.pack(">HH", 7000, 8000)
        data = bytes(data)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("decoded"))
    with pytest.raises(docfiles.Refused, match="too many pixels"):
        docfiles.page_image(data, mime, 1, 2048)
