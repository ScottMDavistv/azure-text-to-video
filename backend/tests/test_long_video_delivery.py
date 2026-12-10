"""LV-06A private delivery primitive, local file-backed Blob double only."""

import asyncio
from dataclasses import replace
from hashlib import sha256
import os
from pathlib import Path
import tracemalloc
from types import SimpleNamespace

from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError
from fastapi import HTTPException
import pytest

from long_video_delivery import CHUNK_BYTES, DeliveryAborted, PublishedVideo, deliver
from test_long_video_quote import OTHER_OWNER, OTHER_PROJECT, OWNER, PROJECT, QUOTE


ETAG = '"synthetic-version-1"'
BYTES = bytes(range(256)) * 12
CAP = 200 * 1024 * 1024


class FileBlob:
    def __init__(self, path):
        self.path = path
        self.size = path.stat().st_size
        self.digest = filehash(path)
        self.calls = []
        self.fail_at = None
        self.short_at = None
        self.version = ETAG
        self.encoding = None

    def get_blob_properties(self):
        return {"etag": self.version, "size": self.size, "metadata": {"sha256": self.digest},
                "content_settings": {"content_type": "video/mp4", "content_encoding": self.encoding}}

    def download_blob(self, *, offset, length, etag, match_condition, max_concurrency, retry_total):
        assert etag == ETAG and max_concurrency == 1 and retry_total == 0
        assert match_condition is MatchConditions.IfNotModified
        assert 0 <= offset < self.size and 0 < length <= CHUNK_BYTES and offset + length <= self.size
        self.calls.append((offset, length))
        if offset == self.fail_at:
            raise ResourceModifiedError("synthetic alternate revision must not leak")
        def readall():
            with self.path.open("rb") as stream:
                stream.seek(offset)
                return stream.read(length - int(offset == self.short_at))
        return SimpleNamespace(readall=readall)


class Container:
    def __init__(self, path):
        self.blob = FileBlob(path)
        self.reads = []
        self.properties = {"public_access": None}

    def get_container_properties(self):
        self.reads.append("privacy")
        return self.properties

    def get_blob_client(self, path):
        assert path == f"long-videos/{PROJECT}/{QUOTE}/final.mp4"
        self.reads.append("exact path")
        return self.blob

    @property
    def receipt(self):
        return PublishedVideo(PROJECT, OWNER, QUOTE, self.blob.size, self.blob.digest, ETAG)


def filehash(path):
    h = sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_BYTES):
            h.update(chunk)
    return h.hexdigest()


def request(container, receipt=None, **args):
    return deliver(container, container.receipt if receipt is None else receipt, **{
        "project_id": PROJECT, "owner_id": OWNER, "max_bytes": CAP, **args})


async def _receive(response, *, retain=False):
    hasher = sha256()
    length, max_chunk = 0, 0
    captured = []
    # Iterate the actual Starlette stream, rather than a test transport that
    # buffers all output. Only intentionally small range bodies are retained.
    async for part in response.body_iterator:
        length += len(part)
        max_chunk = max(max_chunk, len(part))
        hasher.update(part)
        if retain:
            captured.append(part)
    return length, hasher.hexdigest(), max_chunk, b"".join(captured)


@pytest.fixture
def storage(tmp_path):
    p = tmp_path / "tiny.bin"
    p.write_bytes(BYTES)
    return Container(p)


@pytest.mark.parametrize(("value", "start", "stop"), [
    ("bytes=0-63", 0, 63), ("Bytes=5-9", 5, 9), ("bytes=3068-", 3068, 3071),
    ("bytes=-16", 3056, 3071), ("bytes=-5024", 0, 3071), ("bytes=3000-9899", 3000, 3071),
])
def test_single_ranges_exact_bytes_and_private_headers(storage, value, start, stop):
    response = request(storage, ranges=[value])
    assert response.status_code == 206
    assert response.headers["content-range"] == f"bytes {start}-{stop}/{len(BYTES)}"
    assert response.headers["content-length"] == str(stop - start + 1)
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["accept-ranges"] == "bytes"
    assert asyncio.run(_receive(response, retain=True))[-1] == BYTES[start:stop + 1]
    assert storage.blob.calls == [(start, stop - start + 1)]


@pytest.mark.parametrize("value", ["bytes=4000-", "bytes=-0", "bytes=15-13"])
def test_unsatisfiable_range_is_416_no_payload_read(storage, value):
    with pytest.raises(HTTPException) as error:
        request(storage, ranges=[value])
    assert error.value.status_code == 416
    assert error.value.headers["Content-Range"] == f"bytes */{len(BYTES)}"
    assert not storage.blob.calls


@pytest.mark.parametrize("ranges", [
    ["bytes=1-3", "bytes=4-5"], ["bytes=0-10,20-30"], ["bytes=-"],
    ["bytes=0-" + "1" * 100], ["bytes=1-²"], ["bytes=1-\n2"],
])
def test_malformed_or_multi_range_not_reflected(storage, ranges):
    with pytest.raises(HTTPException) as error:
        request(storage, ranges=ranges)
    assert error.value.status_code == 400
    assert error.value.detail == {"code": "invalid_byte_range"}
    assert not storage.blob.calls


def test_matching_if_range_partial_and_other_if_range_returns_verified_full(storage):
    partial = request(storage, ranges=["bytes=0-9"], if_ranges=[ETAG])
    assert partial.status_code == 206
    response = request(storage, ranges=["bytes=0-9"], if_ranges=['"other"'])
    assert response.status_code == 200 and "content-range" not in response.headers
    assert asyncio.run(_receive(response, retain=True))[-1] == BYTES


@pytest.mark.parametrize("args", [{"owner_id": None}, {"owner_id": OTHER_OWNER},
                                 {"project_id": OTHER_PROJECT}])
def test_missing_or_other_owner_gets_no_container_or_blob_bytes(storage, args):
    with pytest.raises(HTTPException) as error:
        request(storage, **args)
    assert error.value.status_code in (403, 404)
    assert not storage.reads and not storage.blob.calls


@pytest.mark.parametrize(("edit", "code"), [
    (lambda s: s.properties.update(public_access="blob"), 503),
    (lambda s: setattr(s, "properties", {}), 503),
    (lambda s: setattr(s.blob, "version", '"unapproved"'), 409),
    (lambda s: setattr(s.blob, "encoding", "gzip"), 409),
    (lambda s: setattr(s.blob, "fail_at", 0), 409),
    (lambda s: setattr(s.blob, "short_at", 0), 503),
])
def test_no_success_on_unverified_privacy_version_or_first_read(storage, edit, code):
    receipt = storage.receipt
    edit(storage)
    with pytest.raises(HTTPException) as error:
        request(storage, receipt=receipt)
    assert error.value.status_code == code
    assert "alternate revision" not in str(error.value.detail)


def test_receipt_and_configured_cap_hold_before_access(storage):
    for receipt, max_bytes, expected in [(storage.receipt, 0, 503),
                                        (storage.receipt, len(BYTES) - 1, 413),
                                        (replace(storage.receipt, etag='"bad\nvalue"'), CAP, 409)]:
        with pytest.raises(HTTPException) as error:
            request(storage, receipt=receipt, max_bytes=max_bytes)
        assert error.value.status_code == expected
    assert not storage.reads


def test_second_range_version_drift_interrupts_instead_of_mixing_generations(tmp_path):
    path = tmp_path / "local-large.bin"
    path.write_bytes(b"a" * CHUNK_BYTES + b"b")
    storage = Container(path)
    storage.blob.fail_at = CHUNK_BYTES
    response = request(storage)
    with pytest.raises(DeliveryAborted, match="^export_read_interrupted$"):
        asyncio.run(_receive(response))
    assert storage.blob.calls == [(0, CHUNK_BYTES), (CHUNK_BYTES, 1)]


def test_real_oversize_mp4_ranged_and_full_with_fixed_memory():
    directory = os.getenv("LV06A_FIXTURE")
    if not directory:
        pytest.skip("Supply independently generated >100 MiB fixture with LV06A_FIXTURE")
    path = Path(directory)
    file_size = path.stat().st_size
    assert 100 * 1024 * 1024 < file_size < CAP
    container = Container(path)
    with path.open("rb") as fixture:
        expected_head = fixture.read(59)
        fixture.seek(-59, os.SEEK_END)
        expected_tail = fixture.read(59)
    assert asyncio.run(_receive(request(container, ranges=["bytes=0-58"]), retain=True))[-1] == expected_head
    assert asyncio.run(_receive(request(container, ranges=["bytes=-59"]), retain=True))[-1] == expected_tail
    tracemalloc.start()
    try:
        response = request(container)
        seen, digest, max_chunk, _ = asyncio.run(_receive(response))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert (seen, digest) == (file_size, container.receipt.sha256)
    assert max_chunk == CHUNK_BYTES
    assert peak < 8 * 1024 * 1024
    print(f"LV-06A local: bytes={seen} sha256={digest} max_chunk={max_chunk} traced_peak={peak}")
