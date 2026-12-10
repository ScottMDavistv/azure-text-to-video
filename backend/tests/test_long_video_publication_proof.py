"""Dormant source and export binding; dummy inputs, no cloud, Fal or writes."""

from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest

from long_video_assembly import LocalAssembly
from long_video_plan import QuoteLimits, make_quote
from long_video_publication_proof import CompletedShot, ProofHeld, bind_assembly


def uid(i):
    return str(UUID(int=i))


def hashed(i):
    return sha256(str(i).encode("ascii")).hexdigest()


@pytest.fixture
def evidence():
    q = make_quote({"shots": [{"prompt": "fixture", "duration_s": 5}] * 3}, project_id=uid(1),
                   owner_id=uid(2), quote_id=uid(3), limits=QuoteLimits(60, 8, 1, 900),
                   now=datetime(2026, 1, 1, tzinfo=timezone.utc))
    attempts = tuple(uid(i) for i in (101, 102, 103))
    rows = tuple(CompletedShot(q.quote_id, q.quote_digest, q.project_id, q.owner_id, i, a, "completed",
                               f"long-videos/{q.project_id}/{q.quote_id}/shots/{i:03d}/{a}.mp4",
                               '"fixture-etag"', i * 20, hashed(i)) for i, a in enumerate(attempts, 1))
    a = LocalAssembly(q.quote_id, q.quote_digest, Path("not-opened.mp4"), 230, hashed(10), 15,
                      tuple((row.position, row.size_bytes, row.sha256) for row in rows))
    return q, attempts, rows, a


def bind(*args, **kw):
    return bind_assembly(*args, **{"max_input_bytes": 150, "max_output_bytes": 500, **kw})


def test_canonical_input_binding_is_stable_and_ignores_local_path(evidence):
    q, attempts, rows, a = evidence
    result = bind(*evidence)
    assert (result.quote_id, result.project_id, result.owner_id) == (q.quote_id, q.project_id, q.owner_id)
    assert result.blob_key == f"long-videos/{q.project_id}/{q.quote_id}/final.mp4"
    assert result.size_bytes == a.size_bytes and result.sha256 == a.sha256
    assert result == bind(q, attempts, rows, replace(a, path=Path("also-not-opened.mp4")))
    assert not hasattr(result, "etag") and not hasattr(result, "path")
    moved = bind(q, attempts, (replace(rows[0], etag='"different-version"'), *rows[1:]), a)
    assert moved.source_snapshot_sha256 != result.source_snapshot_sha256


@pytest.mark.parametrize("index,value", [
    (0, {"position": True}), (0, {"position": 2}), (0, {"project_id": uid(12)}),
    (0, {"owner_id": uid(12)}), (0, {"quote_id": uid(12)}),
    (0, {"quote_digest": hashed(99)}), (1, {"attempt_id": uid(101)}),
    (0, {"terminal_state": "accepted"}), (0, {"private_key": "https://example.invalid/clip.mp4"}),
    (0, {"private_key": "../other.mp4"}), (0, {"etag": 'W/"weak"'}), (0, {"etag": '*'}),
    (0, {"size_bytes": True}), (0, {"sha256": "not-a-hash"}),
])
def test_foreign_incomplete_or_unsafe_completed_row_holds(evidence, index, value):
    q, attempts, rows, a = evidence
    changed = tuple(replace(row, **value) if i == index else row for i, row in enumerate(rows))
    with pytest.raises(ProofHeld, match="^publication_shot_unverified$"):
        bind(q, attempts, changed, a)


@pytest.mark.parametrize("kind", ["foreign_attempts", "duplicate_attempt", "truncated", "unordered",
                                   "path_probe", "different_digest", "different_duration",
                                   "source_bytes_exceed_cap", "output_bytes_exceed_cap", "invalid_cap"])
def test_missing_or_changed_binding_does_not_become_eligible(evidence, kind):
    q, attempts, rows, a = evidence
    opts = {}
    if kind == "foreign_attempts":
        attempts = (uid(201), *attempts[1:])
    elif kind == "duplicate_attempt":
        attempts = (attempts[0], attempts[0], attempts[2])
    elif kind == "truncated":
        rows = rows[1:]
    elif kind == "unordered":
        rows = rows[::-1]
    elif kind == "path_probe":
        a = a.path
    elif kind == "different_digest":
        a = replace(a, ordered_bytes=((1, 20, hashed(99)), *a.ordered_bytes[1:]))
    elif kind == "different_duration":
        a = replace(a, duration_s=10)
    elif kind == "source_bytes_exceed_cap":
        opts["max_input_bytes"] = 100
    elif kind == "output_bytes_exceed_cap":
        opts["max_output_bytes"] = 229
    else:
        opts["max_output_bytes"] = True
    with pytest.raises(ProofHeld):
        bind(q, attempts, rows, a, **opts)
