"""12-26: HappyWan as the long-video model. Ledger policy change, quote terms and text limits, the exact
body and ledger shapes, the activation's model limit, the file check, and adoption. No Azure, no Fal."""
import json
import subprocess
import uuid
from datetime import datetime, timezone

import pytest

import fal_capacity_ledger as L
import ledger_evidence_source as les
import ledger_studio as st
import test_r184_capacity_ledger as base
from fal_capacity_ledger import LedgerRefused, request_digest, spec_digest
from long_video_plan import FAL_HAPPYWAN_ENDPOINT, HAPPYWAN, PlanRejected, QuoteLimits, make_quote
from test_r184_protocol_v3 import H, code
from test_r184_ledger_studio import Api, Rows
from test_r184_owner_preview import KEYS, PreviewWorld
from test_r184_protocol_v3 import ENDPOINT
from ledger_payload_rows import PayloadRows, canonical_payload

KEYS.update(record_render_policy="recordRenderPolicy", revoke_activation="revokeActivation")
R2V = "alibaba/happy-wan/reference-to-video"
NEW = sorted([FAL_HAPPYWAN_ENDPOINT, R2V])


@pytest.fixture
def w():
    return PreviewWorld()


def policy(w, **over):
    return {**w.ledger._scope()["approvedRender"], "endpoints": NEW, **over}


def record(w, doc=None):
    doc = doc or policy(w)
    now = w.ledger._scope()["approvedRender"]
    return w.owner("record_render_policy", "recordRenderPolicy", ["scope"],
                   {"approvedRender": doc, "stopVersion": int(w.acct()["stopVersion"]),
                    "currentPolicyDigest": request_digest("render_policy", now)}, approved_render=doc)


def revoke(w):
    act = w.ledger._activation(w.acct())
    aid = act["RowKey"][len("activation:"):]
    w.owner("revoke_activation", "revokeActivation", ["activation:" + aid],
            {"activationId": aid, "stopVersion": int(w.acct()["stopVersion"])}, activation_id=aid)
    return act


def test_the_policy_changes_only_the_models_and_only_when_nothing_can_send(w):
    before = w.ledger._scope()
    with pytest.raises(LedgerRefused) as e:                       # both stops open
        record(w)
    assert code(e) == "not_idle"
    w.stop()
    with pytest.raises(LedgerRefused) as e:                       # the old key is still active
        record(w)
    assert code(e) == "activation_exists"
    revoke(w)
    out = record(w)
    after = w.ledger._scope()
    assert after["approvedRender"]["endpoints"] == NEW and set(out) == {"policyDigest"}
    assert {k: v for k, v in after.items() if k != "approvedRender"} == \
        {k: v for k, v in before.items() if k != "approvedRender"}
    assert json.loads(w.row("scope")["scope"]) == before                                  # the original row is untouched
    assert json.loads(w.row("renderpolicyhist:0001")["previous"]) == before["approvedRender"]


@pytest.mark.parametrize("over", [{"endpoints": []}, {"endpoints": ["other/model"]}, {"endpoints": NEW[::-1]},
                                  {"egressIps": ["1.2.3.4"]}, {"permissions": ["admin"]}, {"maxLifetimeDays": 90},
                                  {"endpoints": [ENDPOINT]}, {"extra": 1}])
def test_anything_but_a_known_new_model_list_is_refused(w, over):
    w.stop()
    revoke(w)
    with pytest.raises(LedgerRefused) as e:
        record(w, policy(w, **over))
    assert code(e) == "scope_record_invalid" and w.ledger._get("renderpolicy") is None


def test_a_plan_in_progress_blocks_the_change(w):
    w.approve("a1", w.shots(1))
    w.stop()
    revoke(w)
    with pytest.raises(LedgerRefused) as e:
        record(w)
    assert code(e) == "not_idle"


def activate_new(w):
    w.stop()
    old = revoke(w)
    record(w)
    ch = w.challenge("replace")
    w.attest(ch, key=H("n"))
    w.accept_policy()
    vals = w.activation_values(ch, replaces=old["RowKey"])
    w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]], vals,
            challenge_id=ch["challengeId"], replaces=old["RowKey"])


def test_a_changed_policy_needs_its_own_acceptance_before_a_key_is_activated(w):
    w.stop()
    old = revoke(w)
    record(w)
    ch = w.challenge("replace")
    w.attest(ch, key=H("n"))
    with pytest.raises(LedgerRefused) as e:                       # only the old policy was accepted
        w.owner("record_activation", "recordActivation", ["challenge:" + ch["challengeId"]],
                w.activation_values(ch, replaces=old["RowKey"]), challenge_id=ch["challengeId"], replaces=old["RowKey"])
    assert code(e) == "policy_not_accepted"
    with pytest.raises(LedgerRefused) as e:                       # the old key cannot come back under the new policy
        w.accept_policy() and w.accept_policy()
    assert code(e) == "policy_already_accepted"


def test_a_plan_for_a_model_the_key_is_not_activated_for_is_refused_before_any_hold(w):
    activate_new(w)
    act = w.ledger._activation(w.acct())
    assert w.ledger._activated_endpoints(act) == NEW and "dashboard" not in act and w.acct()["format54At"]
    held = w.acct()["exposureNano"]
    with pytest.raises(LedgerRefused) as e:
        w.approve("a9", w.shots(1))                               # a Wan 2.6 plan
    assert code(e) == "activation_mismatch" and w.acct()["exposureNano"] == held


# ------------------------------------------------------------------ quote, body, shapes
def quote(n=12, d=10, brief="", prompt="a red kite", model=HAPPYWAN):
    return make_quote({"model_id": model, "shared_brief": brief,
                       "shots": [{"prompt": f"{prompt} {i}", "duration_s": d} for i in range(n)]},
                      project_id=str(uuid.UUID(int=1)), owner_id=str(uuid.UUID(int=2)),
                      limits=QuoteLimits(120, 12, 1, 1200), now=datetime.now(timezone.utc), model_quotes=True)


def test_twelve_ten_second_shots_with_a_full_length_brief_cost_twelve_dollars():
    q = quote(brief="b" * 3079, prompt="p" * 540)
    assert (q.total_seconds, q.estimated_cents, q.model_endpoint) == (120, 1200, FAL_HAPPYWAN_ENDPOINT)
    shots = st.ledger_shots(q)
    assert {s["shape"] for s in shots} == {"happywan-720p-10s"}
    assert shots[0]["body"] == {"prompt": "b" * 3079 + "\n\n" + "p" * 540 + " 0", "duration": 10, "resolution": "720p",
                                "aspect_ratio": "16:9", "audio": True, "enable_safety_checker": True}


def test_text_limits_are_per_model():
    quote(brief="b" * 9000, prompt="p" * 900)
    for kw in ({"brief": "b" * 10_001}, {"brief": "b" * 9500, "prompt": "p" * 600},
               {"brief": "b" * 2001, "model": "wan26-720p"}):
        with pytest.raises(PlanRejected):
            quote(**kw)


def test_the_shapes_accept_exactly_the_body_and_pin_the_length(w):
    shapes = st.happywan_shapes("https://studio.example")
    w.ledger.shapes = {**w.ledger.shapes, **shapes}
    for d in (5, 10, 15):
        spec = shapes[f"happywan-720p-{d}s"]
        assert spec["billing"]["duration"] == d and spec["units"] == d and spec_digest(spec)
        item = {"shape": f"happywan-720p-{d}s", "endpoint": spec["endpoint"], "specDigest": spec_digest(spec)}
        body = st.shot_body(HAPPYWAN, "x", d)
        def check(b):
            return w.ledger._billing_ok(item, canonical_payload(b)[0])
        assert check(body) is None
        for bad in ({"duration": d + 1}, {"duration": str(d)}, {"duration": None}, {"resolution": "1080p"},
                    {"aspect_ratio": "adaptive"}, {"audio": "yes"}, {"seed": 1}):
            assert check({**body, **bad}) is not None, bad
        assert check({k: v for k, v in body.items() if k != "duration"}) == "billing_mismatch"


@pytest.mark.parametrize("value,rule,ok", [("720p", "string", True), (10, {"type": "integer", "min": 10, "max": 10}, True),
                                           (11, {"type": "integer", "min": 10, "max": 10}, False), (True, "boolean", False),
                                           (10, "string", False), ("10", {"type": "integer", "min": 10, "max": 10}, False),
                                           (10.0, {"type": "number", "min": 1, "max": 20}, False), (10, None, False)])
def test_billing_values_are_exact_strings_or_whole_numbers(value, rule, ok):
    assert L._billing_rule(value, rule) is ok


def test_existing_wan_shapes_keep_their_identity():
    """The live approval history and price rows name these digests; they must not move."""
    assert {k: spec_digest(v)[:16] for k, v in st.pilot_shapes().items()} == WAN_DIGESTS


WAN_DIGESTS = {'wan26-720p-5s': 'e2ecc8c7b2f7e9b9', 'wan26-720p-10s': '9e0aa9260789a502',
               'wan26-720p-15s': 'ec98aee028737158'}


# ------------------------------------------------------------------ the file check
def clip(tmp_path, *, size="1280x720", fps="30", secs="10", codec="libx264", audio=True, extra=()):
    out = tmp_path / f"{uuid.uuid4().hex}.mp4"
    cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={secs}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=duration={secs}"]
    subprocess.run(cmd + ["-c:v", codec, "-preset", "ultrafast", "-pix_fmt", "yuv420p", *extra, str(out)], check=True)
    return out.read_bytes()


@pytest.mark.parametrize("kw", [{}, {"fps": "24"}, {"fps": "60"}, {"audio": False}, {"codec": "libx265"},
                                {"size": "1284x720"}, {"size": "1920x1080"}, {"secs": "10.2"}])
def test_plausible_happywan_files_are_accepted(tmp_path, kw):
    from happywan_media import validate_happywan
    validate_happywan(clip(tmp_path, **kw), duration_s=10)


@pytest.mark.parametrize("kw,why", [({"size": "854x480"}, "size"), ({"size": "720x1280"}, "size"), ({"secs": "8"}, "length"),
                                    ({"fps": "10"}, "frame rate"), ({"codec": "mpeg4"}, "codec")])
def test_wrong_files_are_refused_with_a_reason(tmp_path, kw, why):
    from happywan_media import validate_happywan
    from one_clip_media import ClipMediaRejected
    with pytest.raises(ClipMediaRejected) as e:
        validate_happywan(clip(tmp_path, **kw), duration_s=10)
    assert why in str(e.value)


def test_damaged_files_are_refused(tmp_path):
    from happywan_media import validate_happywan
    from one_clip_media import ClipMediaRejected
    data = clip(tmp_path)
    for bad in (data[: len(data) // 2], b"", b"x" * 5000, data[:4] + b"junk" + data[8:]):
        with pytest.raises(ClipMediaRejected):
            validate_happywan(bad, duration_s=10)


# ------------------------------------------------------------------ approval -> send -> adopt -> join, one run
def test_two_happywan_shots_through_the_real_writer_lane_adopter_and_join(tmp_path, monkeypatch):
    import ledger_adopter as la
    import ledger_adopter_main as lam
    import test_r184_v3_e2e as e
    from hosted_lv_fakes import MemContainer
    from ledger_settlement import settlement_tick
    w, client, _ = e.e2e.__wrapped__(tmp_path, monkeypatch) if hasattr(e.e2e, "__wrapped__") else (None, None, None)
    if w is None:
        pytest.skip("fixture form")
    shapes = {**st.pilot_shapes(), **st.happywan_shapes("https://studio.example")}
    w.ledger.shapes = shapes

    def observe(balance_usd, **_):
        prices = {n: {"unit": "second", "unitPrice": "0.10", "specDigest": spec_digest(s),
                      "estimateNano": int(0.05 * s["units"] * base.USD)} for n, s in shapes.items()}   # half-price launch offer
        return w.publish(w.obs_row(str(int(balance_usd * base.USD)), json.dumps(prices)))
    w.observe = observe
    w.observe(w.current_balance())
    w.recon()
    act = w.ledger._activation(w.acct())
    row = w.table.rows[(w.ledger.pk, act["RowKey"])]
    row.pop("approvedPolicyDigest")                                # an activation from before 5.4
    row["dashboard"] = json.dumps({"endpoints": NEW})
    q = make_quote({"model_id": HAPPYWAN, "shared_brief": "b" * 3000,
                    "shots": [{"prompt": f"offline shot {i}", "duration_s": 5} for i in range(2)]},
                   project_id=str(uuid.UUID(int=1)), owner_id=str(uuid.UUID(int=2)), limits=QuoteLimits(120, 12, 1, 1200),
                   now=w.clock(), quote_id=str(uuid.UUID(int=99)), model_quotes=True)
    table, api = Rows(), Api(w)
    pv = st.preview(api, q, w.clock())
    assert pv["values"]["maxChargeNano"] == str(1 * base.USD)                       # the full list price is held
    assert st.approve(PayloadRows(table, clock=w.clock), api, q, cutoff=pv["cutoff"], confirm=pv["confirm"],
                      owner_token="t")["state"] == "approved"
    clips = [clip(tmp_path, secs="5.1", fps="30"), clip(tmp_path, secs="5", codec="libx265", audio=False)]
    monkeypatch.setattr(e, "ENDPOINT", FAL_HAPPYWAN_ENDPOINT)

    class Fal(e.FalQueue):
        def media(self, url, rid):
            super().media(url, rid)
            return clips[[p["rid"] for p in self.posts].index(rid)]
    fal = Fal()
    monkeypatch.setattr(w, "terminal", lambda rid, _t=w.terminal: _t(rid, endpoint=FAL_HAPPYWAN_ENDPOINT))
    monkeypatch.setattr(w, "bill", lambda rid, usd, _b=w.bill: _b(rid, usd, endpoint=FAL_HAPPYWAN_ENDPOINT))
    box = MemContainer("https://acct.blob.core.windows.net/media", tmp_path / "blobs2")
    adopter, settle, final = client(e.ROLE_ADOPT_LONG, e.ADOPT_OID), e._settle_call(client), None
    for pos in (1, 2):
        report = e._lane(w, client, table, fal)
        assert len(fal.posts) == pos, report
        assert fal.posts[-1]["url"] == "https://queue.fal.run/" + FAL_HAPPYWAN_ENDPOINT
        assert json.loads(fal.posts[-1]["body"])["duration"] == 5
        rid = fal.posts[-1]["rid"]
        fal.states[rid] = "COMPLETED"
        w.terminal(rid)
        w.bill(rid, 0.25)
        settlement_tick(settle, v3=True)
        rc, rep = lam.tick(adopter, fal, box, lambda qid: q, validate=None)
        assert rc == 0 and rep["shots"][-1 if pos == 2 else 0]["state"] == la.ARCHIVED, rep
        final = rep.get("final", final)
    assert final and box.sha(final["blobKey"]) == final["sha256"]
    e._lane(w, client, table, fal)
    assert len(fal.posts) == 2 and w.acct()["exposureNano"] == "0"


# ------------------------------------------------------------------ WorkSpace 12-26 P13 H1: resolution-tier prices
def three():
    """The text-to-video shapes for 10, 15 and 5 seconds: Fal's recorded answer covers exactly these."""
    return {k: v for k, v in st.happywan_shapes("https://studio.example").items() if k in ("happywan-720p-5s", "happywan-720p-10s", "happywan-720p-15s")}


def _hw_prices(unit_price, estimates=None, unit="seconds", shapes=None):
    """The real collector pricing path over a fake Fal: ``estimates`` is a list of totals, or None = not_supported."""
    import test_r184_ledger_evidence_source as t
    shapes = shapes or three()
    n = len(shapes)
    if estimates is None:
        est = {"status": "partial", "confidence": "unavailable", "cost_total": None,
               "items": [{**t._ns_item(i), "endpoint_id": FAL_HAPPYWAN_ENDPOINT} for i in range(n)]}
    else:
        est = {"cost_total": sum(estimates), "items": [
            {"index": i, "endpoint_id": FAL_HAPPYWAN_ENDPOINT, "status": "complete", "error": None, "cost_total": c}
            for i, c in enumerate(estimates)]}
    src = t.source(t.FakePlatform(unit=unit, unit_price=unit_price, estimate=est))
    src.shapes = shapes
    return json.loads(t.by_kind(src.rows(1, 2), "obs")[0]["prices"]), src.diagnostics


def _hold(prices, shape, shots):
    p, spec = prices[shape], three()[shape]
    assert L.valid_price(p, spec) is not None
    return shots * L.shot_bound_nano(spec["units"], p["unitPrice"], p["estimateNano"])


@pytest.mark.parametrize("rate", ["0.05", "0.025", "0.10", "0.1"])
def test_h1_without_an_estimate_a_lower_tier_rate_still_holds_the_full_720p_price(rate):
    prices, diag = _hw_prices(rate)
    assert sorted(diag["listPriced"]) == sorted(three()) and "unpriced" not in diag
    assert _hold(prices, "happywan-720p-10s", 12) == _hold(prices, "happywan-720p-15s", 8) == 12 * base.USD
    assert _hold(prices, "happywan-720p-5s", 1) == base.USD // 2


def test_h1_a_1080p_rate_is_kept_as_the_higher_bound():
    prices, _ = _hw_prices("0.20")
    assert _hold(prices, "happywan-720p-10s", 12) == 24 * base.USD


@pytest.mark.parametrize("rate", ["0.07", "0.01", "0", "0.12", "0.40"])
def test_h1_without_an_estimate_an_unpublished_rate_prices_nothing(rate):
    prices, diag = _hw_prices(rate)
    assert len(prices) == 3 and all(p == les.INVALID_PRICE for p in prices.values())
    assert sorted(diag["unpriced"]) == sorted(three())


def test_h1_an_estimate_never_lowers_the_hold_below_the_list_price_but_may_raise_it():
    names = sorted(three())                                # 10s, 15s, 5s: the order they are sent in
    assert names == ["happywan-720p-10s", "happywan-720p-15s", "happywan-720p-5s"]
    for rate, est in (("0.05", [0.25, 0.375, 0.125]), ("0.05", [0.5, 0.75, 0.25]), ("0.10", [1.0, 1.5, 0.5])):
        prices, diag = _hw_prices(rate, est)
        assert "listPriced" not in diag and _hold(prices, names[0], 12) == 12 * base.USD
    prices, _ = _hw_prices("0.10", [1.5, 2.25, 0.75])
    assert _hold(prices, names[0], 12) == 18 * base.USD


def test_h1_an_unlisted_resolution_or_unit_prices_nothing():
    odd = {k: {**v, "billing": {**v["billing"], "resolution": "4k"}} for k, v in three().items()}
    for prices, _ in (_hw_prices("0.10", shapes=odd), _hw_prices("0.10", unit="requests")):
        assert all(p == les.INVALID_PRICE for p in prices.values())


def test_h1_the_floor_is_the_quotes_own_rate():
    from decimal import Decimal
    from long_video_plan import _MODEL_TERMS
    assert les.TIERED_LIST[FAL_HAPPYWAN_ENDPOINT]["720p"] == Decimal(_MODEL_TERMS[HAPPYWAN][2]) / 100
    assert les._tier_price(st.pilot_shapes()["wan26-720p-5s"]) is None                      # Wan 2.6 pricing is untouched


# ------------------------------------------------------------------ Fal's real answer (P13f, 12-26 18:26Z)
def _live_item(i, total, sub):
    return {"index": i, "endpoint_id": FAL_HAPPYWAN_ENDPOINT, "status": "complete", "error": None, "cost_total": total,
            "cost_subtotal": sub, "percent_discount": "50", "cost_discount": total, "warnings": [], "count": 1}


LIVE = {"status": "complete", "confidence": "exact", "currency": "USD", "pricing": "account",
        "cost_subtotal": "3.000000000", "cost_total": "1.500000000", "items": [
            _live_item(0, "0.500000000", "1.000000000"), _live_item(1, "0.750000000", "1.500000000"),
            _live_item(2, "0.250000000", "0.500000000")]}


def _priced(answer, rate="0.025"):
    import test_r184_ledger_evidence_source as t

    class Fal(t.FakePlatform):
        def __call__(self, method, url, headers, body, timeout):
            if "/pricing/estimate" in url:
                return 200, json.dumps(answer).encode()
            return super().__call__(method, url, headers, body, timeout)
    src = t.source(Fal(unit="seconds", unit_price=rate))
    src.shapes = three()
    return json.loads(t.by_kind(src.rows(1, 2), "obs")[0]["prices"]), src.diagnostics


def test_fals_real_answer_prices_all_three_lengths_at_the_full_list_price():
    prices, diag = _priced(LIVE)
    assert "unpriced" not in diag and "listPriced" not in diag
    sd = {k: spec_digest(v) for k, v in three().items()}
    assert diag["prices"] == {f"happywan-720p-{d}s": ["second", "0.1", base.USD * d // 10, sd[f"happywan-720p-{d}s"]]
                              for d in (5, 10, 15)}
    assert _hold(prices, "happywan-720p-10s", 12) == 12 * base.USD


def test_the_undiscounted_amount_counts_even_above_the_known_list_price():
    raised = {**LIVE, "cost_subtotal": "6.000000000", "items": [
        _live_item(0, "0.500000000", "2.000000000"), _live_item(1, "0.750000000", "3.000000000"),
        _live_item(2, "0.250000000", "1.000000000")]}
    assert _hold(_priced(raised)[0], "happywan-720p-10s", 1) == 2 * base.USD


@pytest.mark.parametrize("field", ["cost_total", "cost_subtotal"])
@pytest.mark.parametrize("bad", ["0.5", "0.50000000", "0.5000000000", "+0.500000000", "-0.500000000", " 0.500000000", "5e-1",
                                 "00.500000000", "NaN", "", "0,500000000", "\u0660.500000000", None, True, [], "0.500000000\n"])
def test_any_other_amount_text_prices_nothing(field, bad):
    items = [dict(x) for x in LIVE["items"]]
    items[0][field] = bad
    prices, diag = _priced({**LIVE, "items": items})
    assert all(p == les.INVALID_PRICE for p in prices.values()) and "prices" not in diag


@pytest.mark.parametrize("change", [{"cost_total": "1.500000001"}, {"cost_total": "1.5"}, {"confidence": "approximate"},
                                    {"status": "partial"}, {"pricing": "public"}, {"currency": "EUR"}])
def test_the_envelope_rules_are_unchanged(change):
    assert all(p == les.INVALID_PRICE for p in _priced({**LIVE, **change})[0].values())


def test_a_subtotal_below_the_total_prices_nothing():
    items = [dict(x) for x in LIVE["items"]]
    items[0]["cost_subtotal"] = "0.400000000"
    assert all(p == les.INVALID_PRICE for p in _priced({**LIVE, "items": items})[0].values())


# ------------------------------------------------------------------ WorkSpace 12-26 (0305eba review) H1 and H3
def _without(d, *keys):
    return {k: v for k, v in d.items() if k not in keys}


@pytest.mark.parametrize("answer", [
    {**LIVE, "cost_subtotal": "6.000000000"},                                      # the reviewer's reproduction
    {**LIVE, "cost_subtotal": "2.999999999"}, {**LIVE, "cost_subtotal": "3.0"}, {**LIVE, "cost_subtotal": None},
    {**LIVE, "cost_subtotal": "x"}, {**LIVE, "cost_subtotal": True},
    _without(LIVE, "cost_subtotal"),                                               # items have it, the envelope does not
    {**LIVE, "items": [_without(LIVE["items"][0], "cost_subtotal")] + LIVE["items"][1:]},
    {**LIVE, "items": [_without(x, "cost_subtotal") for x in LIVE["items"]]}])     # the envelope has it, no item does
def test_h1_inconsistent_or_partly_missing_subtotals_price_nothing(answer):
    prices, diag = _priced(answer)
    assert all(p == les.INVALID_PRICE for p in prices.values())
    assert "prices" not in diag and sorted(diag["unpriced"]) == sorted(three())


def test_h1_with_no_subtotals_at_all_the_list_price_floor_still_holds():
    bare = {**_without(LIVE, "cost_subtotal"), "items": [_without(x, "cost_subtotal") for x in LIVE["items"]]}
    prices, _ = _priced(bare)
    assert _hold(prices, "happywan-720p-10s", 12) == 12 * base.USD


@pytest.mark.parametrize("unit", ["minutes", "minute", "requests", "video", "units", "", "SECONDS"])
def test_h3_an_exact_estimate_with_another_price_unit_prices_and_reports_nothing(unit):
    import test_r184_ledger_evidence_source as t

    class Fal(t.FakePlatform):
        def __call__(self, method, url, headers, body, timeout):
            if "/pricing/estimate" in url:
                return 200, json.dumps(LIVE).encode()
            return super().__call__(method, url, headers, body, timeout)
    src = t.source(Fal(unit=unit, unit_price="0.20"))
    src.shapes = three()
    prices = json.loads(t.by_kind(src.rows(1, 2), "obs")[0]["prices"])
    assert all(p == les.INVALID_PRICE for p in prices.values()) and "prices" not in src.diagnostics


def test_h3_all_six_shapes_are_reported_exactly_as_the_ledger_accepts_them():
    """Wan 2.6 by list price, HappyWan by Fal's estimate, in one tick; one endpoint's failure never reports a part."""
    import test_r184_ledger_evidence_source as t
    shapes = {**st.pilot_shapes(), **three()}

    class Fal(t.FakePlatform):
        hw = LIVE

        def __call__(self, method, url, headers, body, timeout):
            if "/pricing/estimate" in url:
                if FAL_HAPPYWAN_ENDPOINT.encode() in body:
                    return 200, json.dumps(self.hw).encode()
                return 200, json.dumps({"currency": "USD", "pricing": "account", "status": "partial", "confidence": "unavailable",
                                        "cost_total": None, "items": [{**t._ns_item(i), "endpoint_id": ENDPOINT} for i in range(3)]}).encode()
            self.unit_price = "0.025" if "happy-wan" in url else "0.1"
            return super().__call__(method, url, headers, body, timeout)

    def run(fal):
        src = t.source(fal)
        src.shapes = shapes
        return json.loads(t.by_kind(src.rows(1, 2), "obs")[0]["prices"]), src.diagnostics
    prices, diag = run(Fal(unit="seconds"))
    assert set(diag["prices"]) == set(shapes) == set(prices) and "unpriced" not in diag
    for k, (unit, rate, nano, digest) in diag["prices"].items():
        assert prices[k] == {"unit": unit, "unitPrice": rate, "estimateNano": nano, "specDigest": digest}
        assert L.valid_price(prices[k], shapes[k]) is not None and digest == spec_digest(shapes[k])
    bad = Fal(unit="seconds")
    bad.hw = {**LIVE, "items": LIVE["items"][:2] + [{**LIVE["items"][2], "cost_total": "9"}]}
    _, diag = run(bad)
    assert set(diag["prices"]) == set(st.pilot_shapes()) and sorted(diag["unpriced"]) == sorted(three())


# ------------------------------------------------------------------ release review H1: a not_supported answer names no amount
def _ns_prices(item_sub, env_sub, only=None):
    """All items not_supported. ``item_sub`` / ``env_sub``: the cost_subtotal, or ... for a missing field.
    ``only``: put item_sub on this item alone."""
    import test_r184_ledger_evidence_source as t
    n = len(three())
    items = [{**t._ns_item(i), "endpoint_id": FAL_HAPPYWAN_ENDPOINT} for i in range(n)]
    for i, item in enumerate(items):
        if item_sub is not ... and only in (None, i):
            item["cost_subtotal"] = item_sub
    est = {"status": "partial", "confidence": "unavailable", "cost_total": None, "items": items}
    if env_sub is not ...:
        est["cost_subtotal"] = env_sub
    src = t.source(t.FakePlatform(unit="seconds", unit_price="0.10", estimate=est))
    src.shapes = three()
    return json.loads(t.by_kind(src.rows(1, 2), "obs")[0]["prices"]), src.diagnostics


@pytest.mark.parametrize("sub", [..., None])
def test_release_h1_a_clean_not_supported_answer_still_uses_the_list_price(sub):
    prices, diag = _ns_prices(sub, sub)
    assert sorted(diag["listPriced"]) == sorted(three())
    assert _hold(prices, "happywan-720p-10s", 12) == 12 * base.USD


@pytest.mark.parametrize("item_sub,env_sub", [
    ("5.000000000", "15.000000000"), ("5.000000000", "5.000000000"), (5, 15), (5.0, 15.0), (0, 0), ("0.000000000", "0.000000000"),
    ("5.000000000", ...), (..., "5.000000000"), ("5.000000000", None), (None, "5.000000000"), (5, None), (None, 5),
    (None, ...), (..., None),                                                                   # null in one place only
    ("", ""), ("abc", "abc"), (True, True), (False, False), ([], []), ({}, {})])
def test_release_h1_an_amount_or_a_malformed_or_partial_subtotal_prices_nothing(item_sub, env_sub):
    prices, diag = _ns_prices(item_sub, env_sub)
    assert len(prices) == 3 and all(p == les.INVALID_PRICE for p in prices.values())
    assert "listPriced" not in diag


@pytest.mark.parametrize("only", [0, 1, 2])
@pytest.mark.parametrize("sub,env", [("5.000000000", ...), ("5.000000000", None), (None, ...), (None, None)])
def test_release_h1_a_subtotal_on_one_item_only_prices_nothing(only, sub, env):
    prices, _ = _ns_prices(sub, env, only=only)
    assert all(p == les.INVALID_PRICE for p in prices.values())
