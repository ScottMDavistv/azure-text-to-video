"""LV-16: exact private source bytes, offline local media and fake transports."""

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ServiceResponseError
from azure.storage.blob import BlobClient

import long_video_source as source
from long_video_publication_proof import bind_assembly
from test_long_video_assembly import local, run
from test_long_video_attempt_journal import bound, record
from test_long_video_billing import proof
from test_long_video_cancel import cancel
from test_long_video_publisher_wire import Response, Wire
from test_long_video_quote import OTHER_OWNER, OTHER_PROJECT, OWNER, PROJECT
from test_long_video_settlement import settle, world


TARGET = "https://fixture.blob.core.windows.net/private-shots"
ETAG = '"source-v1"'
DUMMY = "not-a-secret-fixture-error"


def opts(got):
    assert all(got[k] == 0 for k in ("retry_total", "retry_connect", "retry_read", "retry_status"))
    assert got["permit_redirects"] is False
    assert 0 < got["connection_timeout"] <= 10 and 0 < got["read_timeout"] <= 10


class Table:
    def __init__(self, table):
        self.table, self.reads = table, []

    def get_entity(self, *, partition_key, row_key, **kw):
        opts(kw)
        self.reads.append(row_key)
        return self.table.get_entity(partition_key=partition_key, row_key=row_key)


class Blob:
    def __init__(self, path, raw, attempt):
        self.url, self.raw, self.etag = f"{TARGET}/{path}", raw, ETAG
        self.props, self.ranges = [], []
        self.content = {"content_type": "video/mp4", "content_encoding": None}
        self.metadata = {"attempt_id": attempt, "sha256": sha256(raw).hexdigest()}
        self.on_head = lambda: None
        self.on_get = lambda offset: None
        self.bytes_at = lambda offset, length: self.raw[offset:offset+length]

    def verify(self, etag, match_condition):
        assert etag == ETAG and match_condition is MatchConditions.IfNotModified
        if self.etag != etag:
            raise ResourceModifiedError(DUMMY)

    def get_blob_properties(self, *, etag, match_condition, **kw):
        opts(kw)
        self.props.append(etag)
        self.verify(etag, match_condition)
        observed = {"etag": self.etag, "size": len(self.raw), "content_settings": self.content,
                    "metadata": self.metadata}
        self.on_head()
        return observed

    def download_blob(self, *, offset, length, etag, match_condition, max_concurrency,
                      raw_request_hook, **kw):
        opts(kw)
        assert max_concurrency == 1
        raw_request_hook(SimpleNamespace(http_request=SimpleNamespace(
            method="GET", url=self.url,
            headers={"If-Match": etag, "x-ms-range": f"bytes={offset}-{offset + length - 1}"},
        )))
        self.ranges.append((offset, length, etag))
        self.on_get(offset)
        self.verify(etag, match_condition)
        return SimpleNamespace(readall=lambda: self.bytes_at(offset, length))


class Container:
    url = TARGET

    def __init__(self, blob):
        self.blob, self.calls = blob, []
        self.properties = {"public_access": None}

    def get_container_properties(self, **kw):
        opts(kw)
        self.calls.append("properties")
        return self.properties

    def get_blob_client(self, path):
        self.calls.append(path)
        return self.blob


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    temp = tmp_path_factory.mktemp("same-duration-source")
    pairs = []
    for color in ("red", "blue"):
        path = temp / f"{color}.mp4"
        run("-f", "lavfi", "-i", f"color=c={color}:s=320x180:r=24:d=10",
            "-c:v", "libx264", "-threads:v", 1, "-pix_fmt", "yuv420p", path)
        pairs.append((path, path.read_bytes()))
    # A valid ISO BMFF free box makes byte lengths match too. Neither a duration
    # check nor a Content-Length check alone then detects the swap.
    size = max(len(raw) for _, raw in pairs) + 16
    result = []
    for path, raw in pairs:
        pad = size - len(raw)
        padded = raw + pad.to_bytes(4, "big") + b"free" + b"\x00" * (pad - 8)
        path.write_bytes(padded)
        decoded = run("-i", path, "-map", "0:v", "-vf", "scale=1:1,format=rgb24", "-f", "rawvideo", "-")
        assert len(decoded) == 10 * 24 * 3
        result.append(padded)
    assert result[0] != result[1] and len(result[0]) == len(result[1])
    return tuple(result)


def fixture(data, *, outcome="completed", state="settled", count=1):
    real, q = world(count=count)
    a, t = bound(real, q, outcome=outcome)
    if state in ("terminal", "settled"):
        record(real, t)
    if state == "settled":
        _, req, billing = proof(q, attempt=a.attempt_id, req=a.request_id, outcome=outcome)
        settle(real, q, (req, billing))
    key = f"long-videos/{PROJECT}/{q.quote_id}/shots/001/{a.attempt_id}.mp4"
    blob = Blob(key, data, a.attempt_id)
    container = Container(blob)
    pin = source.ShotSourceBinding(PROJECT, OWNER, q.quote_id, q.quote_digest, 1, a.attempt_id,
                                   a.request_id, t.observed_at, TARGET, key)
    receipt = source.ShotSourceReceipt(pin, ETAG, len(data), sha256(data).hexdigest())
    return SimpleNamespace(real=real, table=Table(real), quote=q, blob=blob, receipt=receipt, pin=pin,
                           container=container, attest=[], owner=[], key=key)


def staged(f, **over):
    def attest(pin):
        f.attest.append(pin)
        return f.receipt

    def owner(project, owner):
        f.owner.append((project, owner))
        return (project, owner) == (PROJECT, OWNER)

    return source.stage_original(f.table, f.container, **{
        "project": PROJECT, "owner": OWNER, "quote_id": f.quote.quote_id, "position": 1,
        "target": TARGET, "active_owner": owner, "read_attestation": attest,
        "max_bytes": 500_000, "timeout_s": 15, **over,
    })


def reject(f, fixed, **over):
    with pytest.raises(source.SourceHeld, match=f"^{fixed}$") as error:
        with staged(f, **over):
            pytest.fail("unverified bytes reached assembly")
    assert DUMMY not in str(error.value)
    assert not f.real.calls  # no new writes; setup/model writes were cleared by the test


def test_verified_local_mp4_can_be_assembled_and_bound(clips, monkeypatch):
    monkeypatch.setattr(source, "_CHUNK", 1024)
    f = fixture(clips[0])
    f.real.calls.clear()
    with staged(f) as (q, receipt, shot):
        assert q == f.quote and shot.path.read_bytes() == clips[0]
        assert shot.path.parent.stat().st_mode & 0o777 == 0o700
        assert (receipt.private_key, receipt.etag, receipt.sha256) == (f.key, ETAG, shot.sha256)
        with local(q, (shot,)) as result:
            candidate = bind_assembly(q, (receipt.attempt_id,), (receipt,), result,
                                      max_input_bytes=500_000, max_output_bytes=25_000_000)
            assert candidate.sha256 == result.sha256 and result.duration_s == 10
    assert not shot.path.parent.exists()
    assert not f.real.calls and f.attest == [f.pin, f.pin] and f.owner == [(PROJECT, OWNER)] * 3
    assert f.container.calls == ["properties", f.key, "properties"]
    assert f.blob.props == [ETAG, ETAG]
    assert sum(r[1] for r in f.blob.ranges) == len(clips[0])
    assert all(0 < length <= 1024 and etag == ETAG for _, length, etag in f.blob.ranges)


@pytest.mark.parametrize("seam", ["after-head", "between-ranges", "before-final-head", "same-tag-different-clip"])
def test_late_version_or_byte_swap_yields_nothing(clips, monkeypatch, seam):
    monkeypatch.setattr(source, "_CHUNK", 1024)
    f = fixture(clips[0])
    f.real.calls.clear()

    def swap():
        f.blob.raw = clips[1]
        if seam != "same-tag-different-clip":
            f.blob.etag = '"other-valid-video"'

    if seam in ("after-head", "same-tag-different-clip"):
        f.blob.on_head = swap
    elif seam == "between-ranges":
        f.blob.on_get = lambda offset: swap() if offset else None
    else:
        # The last response delivered the original bytes, then the HEAD fails.
        def last(offset, length):
            data = f.blob.raw[offset:offset+length]
            if offset + length == len(f.blob.raw):
                swap()
            return data
        f.blob.bytes_at = last
    reject(f, "source_hash_mismatch" if seam == "same-tag-different-clip" else "source_storage_unverified")
    assert f.container.calls == ["properties", f.key]
    assert len(f.attest) == 1 and all(e == ETAG for _, _, e in f.blob.ranges)


@pytest.mark.parametrize("bad", ["foreign_owner", "foreign_project", "bad_position", "target_signed",
                                 "wrong_container", "public", "privacy_unknown", "blob_signed",
                                 "wrong_blob", "bad_metadata", "wrong_content", "encoding",
                                 "short", "altered", "unsettled", "rejected", "cancelled"])
def test_scope_or_evidence_failure_never_returns_media(bad):
    f = fixture(b"source clip bytes", outcome="failed" if bad == "rejected" else "completed",
                state="terminal" if bad == "unsettled" else "settled")
    kw = {}
    if bad == "foreign_owner":
        kw["owner"] = OTHER_OWNER
    if bad == "foreign_project":
        kw.update(project=OTHER_PROJECT, active_owner=lambda *_: True)
    if bad == "bad_position":
        kw["position"] = True
    if bad == "target_signed":
        kw["target"] = TARGET + "?sig=NOT_A_SECRET"
    if bad == "wrong_container":
        f.container.url = "https://elsewhere.blob.core.windows.net/private-shots"
    if bad == "public":
        f.container.properties = {"public_access": "blob"}
    if bad == "privacy_unknown":
        f.container.properties = {}
    if bad == "blob_signed":
        f.blob.url += "?sig=NOT_A_SECRET"
    if bad == "wrong_blob":
        f.blob.url = f.blob.url.replace("/001/", "/002/")
    if bad == "bad_metadata":
        f.blob.metadata["attempt_id"] = str(uuid4())
    if bad == "wrong_content":
        f.blob.content["content_type"] = "application/octet-stream"
    if bad == "encoding":
        f.blob.content["content_encoding"] = "gzip"
    if bad == "short":
        f.blob.bytes_at = lambda *_: b"x"
    if bad == "altered":
        f.blob.bytes_at = lambda _, length: b"z" * length
    if bad == "cancelled":
        cancel(f.real, f.quote)
    f.real.calls.clear()
    expected = {
        "foreign_owner": "source_owner_required", "foreign_project": "source_attempt_unverified",
        "bad_position": "source_scope_unverified", "target_signed": "source_target_unverified",
        "wrong_container": "source_target_unverified", "public": "source_target_not_private",
        "privacy_unknown": "source_target_not_private", "blob_signed": "source_blob_unverified",
        "wrong_blob": "source_blob_unverified", "bad_metadata": "source_blob_unverified",
        "wrong_content": "source_blob_unverified", "encoding": "source_blob_unverified",
        "short": "source_range_incomplete", "altered": "source_hash_mismatch",
        "unsettled": "source_attempt_unverified", "rejected": "source_attempt_not_completed",
        "cancelled": "source_plan_cancelled",
    }
    reject(f, expected[bad], **kw)
    assert not f.blob.ranges or bad in ("short", "altered")


@pytest.mark.parametrize("bad", ["no receipt", "foreign request", "foreign version", "foreign key",
                                 "foreign target", "weak etag", "bad size", "bad sha", "read error"])
def test_attestation_must_match_independently_before_any_blob_read(bad):
    f = fixture(b"expected")
    f.real.calls.clear()
    if bad == "no receipt":
        f.receipt = None
    elif bad in ("foreign request", "foreign version", "foreign key", "foreign target"):
        changes = {"foreign request": {"request_id": str(uuid4())},
                   "foreign version": {"terminal_observed_at": "2026-02-02T01:00:00Z"},
                   "foreign key": {"private_key": f.key.upper()},
                   "foreign target": {"target": TARGET + "2"}}
        f.receipt = replace(f.receipt, binding=replace(f.pin, **changes[bad]))
    elif bad == "weak etag":
        f.receipt = replace(f.receipt, etag='W/"source-v1"')
    elif bad == "bad size":
        f.receipt = replace(f.receipt, size_bytes=500_001)
    elif bad == "bad sha":
        f.receipt = replace(f.receipt, sha256="bad")
    if bad == "read error":
        def error(_):
            raise source.SourceHeld(DUMMY)
        reject(f, "source_attestation_unavailable", read_attestation=error)
    else:
        reject(f, "source_attestation_unverified")
    assert not f.container.calls and not f.blob.ranges


@pytest.mark.parametrize("race", ["revoke", "attestation", "cancel", "journal", "public", "time"])
def test_midstage_changes_are_checked_before_yield(race, monkeypatch, tmp_path):
    f = fixture(b"proof", count=2)
    f.real.calls.clear()
    kw = {}
    def before(_):
        if race == "cancel":
            cancel(f.real, f.quote)
            f.real.calls.clear()
        if race == "journal":
            key = next(k for k in f.real.versions if k.endswith(":terminal"))
            f.real.versions[key] += 1
        if race == "public":
            f.container.properties["public_access"] = "blob"
    f.blob.on_get = before
    if race == "revoke":
        allow = iter([True, True, False])
        kw["active_owner"] = lambda *_: next(allow)
    if race == "attestation":
        receipts = iter([f.receipt, replace(f.receipt, etag='"next"')])
        kw["read_attestation"] = lambda _: next(receipts)
    if race == "time":
        monkeypatch.setattr(source.time, "monotonic", lambda: 100 if f.blob.ranges else 0)
    old_temp = source.TemporaryDirectory
    monkeypatch.setattr(source, "TemporaryDirectory", lambda **kw: old_temp(dir=tmp_path, **kw))
    fixed = {"revoke": "source_owner_required", "attestation": "source_attestation_changed",
             "cancel": "source_plan_cancelled", "journal": "source_attempt_changed",
             "public": "source_target_not_private", "time": "source_deadline_elapsed"}
    reject(f, fixed[race], **kw)
    assert list(tmp_path.iterdir()) == []


class Body(Response):
    def __init__(self, request, status, headers, data=b""):
        super().__init__(request, status, headers)
        self._data = data

    def body(self):
        return self._data

    def stream_download(self, pipeline, **kwargs):
        return BodyStream(self)


class BodyStream:
    def __init__(self, response):
        self.response = response
        self.content_length = len(response.body())

    def __iter__(self):
        if self.response.headers.get("dummy-break-stream"):
            raise ServiceResponseError(DUMMY)
        if self.content_length:
            yield self.response.body()


class BlobWire(Wire):
    def __init__(self, f, *, second=206):
        super().__init__()
        self.f, self.second, self.n = f, second, 0

    def send(self, request, **kw):
        got = {k.lower(): v for k, v in request.headers.items()}
        self.sent.append((request.method, request.url, got))
        blob = self.f.blob
        headers = {"ETag": ETAG, "Content-Type": "video/mp4", "Content-Length": str(len(blob.raw)),
                   "x-ms-blob-type": "BlockBlob", "x-ms-meta-attempt_id": blob.metadata["attempt_id"],
                   "x-ms-meta-sha256": blob.metadata["sha256"]}
        if request.method == "HEAD":
            return Body(request, 200, headers)
        assert request.method == "GET"
        self.n += 1
        status = 206 if self.n == 1 else self.second
        if status == "broken":
            headers["dummy-break-stream"] = True
            status = 206
        if status == 307:
            headers["Location"] = "https://wrong.invalid/other"
        if status != 206:
            return Body(request, status, headers)
        offset, last = map(int, got["x-ms-range"].split("=")[1].split("-"))
        data = blob.raw[offset:last+1]
        headers.update({"Content-Range": f"bytes {offset}-{last}/{len(blob.raw)}",
                        "Content-Length": str(len(data))})
        return Body(request, 206, headers, data)


@pytest.mark.parametrize("status", [206, 307, 412, 503, "broken"])
def test_sdk_wire_pins_if_match_and_never_reads_a_different_url_or_retries(status, monkeypatch):
    monkeypatch.setattr(source, "_CHUNK", 4)
    f = fixture(b"same bytes")
    f.real.calls.clear()
    wire = BlobWire(f, second=status)
    with BlobClient(account_url=TARGET.rsplit("/", 1)[0], container_name="private-shots",
                    blob_name=f.key, transport=wire) as blob:
        f.container = Container(blob)
        if status == 206:
            with staged(f) as (_, _, shot):
                assert shot.path.read_bytes() == b"same bytes"
        else:
            reject(f, "source_range_reissue_refused" if status == "broken" else "source_storage_unverified")
    assert [m for m, _, _ in wire.sent] == (["HEAD", "GET", "GET", "GET", "HEAD"] if status == 206
                                           else ["HEAD", "GET", "GET"])
    assert all(h["if-match"] == ETAG and url.startswith(TARGET + "/" + f.key)
               for _, url, h in wire.sent)
