"""The dormant 5.0 publisher; only local files and in-process fake storage."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from hashlib import file_digest, sha256
from pathlib import Path
from threading import Barrier, Lock
from types import SimpleNamespace
from uuid import UUID
import os

import pytest
from azure.core import MatchConditions
from azure.core.exceptions import ResourceModifiedError, ResourceExistsError, ResourceNotFoundError, ServiceResponseError
from azure.data.tables import UpdateMode
from azure.storage.blob import BlockState

from long_video_assembly import LocalAssembly
from long_video_delivery import CHUNK_BYTES, PublishedVideo
from long_video_publication_proof import PublicationCandidate
from long_video_publisher import (
    PublicationHeld, publish_once, read_verified, reconcile_existing, resume_unsealed_publication,
)

TARGET = 'https://fixture.blob.core.windows.net/private-exports'
E = '"blob-v1"'


def uid(i):
    return str(UUID(int=i))


def full_hash(path):
    with path.open("rb") as raw:
        return file_digest(raw, "sha256").hexdigest()


class Entity(dict):
    def __init__(self, payload, version):
        super().__init__(payload)
        self.metadata = {"etag": f'W/"{version}"'}


class Table:
    def __init__(self):
        self.rows, self.lock = {}, Lock()
        self.publication_events = []
        self.created = self.replaced = 0
        self.ambiguous_create = self.ambiguous_update = False
        self.tamper_read = False

    def create_entity(self, entity, **options):
        assert options["retry_total"] == 0
        key = entity["PartitionKey"], entity["RowKey"]
        with self.lock:
            if key in self.rows:
                raise ResourceExistsError()
            self.rows[key] = Entity(entity, 1)
            self.publication_events.append(("receipt", entity["state"], entity["attempt"]))
            self.created += 1
            if self.ambiguous_create:
                raise ServiceResponseError("private fixture diagnostic")

    def get_entity(self, partition_key, row_key, **options):
        assert options["retry_total"] == 0
        with self.lock:
            row = self.rows.get((partition_key, row_key))
            if row is None:
                raise ResourceNotFoundError()
            v = Entity(row, row.metadata["etag"][3:-1])
            if self.tamper_read:
                v["target"] = "wrong"
            return v

    def update_entity(self, entity, *, mode, etag, match_condition, **options):
        assert options["retry_total"] == 0 and mode is UpdateMode.REPLACE
        assert match_condition is MatchConditions.IfNotModified
        key = entity["PartitionKey"], entity["RowKey"]
        with self.lock:
            actual = self.rows[key]
            if etag != actual.metadata["etag"]:
                raise ResourceModifiedError()
            self.rows[key] = Entity(entity, int(etag[3:-1]) + 1)
            self.publication_events.append(("receipt", entity["state"], entity["attempt"]))
            self.replaced += 1
            if self.ambiguous_update and entity["state"] == "verified":
                raise ServiceResponseError("private fixture diagnostic")


class Blob:
    def __init__(self, path):
        self.path = path
        self.publication_events = []
        self.blocks, self.reads = [], []
        self.staging_file, self.staged = path.with_suffix(".blocks"), {}
        self.stage_lock = Lock()
        self.metadata = {}
        self.commits, self.stage_calls = 0, 0
        self.exists = False
        self.fail_stage = self.fail_commit = self.lost_commit_ack = self.competing_commit = False
        self.corrupt = self.short_read = self.version_changes = self.change_final_head = False
        self.max_stage_bytes = self.max_read_bytes = 0
        self._etag = E

    def stage_block(self, key, data, *, length, **opts):
        assert len(data) == length <= CHUNK_BYTES and opts["retry_total"] == 0
        self.stage_calls += 1
        if self.fail_stage:
            raise ServiceResponseError("private fixture diagnostic")
        self.max_stage_bytes = max(self.max_stage_bytes, length)
        with self.stage_lock, self.staging_file.open("ab") as f:
            self.staged[key] = (f.tell(), length)
            f.write(data)
            self.blocks.append(key)

    def commit_block_list(self, block_list, *, content_settings, metadata, match_condition, **opts):
        assert match_condition is MatchConditions.IfMissing and opts["retry_total"] == 0
        assert all(b.state == BlockState.LATEST for b in block_list)
        assert all(b.id in self.staged for b in block_list)
        assert content_settings.content_type == "video/mp4"
        self.publication_events.append(("commit", metadata["publication_attempt"]))
        self.commits += 1
        if self.competing_commit:
            self.exists = True
        if self.exists:
            raise ResourceExistsError()
        if self.fail_commit:
            raise ServiceResponseError("private fixture diagnostic")
        with self.staging_file.open("rb") as source, self.path.open("wb") as output:
            for block in block_list:
                offset, size = self.staged[block.id]
                source.seek(offset)
                output.write(source.read(size))
        self.metadata = dict(metadata)
        self.exists = True
        if self.lost_commit_ack:
            raise ServiceResponseError("private fixture diagnostic")

    def get_blob_properties(self, **opts):
        assert opts.get("retry_total", 0) == 0
        if not self.exists:
            raise ResourceNotFoundError()
        return {"metadata": dict(self.metadata), "size": self.path.stat().st_size,
                "etag": '"foreign"' if self.change_final_head and self.reads else self._etag,
                "content_settings": {"content_type": "video/mp4", "content_encoding": None}}

    def download_blob(self, *, offset, length, etag, match_condition, max_concurrency, **opts):
        assert etag == self._etag and match_condition is MatchConditions.IfNotModified
        assert max_concurrency == 1 and opts["retry_total"] == 0 and length <= CHUNK_BYTES
        if self.version_changes and self.reads:
            raise ServiceResponseError("private fixture diagnostic")
        self.reads.append((offset, length, etag))
        self.max_read_bytes = max(self.max_read_bytes, length)
        with self.path.open("rb") as f:
            f.seek(offset)
            data = f.read(length)
        if self.corrupt:
            data = bytes([data[0] ^ 1]) + data[1:]
        if self.short_read:
            data = data[:-1]

        def readall():
            self.publication_events.append(("readback", offset, len(data), etag))
            return data

        return SimpleNamespace(readall=readall)


class Container:
    def __init__(self, blob):
        self.url, self.blob, self.public, self.names = TARGET, blob, None, []

    def get_container_properties(self, **opts):
        assert opts.get("retry_total", 0) == 0
        return {"public_access": self.public}

    def get_blob_client(self, name):
        self.names.append(name)
        self.blob.url = self.url + "/" + name
        return self.blob


@pytest.fixture(autouse=True)
def pure_store_calls(monkeypatch):
    # The fake table and Blob deliberately have no SDK pipeline. Network-level
    # single send and conditions are exercised separately with the real SDK.
    monkeypatch.setattr("long_video_publisher._send", lambda end, call: call(retry_total=0))
    monkeypatch.setattr("long_video_publisher._send_blob", lambda end, call: call(retry_total=0))


@pytest.fixture
def setup(tmp_path):
    raw = tmp_path / "assembly.mp4"
    raw.write_bytes(b"fake media" * 260_000)
    return fixture_for(raw, tmp_path)


def fixture_for(raw, tmp_path):
    q, project, owner = uid(11), uid(12), uid(13)
    base = f"long-videos/{project}/{q}"
    digest = full_hash(raw)
    a = LocalAssembly(q, "a" * 64, raw, raw.stat().st_size, digest, 10, ((1, 8, "e" * 64),))
    p = PublicationCandidate(q, a.quote_digest, project, owner, base + "/final.mp4", "b" * 64,
                             a.size_bytes, a.sha256)
    return Table(), Container(Blob(tmp_path / "out.mp4")), p, a


def options(**kw):
    return {"target": TARGET, "active_owner": lambda project, owner: (project, owner) == (uid(12), uid(13)),
            "max_bytes": 500 * 1024 * 1024, **kw}


def put(t, c, p, a, *, resume=False, **kw):
    @contextmanager
    def open_blob(target, key):
        assert target == c.url
        blob = c.get_blob_client(key)
        blob.publication_events = t.publication_events
        yield blob
    publish = resume_unsealed_publication if resume else publish_once
    return publish(t, c, p, a, open_guarded_blob=open_blob, timeout_seconds=40, **options(**kw))


def recover(t, c, p):
    return reconcile_existing(t, c, p, timeout_seconds=40, **options())


def assert_publication_verified_once(table, container, result):
    """The guarded seal precedes the only final commit; verification covers every byte."""
    (receipt,) = table.rows.values()
    blob = container.blob
    attempt = receipt["attempt"]
    assert receipt["state"] == "verified"
    assert receipt["blob_etag"] == result.etag and receipt["sha256"] == result.sha256
    assert blob.exists and blob.commits == 1
    assert blob.metadata["publication_attempt"] == attempt

    events = table.publication_events
    assert events[:3] == [
        ("receipt", "staging", attempt),
        ("receipt", "publishing", attempt),
        ("commit", attempt),
    ]
    verified = ("receipt", "verified", attempt)
    assert events.count(verified) == 1
    cutoff = events.index(verified)
    verified_bytes = 0
    for kind, offset, count, etag in events[3:cutoff]:
        assert kind == "readback" and etag == result.etag
        assert offset == verified_bytes and 0 < count <= CHUNK_BYTES
        verified_bytes += count
    assert verified_bytes == result.size_bytes
    # Playback may read the same asset again; it must not advance publication.
    assert all(event[0] == "readback" for event in events[cutoff + 1:])


def test_single_create_publication_read_back_and_durable_receipt(setup):
    t, c, p, a = setup
    v = put(*setup)
    assert v == PublishedVideo(p.project_id, p.owner_id, p.quote_id, p.size_bytes, p.sha256, E)
    assert read_verified(t, p, **options()) == v
    assert (t.created, t.replaced, c.blob.commits) == (1, 2, 1)
    assert c.names == [p.blob_key] and len(c.blob.blocks) == len(c.blob.reads) == 2
    assert full_hash(c.blob.path) == p.sha256
    with pytest.raises(PublicationHeld, match="publication_already_claimed"):
        put(*setup)
    assert c.blob.commits == 1 and c.blob.stage_calls == 2


def test_only_one_concurrent_writer_stages(setup):
    t, c, _, _ = setup
    go = Barrier(2)
    def contender():
        go.wait(timeout=5)
        try:
            return put(*setup)
        except PublicationHeld as hold:
            return str(hold)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(contender) for _ in range(2)]
        got = [f.result(timeout=15) for f in futures]
    assert sum(type(x) is PublishedVideo for x in got) == 1
    assert "publication_already_claimed" in got
    assert (t.created, t.replaced, c.blob.stage_calls, c.blob.commits) == (1, 2, 2, 1)


@pytest.mark.parametrize("mode", ["ambiguous_create", "ambiguous_update", "fail_stage", "fail_commit", "lost_commit_ack",
                                 "competing_commit", "corrupt", "short_read", "version_changes", "change_final_head",
                                 "existing_blob", "bad_claim"])
def test_does_not_overwrite_or_redrive_after_hold(setup, mode):
    t, c, p, _ = setup
    if mode in {"ambiguous_create", "ambiguous_update"}:
        setattr(t, mode, True)
    elif mode == "bad_claim":
        t.tamper_read = True
    elif mode == "existing_blob":
        c.blob.path.write_bytes(b"already here")
        c.blob.exists = True
    else:
        setattr(c.blob, mode, True)
    with pytest.raises(PublicationHeld) as error:
        put(*setup)
    assert "fixture diagnostic" not in str(error.value)
    committed, staged = c.blob.commits, c.blob.stage_calls
    t.tamper_read = False
    with pytest.raises(PublicationHeld, match="publication_already_claimed"):
        put(*setup)
    assert (c.blob.commits, c.blob.stage_calls) == (committed, staged)
    if mode in {"ambiguous_create", "bad_claim", "existing_blob"}:
        assert staged == 0 and committed == 0
    if mode == "ambiguous_update":
        assert read_verified(t, p, **options()).etag == E  # exact independent durable read
    else:
        with pytest.raises(PublicationHeld):
            read_verified(t, p, **options())


def test_recovery_after_ack_loss_is_readback_only(setup):
    t, c, p, _ = setup
    c.blob.lost_commit_ack = True
    with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
        put(*setup)
    with pytest.raises(PublicationHeld):
        read_verified(t, p, **options())
    prior = c.blob.stage_calls, c.blob.commits
    assert recover(t, c, p) == read_verified(t, p, **options())
    assert (c.blob.stage_calls, c.blob.commits) == prior


def test_blob_404_does_not_reset_intent(setup):
    t, c, p, _ = setup
    c.blob.fail_commit = True
    with pytest.raises(PublicationHeld):
        put(*setup)
    with pytest.raises(PublicationHeld, match="publication_outcome_unknown"):
        recover(t, c, p)
    with pytest.raises(PublicationHeld, match="publication_already_claimed"):
        put(*setup)
    assert c.blob.commits == 1 and t.replaced == 1


@pytest.mark.parametrize("mode", ["not_owner", "wrong_container", "public_blob", "foreign_key", "link", "short",
                                 "same_length_changed", "bad_size_policy", "revoked_midway"])
def test_policy_source_and_authorization_holds(setup, tmp_path, mode):
    t, c, p, a = setup
    kw = {}
    if mode == "not_owner":
        kw["active_owner"] = lambda *_: 1  # truthy is not an authorization
    elif mode == "wrong_container":
        c.url += "?credential=do-not-echo"
    elif mode == "public_blob":
        c.public = "blob"
    elif mode == "foreign_key":
        p = replace(p, blob_key="https://example.invalid/do-not-echo")
    elif mode == "link":
        link = tmp_path / "link"
        link.symlink_to(a.path)
        a = replace(a, path=link)
    elif mode == "short":
        a.path.write_bytes(b"x" * 10)
    elif mode == "same_length_changed":
        with a.path.open("r+b") as f:
            f.write(b"!")
    elif mode == "bad_size_policy":
        kw["max_bytes"] = 1
    else:
        decisions = iter([True, False])
        kw["active_owner"] = lambda *_: next(decisions)
    with pytest.raises(PublicationHeld) as error:
        put(t, c, p, a, **kw)
    assert c.blob.commits == 0 and not c.blob.exists and not c.blob.path.exists()
    assert t.replaced == 0
    assert "do-not-echo" not in str(error.value)
    if mode not in {"same_length_changed", "revoked_midway"}:
        assert c.blob.stage_calls == 0 and not t.rows and not t.publication_events
    else:
        # These denials reach block staging, but must not seal a receipt or commit a Blob.
        (receipt,) = t.rows.values()
        assert receipt["state"] == "staging" and c.blob.stage_calls > 0
        assert t.publication_events == [("receipt", "staging", receipt["attempt"])]


def test_real_large_fixture_through_local_publication_and_readback(tmp_path):
    path = os.getenv("LV06A_FIXTURE")
    if not path:
        pytest.skip("Set LV06A_FIXTURE to the independently generated >100 MiB file")
    fixture = Path(path)
    assert fixture.is_file() and fixture.stat().st_size > 100 * 1024 * 1024
    t, c, p, a = fixture_for(fixture, tmp_path)
    v = put(t, c, p, a)
    assert v.sha256 == full_hash(fixture) == full_hash(c.blob.path)
    assert c.blob.max_stage_bytes == c.blob.max_read_bytes == CHUNK_BYTES
    assert c.blob.commits == 1


def test_local_60_second_assembly_publication_reconciles_exact_shots(tmp_path):
    fixture = os.getenv("LV05_FIXTURES")
    if not fixture:
        pytest.skip("Set LV05_FIXTURES to the six independently generated 10 s shots")
    from test_long_video_assembly import local, quote, staged
    from long_video_publication_proof import CompletedShot, bind_assembly

    q = quote(n=6, seconds=10)
    shots = tuple(staged(q, i, Path(fixture) / f"fixture-{i:02d}.mp4") for i in range(1, 7))
    attempts = tuple(uid(201 + i) for i in range(6))
    prefix = f"long-videos/{q.project_id}/{q.quote_id}"
    receipts = tuple(
        CompletedShot(q.quote_id, q.quote_digest, q.project_id, q.owner_id, shot.position, attempt,
                      "completed", f"{prefix}/shots/{shot.position:03d}/{attempt}.mp4",
                      f'"shot-{shot.position}"', shot.size_bytes, shot.sha256)
        for shot, attempt in zip(shots, attempts, strict=True)
    )
    table, container = Table(), Container(Blob(tmp_path / "private.mp4"))
    owner = lambda project, user: (project, user) == (q.project_id, q.owner_id)
    with local(q, shots, timeout_s=135) as assembly:
        assert assembly.duration_s == 60
        candidate = bind_assembly(q, attempts, receipts, assembly,
                                  max_input_bytes=25_000_000, max_output_bytes=30_000_000)
        published = put(table, container, candidate, assembly, active_owner=owner)
        assert published == read_verified(table, candidate, **options(active_owner=owner))
        assert published.sha256 == full_hash(assembly.path) == full_hash(container.blob.path)
        local_path = assembly.path
    assert not local_path.exists()
    assert_publication_verified_once(table, container, published)
