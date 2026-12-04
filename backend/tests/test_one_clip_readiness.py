"""BLOCKER2: lane-only readiness for the one-clip pilot. Default off; general readiness unchanged."""
import pytest
from test_one_clip_media import clip  # noqa: F401  (fixture)

import worker_readiness as wr
from fal_one_clip import OneClipHeld

LANE = {"ENABLE_ONE_CLIP_PILOT_READINESS": "true", "ENABLE_FAL_ONE_CLIP": "true", "ENABLE_PAID_FAL_WORKER": "true",
        "ACKNOWLEDGE_PROVIDER_BILLING_RISK": "true", "FAL_KEY": "offline-fixture-not-a-key",
        "AZURE_STORAGE_ACCOUNT": "stofflinefixture"}
OTHER = ("ENABLE_WORKER_CONSUMPTION", "ENABLE_LIVE_VIDEO_RENDERING", "FAL_API_KEY", "VIDEO_PROVIDER",
         "VIDEO_RENDER_PROVIDER", "FAL_MODEL_ID")


@pytest.fixture
def clean(monkeypatch):
    for name in list(LANE) + list(OTHER) + ["ENABLE_ONE_CLIP_SETTLEMENT"]:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_default_not_ready(clean):
    status = wr.one_clip_readiness()
    assert status["ready_for_live_execution"] is False
    with pytest.raises(wr.WorkerNotReadyError):
        wr.require_one_clip_readiness()


def test_ready_only_with_every_lane_condition(clean):
    for name, value in LANE.items():
        clean.setenv(name, value)
    assert wr.one_clip_readiness()["ready_for_live_execution"] is True
    for name in LANE:
        clean.delenv(name)
        assert wr.one_clip_readiness()["ready_for_live_execution"] is False, name
        clean.setenv(name, LANE[name])


@pytest.mark.parametrize("value", ["True", "TRUE", "1", "yes", " true", "true "])
def test_flags_must_be_exactly_true(clean, value):
    for name, v in LANE.items():
        clean.setenv(name, v)
    clean.setenv("ENABLE_ONE_CLIP_PILOT_READINESS", value)
    assert wr.one_clip_readiness()["ready_for_live_execution"] is False


@pytest.mark.parametrize("generic", ["ENABLE_WORKER_CONSUMPTION", "ENABLE_LIVE_VIDEO_RENDERING"])
def test_generic_paid_paths_must_stay_off(clean, generic):
    for name, v in LANE.items():
        clean.setenv(name, v)
    clean.setenv(generic, "true")
    assert wr.one_clip_readiness()["ready_for_live_execution"] is False


def test_general_worker_readiness_still_hard_blocked(clean):
    for name, v in LANE.items():
        clean.setenv(name, v)
    for name in ("ENABLE_WORKER_CONSUMPTION", "ENABLE_LIVE_VIDEO_RENDERING"):
        clean.setenv(name, "true")
    status = wr.worker_readiness()
    assert status["ready_for_live_execution"] is False and status["durable_cost_enforcement"] is False
    with pytest.raises(wr.WorkerNotReadyError):
        wr.require_worker_readiness()


def test_real_readiness_gates_the_one_clip_worker(clean):
    """No monkeypatched readiness: without the lane flag zero calls; with it exactly one POST."""
    from budgeted_worker_service import process_one_clip_job
    from one_clip_fixtures import context
    args, wire = context(clean)
    clean.setattr("fal_one_clip.require_one_clip_readiness", wr.require_one_clip_readiness)
    for name, v in LANE.items():
        if name != "ENABLE_ONE_CLIP_PILOT_READINESS":
            clean.setenv(name, v)
    with pytest.raises(OneClipHeld):
        process_one_clip_job(**args)
    assert wire.calls == []
    clean.setenv("ENABLE_ONE_CLIP_PILOT_READINESS", "true")
    wire.status = {"request_id": wire.rid, "status": "IN_PROGRESS"}
    assert process_one_clip_job(**args)["status"] == "provider_pending"
    assert [c[0] for c in wire.calls] == ["POST", "GET"]


def test_one_clip_code_never_uses_general_readiness():
    from pathlib import Path
    root = Path(wr.__file__).parent
    for name in ("fal_one_clip.py", "one_clip_receipts.py", "one_clip_pilot_cli.py"):
        text = (root / name).read_text()
        assert "require_worker_readiness" not in text, name


# R4: settlement has its own switch; every render/paid switch stays off.
SETTLE = {"ENABLE_ONE_CLIP_SETTLEMENT": "true", "AZURE_STORAGE_ACCOUNT": "stofflinefixture"}
KEYS = ("offline-billing-fixture-not-a-key", "offline-requests-fixture-not-a-key")


def test_settlement_role_needs_billing_key_not_render_key(clean):
    for name, v in SETTLE.items():
        clean.setenv(name, v)
    assert wr.one_clip_readiness("settlement", KEYS)["ready_for_live_execution"] is True
    assert wr.one_clip_readiness("worker")["ready_for_live_execution"] is False      # no render key
    assert wr.one_clip_readiness("settlement", (KEYS[0], ""))["ready_for_live_execution"] is False
    assert wr.one_clip_readiness("settlement")["ready_for_live_execution"] is False   # keys must be passed
    clean.setenv("FAL_KEY", "offline-fixture-not-a-key")                              # render key is no substitute
    assert wr.one_clip_readiness("settlement", (KEYS[0], ""))["ready_for_live_execution"] is False
    with pytest.raises(ValueError):
        wr.one_clip_readiness("admin")


def test_settlement_readiness_ignores_key_variables_in_the_environment(clean):
    """The read keys are passed in memory only; env values are not a substitute."""
    for name, v in SETTLE.items():
        clean.setenv(name, v)
    clean.setenv("FAL_BILLING_KEY", KEYS[0])
    clean.setenv("FAL_REQUESTS_KEY", KEYS[1])
    assert wr.one_clip_readiness("settlement")["ready_for_live_execution"] is False
    for bad in (None, [KEYS[0], KEYS[1]], (KEYS[0],), (KEYS[0], KEYS[1], "x"), (KEYS[0], 7)):
        assert wr.one_clip_readiness("settlement", bad)["ready_for_live_execution"] is False


def test_real_readiness_owner_settlement_without_render_key(clean, clip):
    """Reviewer reproduction: billing-only owner settlement must not hold on a missing FAL_KEY."""
    from one_clip_fixtures import context
    import one_clip_settle_cli as settle_cli
    from finance_controls import load
    from test_one_clip_r3_fixes import billing_event, platform_for, settle_deps
    from storage import PrivateOneClipWriter
    from test_one_clip_media import Container, Download
    from budgeted_worker_service import process_one_clip_job
    args, wire = context(clean)
    for name, v in LANE.items():
        clean.setenv(name, v)
    clean.setattr("fal_one_clip.require_one_clip_readiness", wr.require_one_clip_readiness)
    clean.setattr("worker_readiness.require_one_clip_readiness", wr.require_one_clip_readiness)
    writer = PrivateOneClipWriter(Container())
    args.update(artifact_writer=writer, media_session=Download(clip))
    process_one_clip_job(**args)                                   # worker run, with the render key
    from one_clip_fixtures import settlement_env
    settlement_env(clean)                                           # owner step: render off, read keys only
    clean.delenv("FAL_BILLING_KEY", raising=False)
    clean.delenv("FAL_REQUESTS_KEY", raising=False)
    platform = platform_for(args, wire.rid, [billing_event(wire.rid)])
    out = settle_cli.settle(args["job_id"], args["project_id"], args["owner_id"], enable_settlement=True,
                            deps=settle_deps(args, {"artifact_writer": writer}, platform))
    assert out == {"status": "completed", "replayed": False}
    assert load(args["finance_table"], "reservation:" + args["job_id"])["actualCents"] == 50


@pytest.mark.parametrize("case", ["no_requests_key", "same_key_twice", "billing_is_render_key", "requests_is_render_key"])
def test_settlement_needs_two_distinct_read_keys_neither_a_render_key(clean, case):
    for name in ("FAL_BILLING_KEY", "FAL_REQUESTS_KEY", "FAL_KEY"):
        clean.delenv(name, raising=False)
    for name, v in SETTLE.items():
        clean.setenv(name, v)
    assert wr.one_clip_readiness("settlement", KEYS)["ready_for_live_execution"] is True
    keys = KEYS
    if case == "no_requests_key":
        keys = (KEYS[0], "")
    if case == "same_key_twice":
        keys = (KEYS[0], KEYS[0])
    if case == "billing_is_render_key":
        clean.setenv("FAL_KEY", KEYS[0])
    if case == "requests_is_render_key":
        clean.setenv("FAL_KEY", KEYS[1])
    assert wr.one_clip_readiness("settlement", keys)["ready_for_live_execution"] is False


def test_settle_cli_production_deps_require_two_distinct_keys(clean):
    import one_clip_settle_cli as settle_cli
    for billing, req in (("b", ""), ("", "r"), ("same", "same")):
        with pytest.raises(RuntimeError):
            settle_cli.production_deps(billing, req)



@pytest.mark.parametrize("name", ["ENABLE_FAL_ONE_CLIP", "ENABLE_PAID_FAL_WORKER", "FAL_KEY", "FAL_API_KEY",
                                  "ENABLE_LIVE_VIDEO_RENDERING", "ENABLE_WORKER_CONSUMPTION"])
def test_settlement_refuses_any_render_switch_or_render_credential(clean, name):
    """R4 (ChatGPT cross-branch High): settle the original request with rendering fully off."""
    for key, v in SETTLE.items():
        clean.setenv(key, v)
    assert wr.one_clip_readiness("settlement", KEYS)["ready_for_live_execution"] is True
    clean.setenv(name, "true" if name.startswith("ENABLE") else "offline-fixture-not-a-key")
    assert wr.one_clip_readiness("settlement", KEYS)["ready_for_live_execution"] is False


# --- ChatGPT re-review R4-13: every prohibited switch, checked on its own -------
import worker_readiness as _wr

_KEYS = ("offline-billing-fixture-not-a-key", "offline-requests-fixture-not-a-key")


def _clean_settlement(monkeypatch):
    for name in (_wr.SETTLEMENT_PROHIBITED_SWITCHES + _wr.SETTLEMENT_PROHIBITED_CREDENTIALS
                 + _wr.SETTLEMENT_PROVIDER_SETTINGS):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ENABLE_ONE_CLIP_SETTLEMENT", "true")
    monkeypatch.setenv("AZURE_STORAGE_ACCOUNT", "stofflinefixture")


def test_clean_settlement_process_is_ready(monkeypatch):
    _clean_settlement(monkeypatch)
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is True


@pytest.mark.parametrize("name", _wr.SETTLEMENT_PROHIBITED_SWITCHES)
@pytest.mark.parametrize("value", ["true", "1", "yes", "TRUE"])
def test_each_prohibited_switch_blocks_settlement(monkeypatch, name, value):
    _clean_settlement(monkeypatch)
    monkeypatch.setenv(name, value)
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is False


@pytest.mark.parametrize("name", _wr.SETTLEMENT_PROHIBITED_CREDENTIALS)
@pytest.mark.parametrize("value", ["offline-fixture-not-a-key", ""])
def test_each_render_credential_blocks_settlement(monkeypatch, name, value):
    _clean_settlement(monkeypatch)
    monkeypatch.setenv(name, value)  # present at all, even empty, blocks
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is False


@pytest.mark.parametrize("name", _wr.SETTLEMENT_PROVIDER_SETTINGS)
def test_a_live_provider_setting_blocks_settlement(monkeypatch, name):
    _clean_settlement(monkeypatch)
    monkeypatch.setenv(name, "fal")
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is False
    monkeypatch.setenv(name, "disabled")
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is True


def test_explicit_false_counts_as_off(monkeypatch):
    _clean_settlement(monkeypatch)
    for name in _wr.SETTLEMENT_PROHIBITED_SWITCHES:
        monkeypatch.setenv(name, "false")
    assert _wr.one_clip_readiness("settlement", _KEYS)["ready_for_live_execution"] is True
