"""R4 cross-branch (ChatGPT verdict, cross-branch High): paid-off holds in the
integrated release. The original pilot request is collected, verified and
settled with every render/paid switch off, no render credential in the
environment and zero submit calls. Settlement readiness is real (not patched).
"""
import os

import pytest

import fal_one_clip
from fal_one_clip import OneClipHeld
from one_clip_receipts import VerifiedCharge, settle_one_clip
from storage import PrivateOneClipWriter
from test_one_clip_collect import Container, clip, pilot_state, run  # noqa: F401 (fixtures)
from test_one_clip_receipts import FixtureSource

RENDER_AND_PAID = ("ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER", "ENABLE_LIVE_VIDEO_RENDERING",
                   "ENABLE_WORKER_CONSUMPTION", "ENABLE_ONE_CLIP_PILOT_READINESS",
                   "ACKNOWLEDGE_PROVIDER_BILLING_RISK", "ENABLE_PAID_STUDIO_REQUESTS",
                   "FAL_KEY", "FAL_API_KEY", "VIDEO_PROVIDER", "VIDEO_RENDER_PROVIDER")
READ_KEYS = ("offline-billing-fixture-not-a-key", "offline-requests-fixture-not-a-key")


@pytest.fixture
def paid_off(monkeypatch):
    for name in RENDER_AND_PAID:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENABLE_ONE_CLIP_SETTLEMENT", "true")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", "stofflinefixture")
    return monkeypatch


def test_collect_verify_settle_with_render_off_and_zero_submits(pilot_state, clip, tmp_path, paid_off):
    args, wire, pilot = pilot_state
    posts_before = sum(c[0] == "POST" for c in wire.calls)
    copy = tmp_path / "r3-a10-paid.mp4"
    copy.write_bytes(clip)
    container = Container()
    collected, _ = run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    assert collected["status"] == "awaiting_verified_charge"
    assert not any(os.environ.get(name) for name in RENDER_AND_PAID)

    jid, pid = pilot["job_id"], pilot["project_id"]
    bill = dict(enabled=True, job_id=jid, project_id=pid, owner_id=pilot["owner_id"],
                jobs_table=args["jobs_table"], finance_table=args["finance_table"],
                submission_table=args["submission_table"], authorize_job=args["authorize_job"],
                artifact_writer=PrivateOneClipWriter(container), read_keys=READ_KEYS,
                source=FixtureSource(VerifiedCharge(jid, pid, "reservation:" + jid, wire.rid,
                                                    "wan/v2.6/text-to-video", "fixture-r4-receipt",
                                                    75, "USD")))
    assert settle_one_clip(**bill)["status"] == "completed"
    # Zero submit calls: pilot_state already forbids building a Fal client or
    # calling submit_once; the wire shows no new POST either.
    assert sum(c[0] == "POST" for c in wire.calls) == posts_before == 1
    assert container.writes == 1


def test_settlement_refuses_if_any_render_switch_or_render_key_is_present(pilot_state, clip, tmp_path,
                                                                          paid_off):
    args, wire, pilot = pilot_state
    copy = tmp_path / "r3-a10-paid.mp4"
    copy.write_bytes(clip)
    container = Container()
    run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    jid, pid = pilot["job_id"], pilot["project_id"]
    for name, value in (("FAL_KEY", "offline-fixture-not-a-key"), ("ENABLE_PAID_FAL_WORKER", "true")):
        paid_off.setenv(name, value)
        bill = dict(enabled=True, job_id=jid, project_id=pid, owner_id=pilot["owner_id"],
                    jobs_table=args["jobs_table"], finance_table=args["finance_table"],
                    submission_table=args["submission_table"], authorize_job=args["authorize_job"],
                    artifact_writer=PrivateOneClipWriter(container), read_keys=READ_KEYS,
                    source=FixtureSource(VerifiedCharge(jid, pid, "reservation:" + jid, wire.rid,
                                                        "wan/v2.6/text-to-video", "r", 75, "USD")))
        # Refused for the right reason: settlement readiness itself says no
        # (settle_one_clip wraps every refusal in one generic message).
        import worker_readiness
        assert worker_readiness.one_clip_readiness("settlement", READ_KEYS)["ready_for_live_execution"] is False
        with pytest.raises(OneClipHeld):
            settle_one_clip(**bill)
        paid_off.delenv(name)
        assert worker_readiness.one_clip_readiness("settlement", READ_KEYS)["ready_for_live_execution"] is True
    assert sum(c[0] == "POST" for c in wire.calls) == 1


def test_integrated_paid_studio_admission_stays_closed(monkeypatch):
    # Behaviour, not constants: every paid switch on, admission still refuses
    # before touching the ledger.
    import uuid
    import duration_policy
    from paid_admission import PaidAdmissionDenied, admit_paid_request

    class NoLedger:
        def __getattr__(self, name):
            raise AssertionError("ledger touched: " + name)
    switches = {name: "true" for name in duration_policy.PAID_SWITCHES}
    with pytest.raises(PaidAdmissionDenied, match="deferred"):
        admit_paid_request(NoLedger(), str(uuid.uuid4()), str(uuid.uuid4()),
                           duration_policy.WAN26_PROFILE, 5, environ=switches)


# --- Cross-branch Medium: receipt-bound, owner-only playback of the pilot ----

from one_clip_owner_playback import read_pilot_for_owner


def _settled(pilot_state, clip, tmp_path, paid_off):
    args, wire, pilot = pilot_state
    copy = tmp_path / "r3-a10-paid.mp4"
    copy.write_bytes(clip)
    container = Container()
    run(args, pilot, source="owner-collected", owner_file=str(copy), container=container)
    jid, pid = pilot["job_id"], pilot["project_id"]
    bill = dict(enabled=True, job_id=jid, project_id=pid, owner_id=pilot["owner_id"],
                jobs_table=args["jobs_table"], finance_table=args["finance_table"],
                submission_table=args["submission_table"], authorize_job=args["authorize_job"],
                artifact_writer=PrivateOneClipWriter(container), read_keys=READ_KEYS,
                source=FixtureSource(VerifiedCharge(jid, pid, "reservation:" + jid, wire.rid,
                                                    "wan/v2.6/text-to-video", "fixture-r4-receipt",
                                                    75, "USD")))
    return args, pilot, container, bill


def _read(args, pilot, container, name_it=True, **changes):
    if name_it and not hasattr(container, "container_name"):
        container.container_name = "oneclip-pilot"   # the real ContainerClient names itself
    kwargs = dict(job_id=pilot["job_id"], project_id=pilot["project_id"], owner_id=pilot["owner_id"],
                  jobs_table=args["jobs_table"], finance_table=args["finance_table"],
                  authorize_job=args["authorize_job"], container=container, pilot=pilot)
    kwargs.update(changes)
    return read_pilot_for_owner(**kwargs)


def test_owner_reads_exact_bytes_only_after_settlement_and_finalization(pilot_state, clip, tmp_path,
                                                                         paid_off):
    import hashlib
    args, pilot, container, bill = _settled(pilot_state, clip, tmp_path, paid_off)
    with pytest.raises(OneClipHeld, match="settled"):
        _read(args, pilot, container)  # collected but not settled yet
    settle_one_clip(**bill)
    result = _read(args, pilot, container)
    assert result["bytes"] == clip and result["sha256"] == hashlib.sha256(clip).hexdigest()
    assert result["receipt_key"] and result["provider_request_id"]


def test_non_owner_and_public_or_tampered_storage_are_refused(pilot_state, clip, tmp_path, paid_off):
    args, pilot, container, bill = _settled(pilot_state, clip, tmp_path, paid_off)
    settle_one_clip(**bill)
    with pytest.raises(OneClipHeld, match="Owner authorization"):
        _read(args, pilot, container, authorize_job=lambda *a: False)
    import uuid
    with pytest.raises(OneClipHeld, match="Not the A10 pilot"):
        _read(args, pilot, container, owner_id=str(uuid.uuid4()))

    class Public(Container):
        def get_container_properties(self):
            return {"public_access": "blob"}
    public = Public()
    public.data = container.data
    with pytest.raises(OneClipHeld, match="Private container"):
        _read(args, pilot, public)
    tampered = Container()
    tampered.data = container.data[:-1] + bytes([container.data[-1] ^ 1])
    with pytest.raises(OneClipHeld, match="integrity"):
        _read(args, pilot, tampered)


def test_playback_refuses_an_unsettled_reservation_even_if_the_row_says_completed(
        pilot_state, clip, tmp_path, paid_off):
    args, pilot, container, bill = _settled(pilot_state, clip, tmp_path, paid_off)
    settle_one_clip(**bill)
    key = "reservation:" + pilot["job_id"]
    finance = args["finance_table"]
    row = dict(finance.rows[next(k for k in finance.rows if k[1] == key)])
    row["state"] = "reserved"
    finance.rows[next(k for k in finance.rows if k[1] == key)] = row
    with pytest.raises(OneClipHeld, match="receipt"):
        _read(args, pilot, container)


def test_studio_api_role_is_not_widened_to_the_pilot_container():
    # A18 round 3 (Q3): the window grants only on its own run-named scopes and the registry. No window
    # grant names videos, VideoJobs, oneclip-pilot or r3-evidence (the old videoContainerName pin is gone).
    import importlib.util
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    code = "\n".join(line for line in (root / "infra" / "roles-private.bicep").read_text().splitlines()
                     if not line.lstrip().startswith("//"))
    for shared in ("'videos'", "VideoJobs", "oneclip-pilot", "r3-evidence"):
        assert shared not in code, shared
    spec = importlib.util.spec_from_file_location("a18_manifest", root / "scripts" / "a18_teardown_manifest.py")
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)
    sub = "11111111-2222-3333-4444-555555555555"
    dev = f"/subscriptions/{sub}/resourceGroups/rg-textvideo-dev"
    plan = manifest.build_plan(sub, "2026-12-04T23:00:00Z", {
        "snapshotSha256": "0" * 64, "ownerIp": "203.0.113.7",
        "rollback": {"oldApi": f"{dev}/providers/Microsoft.App/containerApps/ca-textvideo-api-dev",
                     "oldEnvironment": f"{dev}/providers/Microsoft.App/managedEnvironments/cae-textvideo-dev",
                     "oldJobs": [f"{dev}/providers/Microsoft.App/jobs/caj-textvideo-worker-dev"],
                     "studioOrigin": "https://ca-textvideo-api-dev.example.io"}}, run_id="0123456789ab")
    shared_scopes = {plan["protected"][k].lower() for k in ("videosContainer", "jobsTable", "pilotContainer",
                                                            "evidenceContainer")}
    for grant in plan["grants"].values():
        assert grant["scope"].lower() not in shared_scopes
        assert "r4w0123456789ab" in grant["scope"].lower().replace("-", "") or \
            grant["scope"].endswith("/registries/acrtextvideo1794671698")



# --- ChatGPT re-review R4-09: bound to the exact A10 pilot and receipt ----------

def test_playback_is_bound_to_the_exact_pilot_container_and_request(pilot_state, clip, tmp_path, paid_off):
    import uuid
    args, pilot, container, bill = _settled(pilot_state, clip, tmp_path, paid_off)
    settle_one_clip(**bill)
    with pytest.raises(OneClipHeld, match="Not the A10 pilot"):
        _read(args, pilot, container, project_id=str(uuid.uuid4()))
    other = Container()
    other.data = container.data
    other.container_name = "videos"
    with pytest.raises(OneClipHeld, match="oneclip-pilot"):
        _read(args, pilot, other)
    with pytest.raises(OneClipHeld, match="receipt"):
        _read(args, {**pilot, "request_id": "a-different-provider-request"}, container)
    with pytest.raises(OneClipHeld, match="settled, finalized"):
        _read(args, {**pilot, "sha256": "0" * 64}, container)
    assert _read(args, pilot, container)["provider_request_id"] == pilot["request_id"]


def test_playback_module_says_it_is_a_verification_procedure():
    import one_clip_owner_playback
    assert "OWNER\nVERIFICATION PROCEDURE, not an access boundary" in one_clip_owner_playback.__doc__


def test_every_studio_paid_switch_is_in_the_settlement_inventory():  # re-review R4-13
    import duration_policy
    import worker_readiness
    assert set(duration_policy.PAID_SWITCHES) <= set(worker_readiness.SETTLEMENT_PROHIBITED_SWITCHES)



def test_playback_refuses_a_container_that_does_not_name_itself(pilot_state, clip, tmp_path, paid_off):
    args, pilot, container, bill = _settled(pilot_state, clip, tmp_path, paid_off)
    settle_one_clip(**bill)
    with pytest.raises(OneClipHeld, match="oneclip-pilot"):
        _read(args, pilot, container, name_it=False)
