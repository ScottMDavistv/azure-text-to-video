"""R205 to R212, R244: the API's addresses for the Fal keys page, with every request and answer held to the gateway's shapes.
Behind them the real writer, client and key service of test_v55_key_path."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

import json
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import fal_key_routes as routes
import long_video_routes as lv
from fal_capacity_ledger import ROLE_API, ROLE_COLLECT
from fal_key_service.service import Refused
from ledger_key_names import ENTRIES, KEY_REFUSALS, PURPOSES
from studio_durable_gateway import app as gateway, fal_keys
from test_v55_key_path import FP, KEY, Path, packet
from test_v55_key_versions import JOBS, OWNER, RUN, V

RECORD = {"id": JOBS["clip"] + "/executions/" + RUN["clip"], "name": RUN["clip"], "status": "Failed", "startTime": "2027-01-01T10:00:00+00:00", "endTime": "2027-01-01T11:00:00+00:00"}
PROJECT = "00000000-0000-4000-8000-000000000002"


class Answer:
    def __init__(self, status, doc):
        self.status_code, self.doc = status, doc

    def json(self):
        if isinstance(self.doc, Exception):
            raise self.doc
        return self.doc


@pytest.fixture
def s(monkeypatch):
    p = Path(monkeypatch)
    monkeypatch.setenv("STUDIO_FAL_KEYS", "1")
    monkeypatch.setenv("FAL_KEY_SERVICE_URL", "https://keys.internal.example")
    monkeypatch.setattr(lv, "_setup_gate", lambda: None)
    monkeypatch.setattr(lv, "_setup_client", lambda: p.client(ROLE_API))
    owners = []

    def owner(project, authorization, seen=None):
        owners.append(authorization)
        if authorization != "Bearer owner":
            raise lv._problem(403, "project_owner_required")
        seen.append(SimpleNamespace(entra_object_id=p.who))
    p.who = OWNER
    monkeypatch.setenv("STUDIO_FAL_KEYS_ADMIN", OWNER)
    monkeypatch.setattr("fal_key_callers.bearer", lambda env: "Bearer the-api")
    monkeypatch.setattr(lv, "_setup_owner", owner)

    def post(url, *, json, headers, timeout, allow_redirects):
        assert allow_redirects is False and headers == {"Authorization": "Bearer the-api"}
        if p.fault:
            raise p.fault
        try:
            return Answer(200, getattr(p.service, url.rsplit("/", 1)[1])(json))
        except Refused as refused:
            return Answer(422, {"code": refused.code})
    p.fault = None
    monkeypatch.setattr("requests.post", post)
    woken = []
    monkeypatch.setattr("requests.get", lambda url, **kw: woken.append(url))
    app = FastAPI()
    app.include_router(routes.router)
    http = TestClient(app)

    def call(method, path, body=None, *, token=None, who="owner"):
        full = f"/projects/{PROJECT}/fal-keys{path}"
        spec = gateway._mutation(method, full, keys=True) if method == "POST" else next(r for r in fal_keys.READS if r.pattern.fullmatch(full))
        assert spec is not None
        if method == "POST":
            assert fal_keys.payload_ok(spec.name, body), body
        r = http.request(method, full, json=body, headers={"Authorization": "Bearer " + who, **({"X-Ledger-Owner-Token": token} if token else {})})
        assert "no-store" in r.headers["cache-control"]
        doc = r.json()
        if r.status_code == 200:
            doc = fal_keys.read(spec.name, doc) if method == "GET" else fal_keys.receipt(spec.name, doc, body)
        else:
            assert set(doc) == {"detail"} and set(doc["detail"]) == {"code"}
            if r.status_code == 422:
                assert doc["detail"]["code"] in gateway.LV_REASON_CODES | {"invalid_request"}
        return r.status_code, doc if r.status_code == 200 else doc["detail"]["code"]
    return SimpleNamespace(p=p, call=call, http=http, owners=owners, woken=woken)


def check(s, purpose="billing"):
    status, doc = s.call("POST", "/checks", {"purpose": purpose, "fingerprint": FP})
    assert status == 200 and s.call("GET", "/checks/" + doc["checkId"])[1]["state"] == "open"
    eff = s.p.w.fal(purpose)
    s.p.client(ROLE_COLLECT).command("record_key_check", {"check_id": doc["checkId"], "found": True, "key_list_digest": "a" * 64,
                                                          "team_fp": s.p.w.ledger.account, "key_id_fp": FP, "effective": eff})
    return doc["checkId"]


def permit(s, cid, **claims):
    shown = s.call("POST", f"/checks/{cid}/preview", {})[1]
    values = s.p.client(ROLE_API).read("key_permit_values", {"check_id": cid}).result["values"]
    token = s.p.owner("keyPermit", ["keycheck:" + cid], values, **claims)
    assert token["X-Ledger-Confirm"] == shown["confirm"]
    return s.call("POST", f"/checks/{cid}/permit", {"confirm": shown["confirm"]}, token=token["X-Ledger-Owner-Token"])


@pytest.mark.parametrize("purpose", PURPOSES)
def test_a_key_goes_from_the_page_into_the_vault(s, purpose):
    cid = check(s, purpose)
    got = s.call("GET", "/checks/" + cid)[1]
    assert got["state"] == "passed" and got["purpose"] == purpose and got["permissions"]
    status, one = permit(s, cid)
    assert status == 200
    assert s.call("POST", "/save", {"permit": one["permit"], "packet": packet(one["key"], one["permit"])}) == (200, {"state": "saved"})
    assert [n for n, _ in s.p.secrets.held] == [ENTRIES[purpose]]
    shown = {k["purpose"]: k for k in s.call("GET", "")[1]["keys"]}[purpose]
    assert shown["state"] == ("waiting_for_activation" if purpose == "render" else "waiting_for_first_run")
    assert shown["version"] == V[purpose] and shown["candidateVersion"] and shown["savedBy"] == f"ADMIN ({OWNER[-4:]})"
    one_of = {"purpose": purpose, "version": shown["candidateVersion"]}
    confirm = s.call("POST", "/discard/preview", one_of)[1]["confirm"]
    assert s.call("POST", "/discard", {**one_of, "confirm": confirm}) == (422, "invalid_request")                          # no sign-in
    token = lambda **claims: s.p.owner("keyDiscard", ["keyslot:" + purpose], one_of, **claims)["X-Ledger-Owner-Token"]      # noqa: E731
    assert s.call("POST", "/discard", {**one_of, "confirm": confirm}, token=token(amr=["pwd"])) == (422, "second_factor_missing")
    assert next(iter(s.p.secrets.held.values()))["enabled"] is True
    assert s.call("POST", "/discard", {**one_of, "confirm": confirm}, token=token(auth_time=int(time.time()) + 2)) == (200, {"state": "discarded"})
    assert next(iter(s.p.secrets.held.values()))["enabled"] is False          # the service switched it off at once
    assert s.call("POST", "/save", {"permit": one["permit"], "packet": "A" * 512}) == (422, "key_permit_stale")


def test_the_key_in_use_can_be_checked_on_request(s):
    status, doc = s.call("POST", "/checks", {"purpose": "render"})
    asked = s.p.client(ROLE_COLLECT).read("key_open_check").result
    assert status == 200 and asked["keyIdFp"] == s.p.w.ledger.read_activation(s.p.w.api)["keyIdFp"]
    s.p.client(ROLE_COLLECT).command("record_key_check", {"check_id": doc["checkId"], "found": True, "key_list_digest": "a" * 64,
        "team_fp": s.p.w.ledger.account, "key_id_fp": asked["keyIdFp"], "effective": s.p.w.fal("render")})
    assert s.call("GET", "/checks/" + doc["checkId"])[1]["recheck"] is True
    assert s.call("POST", f"/checks/{doc['checkId']}/preview", {}) == (422, "key_check_stale")       # it never leads to a save
    render = s.call("GET", "")[1]["keys"][0]
    assert render["checkedAt"] and render["program"]["rulesInForce"] is True and render["program"]["image"].startswith("sha256:")
    assert s.p.secrets.held == {} and s.p.w.ledger.read_activation(s.p.w.api)["state"] == "active"


def test_only_the_owner_and_only_with_a_new_sign_in(s):
    for method, path, body in [("GET", "", None), ("POST", "/checks", {"purpose": "billing", "fingerprint": FP}), ("POST", "/save", {"permit": "0" * 64, "packet": "A" * 512})]:
        assert s.call(method, path, body, who="somebody") == (403, "project_owner_required")
    cid = check(s)
    confirm = s.call("POST", f"/checks/{cid}/preview", {})[1]["confirm"]
    assert s.call("POST", f"/checks/{cid}/permit", {"confirm": confirm}) == (422, "invalid_request")
    values = s.p.client(ROLE_API).read("key_permit_values", {"check_id": cid}).result["values"]
    for code, claims in [("sign_in_time_missing", {"auth_time": None}), ("second_factor_missing", {"amr": ["pwd"]}), ("sign_in_not_new", {"auth_time": int(time.time()) - 900})]:
        token = s.p.owner("keyPermit", ["keycheck:" + cid], values, **claims)["X-Ledger-Owner-Token"]
        assert s.call("POST", f"/checks/{cid}/permit", {"confirm": confirm}, token=token) == (422, code)


def test_another_owner_of_a_project_is_not_admin(s, monkeypatch):
    """These keys belong to the whole app. The owner of some project gets nothing, and changes nothing."""
    before = {k: dict(v) for k, v in s.p.w.table.rows.items()}
    everything = [("GET", "", None), ("GET", "/checks/" + "a" * 32, None), ("POST", "/checks", {"purpose": "billing", "fingerprint": FP}), ("POST", "/save", {"permit": "0" * 64, "packet": "A" * 512}),
                  ("POST", "/checks/" + "a" * 32 + "/preview", {}), ("POST", "/checks/" + "a" * 32 + "/permit", {"confirm": "0" * 64}), ("POST", "/start/preview", {}), ("POST", "/start", {"confirm": "0" * 64}),
                  ("POST", "/discard/preview", {"purpose": "billing", "version": "f" * 32}), ("POST", "/discard", {"purpose": "billing", "version": "f" * 32, "confirm": "0" * 64}),
                  ("POST", "/unclear/preview", {}), ("POST", "/unclear/close", {"confirm": "0" * 64}),
                  ("POST", "/runs/preview", {"record": RECORD}), ("POST", "/runs/close", {"record": RECORD, "confirm": "0" * 64}),
                  ("POST", "/handover/preview", {"receipt": "0" * 64}), ("POST", "/handover", {"receipt": "0" * 64, "confirm": "0" * 64})]
    assert len(everything) == len(fal_keys.MUTATIONS) + len(fal_keys.READS)
    for admin, who in ((OWNER, "00000000-0000-4000-8000-0000000000ee"), (OWNER, None), ("", OWNER), ("not-an-id", "not-an-id")):
        monkeypatch.setenv("STUDIO_FAL_KEYS_ADMIN", admin)
        s.p.who = who
        for method, path, body in everything:
            assert s.call(method, path, body, token="x") == (403, "project_owner_required"), path
    assert before == {k: dict(v) for k, v in s.p.w.table.rows.items()} and s.woken == []


def test_admin_ends_a_save_that_nobody_found(s):
    one = permit(s, check(s))[1]
    s.p.secrets.fail = OSError()
    assert s.call("POST", "/save", {"permit": one["permit"], "packet": packet(one["key"], one["permit"])}) == (200, {"state": "unclear"})
    shown = s.call("GET", "")[1]["unclear"]
    assert shown["purpose"] == "billing" and shown["mayEnd"] is False
    assert s.call("POST", "/unclear/preview", {}) == (422, "key_save_open")
    row = s.p.w.row("keypermit:" + s.p.w.acct()["keyPermitId"])
    row["usedAt"], row["looks"] = (s.p.w.clock() - __import__("datetime").timedelta(hours=2)).isoformat(), 3
    assert s.call("GET", "")[1]["unclear"]["mayEnd"] is True
    asked = s.call("POST", "/unclear/preview", {})[1]
    token = s.p.owner("keyClose", ["keypermit:" + row["mark"]], {"purpose": "billing", "mark": row["mark"], "usedAt": row["usedAt"]}, auth_time=int(time.time()) + 2)
    assert token["X-Ledger-Confirm"] == asked["confirm"]
    assert s.call("POST", "/unclear/close", {"confirm": asked["confirm"]}, token=token["X-Ledger-Owner-Token"]) == (200, {"state": "closed"})
    assert s.call("GET", "")[1]["unclear"] is None


def test_admin_ends_a_dead_run_of_which_azure_says_that_it_is_over(s):
    from datetime import timedelta
    w = s.p.w
    w.use("clip", version=V["clip"], fp=w.slot("clip")["active"]["keyIdFp"], proof=False)
    w.saved("clip", fp="d" * 64, version="d" * 32)
    w.archived("item:x:000", uid := w.use("clip", version="d" * 32, fp="d" * 64))
    assert w.k.record_proof(w.adopter, use_id=uid, worked=True, item="item:x:000")["state"] == "active"
    shown = lambda: s.call("GET", "")[1]["keys"][3]                              # noqa: E731
    assert [(h["job"], h["execution"]) for h in shown()["heldBy"]] == [(JOBS["clip"], RUN["clip"])]
    now = w.clock()
    rec = {**RECORD, "startTime": (now - timedelta(minutes=2)).isoformat(), "endTime": now.isoformat()}
    assert s.call("POST", "/runs/preview", {"record": {**rec, "status": "Running"}}) == (422, "key_run_not_over")
    asked = s.call("POST", "/runs/preview", {"record": rec})[1]
    assert (asked["execution"], asked["status"]) == (RUN["clip"], "Failed")
    values = s.p.client(ROLE_API).read("key_run_end_values", {"record": rec}).result["values"]
    token = lambda **c: s.p.owner("keyRunEnd", ["keyrunend:" + RUN["clip"]], values, **c)["X-Ledger-Owner-Token"]      # noqa: E731
    body = {"record": rec, "confirm": asked["confirm"]}
    assert s.call("POST", "/runs/close", body) == (422, "invalid_request") and s.call("POST", "/runs/close", body, token=token(amr=["pwd"])) == (422, "second_factor_missing")
    assert s.call("POST", "/runs/close", body, token=token(auth_time=int(time.time()) + 2)) == (200, {"state": "over"})
    assert shown()["heldBy"] == [] and s.call("POST", "/runs/preview", {"record": rec}) == (422, "key_run_other")


def test_admin_confirms_the_installs_receipt_once(s):
    w = s.p.w
    del w.table.rows[next(k for k in w.table.rows if k[1] == "keyhandover")]
    assert s.call("GET", "")[1]["handedOver"] is False
    assert s.call("POST", f"/checks/{check(s)}/preview", {}) == (422, "keys_not_handed_over")
    confirm = s.call("POST", "/handover/preview", {"receipt": "a" * 64})[1]["confirm"]
    token = s.p.owner("keyHandover", ["keyhandover"], {"receipt": "a" * 64, "jobs": JOBS}, auth_time=int(time.time()) + 2)["X-Ledger-Owner-Token"]
    assert s.call("POST", "/handover", {"receipt": "b" * 64, "confirm": confirm}, token=token) == (409, "confirm_mismatch")
    assert s.call("POST", "/handover", {"receipt": "a" * 64, "confirm": confirm}, token=token) == (200, {"done": True})
    assert s.call("GET", "")[1]["handedOver"] is True and s.call("POST", "/handover/preview", {"receipt": "a" * 64}) == (422, "keys_handed_over")


def test_a_lost_answer_of_the_key_service_is_said_as_it_is(s):
    one = permit(s, check(s))[1]
    s.p.fault = TimeoutError(KEY)
    assert s.call("POST", "/save", {"permit": one["permit"], "packet": packet(one["key"], one["permit"])}) == (422, "key_outcome_unknown")
    s.p.fault = OSError()
    assert permit(s, check(s, "clip"), auth_time=int(time.time()) + 2) == (422, "key_service_unavailable")


def test_the_key_service_is_woken_when_a_check_begins_and_nothing_depends_on_it(s, monkeypatch):
    check(s)
    assert s.woken == ["https://keys.internal.example/healthz"]
    assert s.call("POST", "/checks", {"purpose": "billing", "fingerprint": FP}, who="somebody")[0] == 403 and len(s.woken) == 1      # only after a good answer

    def away(url, **kw):
        raise OSError(url)
    monkeypatch.setattr("requests.get", away)
    assert s.call("POST", "/checks", {"purpose": "clip", "fingerprint": FP})[0] == 200
    monkeypatch.delenv("FAL_KEY_SERVICE_URL")
    assert s.call("POST", "/checks", {"purpose": "clip"})[0] == 200


def test_the_page_is_set_up_once_from_what_is_in_use(s, monkeypatch):
    w, full = s.p.w, s.p.w.versions()
    for p in PURPOSES:
        del w.table.rows[(w.ledger.pk, "keyslot:" + p)]
    assert s.call("GET", "")[1]["started"] is False
    assert s.call("POST", "/start/preview", {}) == (422, "keys_not_started")                     # the install has not said which
    named = {p: {k: v for k, v in full[p].items() if k != "keyIdFp"} for p in PURPOSES}
    monkeypatch.setenv("STUDIO_FAL_KEYS_START", json.dumps({**named, "render": {**named["render"], "version": "f" * 32}}))
    assert s.call("POST", "/start/preview", {}) == (422, "activation_mismatch")
    monkeypatch.setenv("STUDIO_FAL_KEYS_START", json.dumps(named))
    status, shown = s.call("POST", "/start/preview", {})
    assert status == 200 and [k["expiresAt"] for k in shown["keys"]] == [full[p]["expiresAt"] for p in PURPOSES]
    token = s.p.owner("keyStart", ["keyslots"], {"versions": full})
    assert token["X-Ledger-Confirm"] == shown["confirm"]                                          # the right four keys, worked out by the ledger
    assert s.call("POST", "/start", {"confirm": shown["confirm"]}) == (422, "invalid_request")
    assert s.call("POST", "/start", {"confirm": "0" * 64}, token=token["X-Ledger-Owner-Token"]) == (409, "confirm_mismatch")
    assert s.call("POST", "/start", {"confirm": shown["confirm"]}, token=token["X-Ledger-Owner-Token"]) == (200, {"started": True})
    assert [k["version"] for k in s.call("GET", "")[1]["keys"]] == [V[p] for p in PURPOSES]
    assert s.call("POST", "/start/preview", {}) == (422, "keys_started")


def test_switched_off_there_is_nothing(s, monkeypatch):
    for value in ("0", "", "true"):
        monkeypatch.setenv("STUDIO_FAL_KEYS", value)
        s.owners.clear()
        for method, path, body in [("GET", "", None), ("POST", "/checks", {"purpose": "billing"}), ("POST", "/save", {"permit": "0" * 64, "packet": "A" * 512})]:
            assert s.call(method, path, body) == (404, "not_found")
        assert s.owners == []
    assert gateway._mutation("POST", f"/projects/{PROJECT}/fal-keys/save", long_video=True, ledger=True, setup=True, film=True) is None


def test_a_key_in_the_clear_has_no_way_through_the_gateway():
    for name in fal_keys.BODY_LIMITS:
        for body in ({"key": KEY}, {"purpose": "billing", "fingerprint": KEY}, {"permit": "0" * 64, "packet": KEY}, {"purpose": "billing", "version": KEY}, {"confirm": KEY}):
            assert not fal_keys.payload_ok(name, body), (name, body)
    with pytest.raises(ValueError):
        fal_keys.read("lv-keys", {"started": False, "keys": [], "idle": None, "sendingStopped": None, "endsFirst": None, "key": KEY})


def test_the_words_agree_in_the_ledger_the_gateway_and_studio():
    studio = (__import__("pathlib").Path(__file__).resolve().parents[2] / "frontend" / "src" / "falKeys.mjs").read_text()
    page_only = {"key_save_held"}                             # never an answer to the page
    assert set(KEY_REFUSALS) - page_only <= fal_keys.REASONS
    assert all(f"{code}:" in studio for code in fal_keys.REASONS | set(fal_keys.REFUSED_KEY)), [c for c in fal_keys.REASONS | set(fal_keys.REFUSED_KEY) if f"{c}:" not in studio]


def test_the_intake_gate_knows_exactly_these_addresses():
    from intake_scope import SETUP_SCOPE, intake_scope_for
    base = f"/projects/{PROJECT}/fal-keys"
    for path in ("/checks", "/checks/" + "a" * 32 + "/preview", "/checks/" + "a" * 32 + "/permit", "/save", "/discard", "/discard/preview", "/unclear/preview", "/unclear/close", "/start", "/start/preview"):
        assert intake_scope_for("POST", base + path) == SETUP_SCOPE
    for path in ("", "/other", "/checks/x/permit", "/save/x"):
        assert intake_scope_for("POST", base + path) is None
