"""A synthetic 12 x 10 s plan with a long brief, in the shape Studio sends, through the real API quote route and the real
ledger wire. Offline: no Fal, no Azure."""
import functools
import json
from pathlib import Path

import pytest

import ledger_studio
from long_video_plan import HAPPYWAN, QuoteLimits, make_quote
from test_long_video_hosted import OWNER_H, PROJECT, world  # noqa: F401
from test_r522_ledger_split import split  # noqa: F401

HERE = Path(__file__).parent
PLAN = json.loads((HERE / "data_happywan_plan.json").read_text(encoding="utf-8"))
ENDPOINT = "alibaba/happy-wan/text-to-video"


def quote():
    import uuid
    from datetime import datetime, timezone
    return make_quote(PLAN, project_id=str(uuid.UUID(int=1)), owner_id=str(uuid.UUID(int=2)),
                      limits=QuoteLimits(120, 12, 1, 1200), now=datetime(2026, 12, 27, tzinfo=timezone.utc),
                      quote_id=str(uuid.UUID(int=99)), model_quotes=True)


def test_the_live_quote_route_accepts_it_as_twelve_dollars(split, monkeypatch):
    monkeypatch.setenv("ENABLE_V51_LONG_VIDEO_MODEL_QUOTES", "true")
    monkeypatch.setenv("V50_LONG_VIDEO_MAX_TOTAL_SECONDS", "120")
    monkeypatch.setenv("V50_LONG_VIDEO_MAX_SHOTS", "12")
    monkeypatch.setenv("V50_LONG_VIDEO_MAX_CENTS", "1200")
    got = split.client.post(f"/projects/{PROJECT}/long-video/quotes", json=PLAN, headers=OWNER_H)
    assert got.status_code == 201, got.text
    q = got.json()
    assert q["estimated_cents"] == 1200
    assert ENDPOINT in json.dumps(q) and "reference-to-video" not in json.dumps(q)


def test_twelve_ordered_ten_second_text_only_requests_to_text_to_video():
    q = quote()
    assert q.model_id == HAPPYWAN and q.model_endpoint == ENDPOINT and q.total_seconds == 120 and q.estimated_cents == 1200
    wire = ledger_studio.ledger_shots(q)
    assert [s["logicalShotId"][-3:] for s in wire] == [f"{i:03d}" for i in range(1, 13)]
    assert {s["shape"] for s in wire} == {"happywan-720p-10s"}
    assert ledger_studio.happywan_shapes()["happywan-720p-10s"]["endpoint"] == ENDPOINT
    for sent, shot in zip(wire, PLAN["shots"]):
        body = sent["body"]
        assert set(body) == {"prompt", "duration", "resolution", "aspect_ratio", "audio", "enable_safety_checker"}     # nothing else: no image or reference
        assert body["prompt"] == PLAN["shared_brief"] + "\n\n" + shot["prompt"]
        assert (body["duration"], body["resolution"], body["aspect_ratio"]) == (10, "720p", "16:9") and type(body["duration"]) is int


# ------------------------------------------------------------------ P13j -LargeInputs
def large_prog():
    text = (HERE.parent.parent / "deploy/r184/p13j_final_receipt.ps1").read_text()
    return text.split("$LargeProg = @'\n", 1)[1].split("\n'@", 1)[0]


def test_the_large_input_program_changes_only_the_input_cap(monkeypatch, capsys):
    """The exact program text of the script, with the real entry point; only the join itself is a recorder."""
    import happywan_media
    import ledger_adopter as la
    import ledger_adopter_main as m
    from ledger_client import COMMITTED, REFUSED, Outcome
    seen = []

    def recorder(client, container, q, project, **kw):
        seen.append((q, project, kw))
        return {"blobKey": "k", "blobEtag": '"e"', "sizeBytes": 1, "sha256": "0" * 64}

    class Ledger:                                   # 5.3: the same entry point also records the receipt
        recorded = []

        def read(self, kind, body):
            return Outcome(REFUSED, code="not_found")

        def command(self, name, args):
            self.recorded.append((name, args["approval_id"], args["blob_key"]))
            return Outcome(COMMITTED, result={"recorded": True})
    ledger = Ledger()
    monkeypatch.setattr(la, "assemble_complete", recorder)
    monkeypatch.setitem(m.assemble_only.__kwdefaults__, "assemble", recorder)
    ran = []
    monkeypatch.setattr(m, "main", lambda argv: ran.append(argv) or m.assemble_only(
        ledger, "box", lambda i: type("Q", (), {"project_id": "p", "quote_id": i})(), argv[1])[0])
    monkeypatch.setattr("sys.argv", ["-c", "qid"])
    with pytest.raises(SystemExit) as e:
        exec(large_prog(), {})
    assert e.value.code == 0 and ran == [["assemble", "qid"]]
    assert [kw for _, _, kw in seen] == [{"max_input_bytes": 12 * happywan_media.MAX_BYTES}]
    assert ledger.recorded == [("record_final", "qid", "k")]
    assert functools.partial is type(m.assemble_only.__kwdefaults__["assemble"])
