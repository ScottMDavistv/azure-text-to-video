"""LV-17 covers the real API-to-export components with synthetic ports only."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
import os
from pathlib import Path
from uuid import uuid4

import pytest
from azure.core.exceptions import ResourceNotFoundError

import long_video_attempt_journal as journal
import long_video_cancel as cancellation
from long_video_publication_proof import bind_assembly
from long_video_publisher import PublicationHeld
import long_video_settlement as settlement
from long_video_source import ShotSourceBinding, ShotSourceReceipt, SourceHeld, stage_original
from test_long_video_assembly import local, run
from test_long_video_offline_acceptance import OTHER_HEADERS, OWNER_HEADERS, _approve, harness  # noqa: F401
from test_long_video_publisher import assert_publication_verified_once, full_hash, put
from test_long_video_quote import OWNER, PROJECT
from test_long_video_replay import restore
from test_long_video_settlement import finance
from test_long_video_source import Blob, ETAG, TARGET, Table, opts
from test_one_clip_billing_source import captures, event


MAX_INPUT = 25_000_000
MAX_OUTPUT = 30_000_000
PALETTE = ("2354aa", "a53430", "11805c", "6d3690", "924617", "1d667a")


def owner(pid, uid, *_):
    return (pid, uid) == (PROJECT, OWNER)


def exact_window(instant):
    return {"clock": lambda: instant, "deadline": instant + timedelta(seconds=20)}


class DummySources:
    """An independent, dummy-only source receipt ledger and separate Blob view."""

    url = TARGET

    def __init__(self):
        self.attestations, self.objects = {}, {}
        self.blob_reads = []

    def archive(self, obs, raw):
        key = f"long-videos/{obs.project_id}/{obs.quote_id}/shots/{obs.position:03d}/{obs.attempt_id}.mp4"
        b = ShotSourceBinding(obs.project_id, obs.owner_id, obs.quote_id, obs.quote_digest,
                              obs.position, obs.attempt_id, obs.request_id, obs.observed_at, self.url, key)
        receipt = ShotSourceReceipt(b, ETAG, len(raw), sha256(raw).hexdigest())
        assert key not in self.objects and b not in self.attestations
        self.attestations[b] = receipt
        self.objects[key] = Blob(key, raw, obs.attempt_id)
        return key

    def attest(self, binding):
        return self.attestations.get(binding)

    def get_container_properties(self, **kw):
        opts(kw)
        return {"public_access": None}

    def get_blob_client(self, path):
        self.blob_reads.append(path)
        if path not in self.objects:
            raise ResourceNotFoundError()
        return self.objects[path]


class Lane:
    """Test-only composition, no deployed worker, cloud or provider clients."""

    def __init__(self, harness, temp):
        self.client, self.storage, self.published, self.exports = harness
        self.url, self.q = _approve(self.client, self.storage)
        self.approved = datetime.fromisoformat(
            self.storage["finance"].records[f"long-reservation:{self.q.quote_id}"]["approvedAt"])
        self.temp = temp
        self.sources = DummySources()
        self.fixture_submissions = []
        self.paths = []
        self.assembly_entered = False

    @property
    def table(self):
        return self.storage["finance"]

    def restart(self):
        self.storage["finance"] = restore(self.table, self.temp / "finance-snapshot.json")

    def scoped(self, position):
        return dict(project=PROJECT, owner=OWNER, quote_id=self.q.quote_id, position=position)

    def starts_at(self, position):
        return self.approved + timedelta(seconds=1 + 100 * (position - 1))

    def claim(self, position):
        return journal.claim_original(self.table, **self.scoped(position), may_claim=owner,
                                      **exact_window(self.starts_at(position)))

    def status(self, position):
        return journal.read_original(self.table, **self.scoped(position), may_read=owner)

    def fake_accept(self, attempt, position):
        # The synthetic substitution cannot send anything. Model one accepted
        # request by an external service, followed by independent in-process proof.
        req = str(uuid4())
        assert all(s.attempt_id != attempt["attempt_id"] for s in self.fixture_submissions)
        seen = self.starts_at(position) + timedelta(seconds=4)
        a = journal.ServerObservation(
            PROJECT, OWNER, self.q.quote_id, self.q.quote_digest, position,
            attempt["attempt_id"], req, seen.isoformat(), "accepted",
        )
        self.fixture_submissions.append(a)
        return a

    def record(self, o, expected):
        return journal.record_observation(
            self.table, o, may_record=owner, attest=lambda item: item == expected,
            **exact_window(datetime.fromisoformat(expected.observed_at)),
        )

    def finish(self, position, raw):
        attempt = self.claim(position)
        assert attempt["state"] == "intent_unconfirmed"
        a = self.fake_accept(attempt, position)
        self.restart()  # New table handle after intent, before acceptance read-back.
        assert self.status(position) == attempt and not self.status(position)["automatic_retry_allowed"]
        with pytest.raises(journal.AttemptHeld, match="^attempt_slot_already_claimed$"):
            self.claim(position)
        assert self.record(a, a)["state"] == "accepted"
        self.restart()  # New handle after acceptance.
        accepted = self.status(position)
        assert accepted["state"] == "accepted" and accepted["attempt_id"] == attempt["attempt_id"]
        assert a.request_id not in str(accepted)
        assert self.record(a, a) == accepted and not self.table.calls
        terminal = replace(a, outcome="completed",
                           observed_at=(self.starts_at(position) + timedelta(seconds=45)).isoformat())
        assert self.record(terminal, terminal)["state"] == "terminal"
        self.restart()  # Restore exact journal, not an in-memory terminal state.
        assert self.status(position)["outcome"] == "completed"
        start = self.starts_at(position)
        req, bill = captures(start, a.request_id, [event(start, a.request_id, quantity=10)])
        expected = {"state": "settled", "quote_id": self.q.quote_id, "position": position,
                    "actual_cents": 100, "billed_seconds": 10, "all_original_shots_settled": position == 6,
                    "submission_authorized": False, "automatic_retry_allowed": False}
        assert settlement.settle_original(
            self.table, **self.scoped(position), request_capture=req, billing_capture=bill,
            **exact_window(start + timedelta(seconds=71)),
        ) == expected
        self.restart()
        assert settlement.read_settlement(self.table, **self.scoped(position)) == expected
        assert settlement.settle_original(
            self.table, **self.scoped(position), request_capture=None, billing_capture=None,
            **exact_window(start + timedelta(seconds=71)),
        ) == expected
        assert not self.table.calls
        self.paths.append(self.sources.archive(terminal, raw))

    def export(self):
        # Caller is still the trusted test fixture. Production needs durable
        # whole-plan/cancellation admission at the output commit boundary.
        with ExitStack() as stack:
            staged, proofs = [], []
            for position in range(1, len(self.q.shots) + 1):
                q, verified, shot = stack.enter_context(stage_original(
                    Table(self.table), self.sources, **self.scoped(position), target=self.sources.url,
                    active_owner=owner, read_attestation=self.sources.attest,
                    max_bytes=MAX_INPUT, timeout_s=15,
                ))
                assert q == self.q
                staged.append(shot)
                proofs.append(verified)
            self.assembly_entered = True
            with local(self.q, tuple(staged), timeout_s=135) as assembly:
                assert assembly.duration_s == 60
                candidate = bind_assembly(
                    self.q, tuple(p.attempt_id for p in proofs), tuple(proofs), assembly,
                    max_input_bytes=MAX_INPUT, max_output_bytes=MAX_OUTPUT,
                )
                if cancellation.read_cancellation(self.table, project=PROJECT, owner=OWNER,
                                                  quote_id=self.q.quote_id, may_read=owner)["state"] != "not_cancelled":
                    raise SourceHeld("source_plan_cancelled")
                result = put(self.published, self.exports, candidate, assembly, active_owner=owner)
                assert result.sha256 == full_hash(assembly.path)
                with pytest.raises(PublicationHeld, match="publication_already_claimed"):
                    put(self.published, self.exports, candidate, assembly, active_owner=owner)
                self.storage["published"][(PROJECT, OWNER, self.q.quote_id)] = candidate
            return result

    def assert_no_export(self):
        response = self.client.get(self.url + "/export", headers=OWNER_HEADERS)
        assert response.status_code == 404 and response.headers["content-type"].startswith("application/json")
        assert not self.storage["published"] and not self.exports.blob.path.exists()
        assert (self.published.created, self.published.replaced, self.exports.blob.commits) == (0, 0, 0)


@pytest.fixture
def source_media():
    fixture_path = os.getenv("LV05_FIXTURES")
    if not fixture_path:
        pytest.skip("Requires the six LV05 ten-second fixtures")
    media = tuple((Path(fixture_path) / f"fixture-{i:02d}.mp4").read_bytes() for i in range(1, 7))
    assert len({sha256(data).digest() for data in media}) == 6
    return media


def verify_order(path):
    # Decode the complete image timeline, including every cut, of the exact MP4
    # returned by the route. Sample the background to avoid the fixture labels.
    rgb = run("-protocol_whitelist", "file", "-i", path, "-map", "0:v", "-vf",
              "crop=12:12:4:4,scale=1:1,format=rgb24", "-f", "rawvideo", "-")
    assert len(rgb) == 60 * 24 * 3
    palette = tuple(bytes.fromhex(c) for c in PALETTE)
    for index in range(60 * 24):
        expected = palette[index // (10 * 24)]
        assert all(abs(v - p) < 14 for v, p in zip(rgb[index * 3:index * 3 + 3], expected, strict=True))


def test_lv17_six_journaled_originals_settle_and_deliver_once(harness, tmp_path, source_media):
    lane = Lane(harness, tmp_path)
    assert finance(lane.table) == (0, 600, 0, 60)
    for position, raw in enumerate(source_media, 1):
        lane.finish(position, raw)
        assert finance(lane.table) == (100 * position, 600 - 100 * position,
                                       10 * position, 60 - 10 * position)
        lane.assert_no_export()
    assert len({x.request_id for x in lane.fixture_submissions}) == 6
    assert len({x.attempt_id for x in lane.fixture_submissions}) == 6
    assert sum(k.startswith("long-original-request:") for k in lane.table.records) == 6
    result = lane.export()
    assert lane.sources.blob_reads == lane.paths and not lane.table.calls
    assert_publication_verified_once(lane.published, lane.exports, result)
    full = lane.client.get(lane.url + "/export", headers=OWNER_HEADERS)
    assert full.status_code == 200 and full.headers["content-type"] == "video/mp4"
    assert full.headers["cache-control"] == "private, no-store"
    assert len(full.content) == result.size_bytes and sha256(full.content).hexdigest() == result.sha256
    out = tmp_path / "exact-own-download.mp4"
    out.write_bytes(full.content)
    verify_order(out)
    span = lane.client.get(lane.url + "/export", headers={**OWNER_HEADERS, "Range": "bytes=18-29"})
    assert span.status_code == 206 and span.content == full.content[18:30]
    assert span.headers["content-range"] == f"bytes 18-29/{result.size_bytes}"
    reads = len(lane.exports.names)
    for headers, status in (({}, 401), (OTHER_HEADERS, 403)):
        refused = lane.client.get(lane.url + "/export", headers=headers)
        assert refused.status_code == status and refused.headers["content-type"].startswith("application/json")
    assert reads == len(lane.exports.names)
    assert lane.client.post(lane.url + "/submit", headers=OWNER_HEADERS).status_code == 404


def test_lv17_lost_acceptance_never_retries_claim_or_reaches_storage(harness, tmp_path):
    lane = Lane(harness, tmp_path)
    initial = lane.claim(1)
    lane.fake_accept(initial, 1)  # The reply is lost before we can prove acceptance.
    lane.restart()
    assert lane.status(1) == initial and initial["automatic_retry_allowed"] is False
    for position, code in ((1, "attempt_slot_already_claimed"), (2, "attempt_wait_for_previous")):
        with pytest.raises(journal.AttemptHeld, match=f"^{code}$"):
            lane.claim(position)
    with pytest.raises(SourceHeld, match="^source_attempt_unverified$"):
        lane.export()
    assert not lane.assembly_entered and not lane.sources.blob_reads and not lane.table.calls
    assert finance(lane.table) == (0, 600, 0, 60) and len(lane.fixture_submissions) == 1
    lane.assert_no_export()


def test_lv17_cancel_after_two_shots_preserves_two_clips_and_unknown_hold(harness, tmp_path):
    lane = Lane(harness, tmp_path)
    lane.finish(1, b"synthetic first already archived")
    lane.finish(2, b"synthetic second already archived")
    a = lane.claim(3)
    lane.fake_accept(a, 3)  # Outcome unknown: keep the third reservation untouched.
    lane.restart()
    cancelled = cancellation.cancel_original(
        lane.table, project=PROJECT, owner=OWNER, quote_id=lane.q.quote_id, may_cancel=owner,
        **exact_window(lane.starts_at(3) + timedelta(seconds=6)),
    )
    assert (cancelled["released_cents"], cancelled["released_seconds"]) == (300, 30)
    lane.restart()
    with pytest.raises(journal.AttemptHeld, match="^attempt_parent_cancelled$"):
        lane.claim(4)
    with pytest.raises(SourceHeld, match="^source_plan_cancelled$"):
        lane.export()
    assert len(lane.sources.objects) == 2 and not lane.assembly_entered and not lane.sources.blob_reads
    assert finance(lane.table) == (200, 100, 20, 10) and len(lane.fixture_submissions) == 3
    lane.assert_no_export()


@pytest.mark.parametrize("sabotage", ["missing", "wrong_same_length"])
def test_lv17_bad_late_source_never_publishes_partial_result(harness, tmp_path, source_media, sabotage):
    lane = Lane(harness, tmp_path)
    # Legitimate ISO BMFF padding makes two valid ten-second files equal in
    # bytes. Give the correct bytes to the independent receipt first.
    length = max(len(source_media[4]), len(source_media[5])) + 16

    def padded(data):
        tail = length - len(data)
        return data + tail.to_bytes(4, "big") + b"free" + bytes(tail - 8)

    for i, raw in enumerate(source_media, 1):
        lane.finish(i, padded(raw) if i == 5 else raw)
    wrong = lane.paths[4]
    if sabotage == "missing":
        del lane.sources.objects[wrong]
        code = "source_storage_unverified"
    else:
        lane.sources.objects[wrong].raw = padded(source_media[5])
        code = "source_hash_mismatch"
    with pytest.raises(SourceHeld, match=f"^{code}$"):
        lane.export()
    assert not lane.assembly_entered and lane.sources.blob_reads == lane.paths[:5]
    assert finance(lane.table) == (600, 0, 60, 0) and len(lane.fixture_submissions) == 6
    lane.assert_no_export()
