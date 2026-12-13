from copy import deepcopy

import pytest

from studio_durable_gateway import app
from test_durable_owner_gateway import MODE, RecordingUpstream, gateway, response, send_to_gateway
from test_owner_gateway import OTHER, PROJECT, make_token

PATH = f"/projects/{PROJECT}/studio-billing"
ENV = {**MODE, app.MODE_KEY: app.SHUT, "STUDIO_ENABLE_BILLING_READS": "true", "STUDIO_BILLING_ENV": "dev",
       "STUDIO_BILLING_FAL_ACCOUNT": "fixture-dev", "STUDIO_BILLING_AZURE_SUBSCRIPTION": OTHER}
AT = "2026-12-12T20:00:00.000Z"
FAL = {"binding": {"kind": "fal-credit", "environment": "dev", "scopeId": "fixture-dev", "scopeLabel": "Dev Fal account"},
       "snapshot": {"kind": "fal-credit", "environment": "dev", "scope_id": "fixture-dev", "amount_cents": 0,
                    "currency": "USD", "checked_at": AT}}
AZURE = {"binding": {"kind": "azure-month-to-date", "environment": "dev", "scopeId": OTHER, "scopeLabel": "Dev subscription"},
         "snapshot": {"kind": "azure-month-to-date", "environment": "dev", "scope_id": OTHER, "amount_cents": 2455,
                      "currency": "USD", "checked_at": AT, "period_start": "2026-12-01", "basis": "actual_cost"}}
PAYLOAD = {"project_id": PROJECT, "environment": "dev", "fal": FAL, "azure": AZURE}


def test_owner_read_passes_while_mutations_remain_closed():
    upstream = RecordingUpstream(response(200, PAYLOAD))
    gw, log = gateway(upstream, ENV)
    assert send_to_gateway(gw, "GET", PATH, origin=None) == (200, PAYLOAD)
    assert send_to_gateway(gw, "POST", PATH, {})[0] == 405
    assert len(upstream.requests) == 1 and upstream.requests[0][:2] == ("GET", PATH)
    assert "2455" not in str(log) and "fixture-dev" not in str(log)


@pytest.mark.parametrize("toggle,options,path,expected", [
    (False, {}, PATH, 404), (True, {"token": None}, PATH, 401),
    (True, {"token": make_token(oid=OTHER)}, PATH, 403),
    (True, {"origin": (b"origin", b"http://127.0.0.1:5174")}, PATH, 403),
    (True, {"query": b"environment=production"}, PATH, 400),
    (True, {}, PATH.replace(PROJECT, OTHER), 403),
])
def test_refusal_does_not_contact_backend(toggle, options, path, expected):
    upstream = RecordingUpstream(None)
    gw, _ = gateway(upstream, ENV if toggle else MODE)
    assert send_to_gateway(gw, "GET", path, **options)[0] == expected
    assert not upstream.requests


def test_wrong_scope_and_raw_provider_fields_do_not_pass():
    payload = deepcopy(PAYLOAD)
    payload["fal"]["snapshot"]["key"] = "private-fixture"
    upstream = RecordingUpstream(response(200, payload))
    gw, log = gateway(upstream, ENV)
    assert send_to_gateway(gw, "GET", PATH) == (200, {**PAYLOAD, "fal": None})
    assert "private-fixture" not in str(log)
    payload = {**PAYLOAD, "environment": "production"}
    gw, _ = gateway(RecordingUpstream(response(200, payload)), ENV)
    assert send_to_gateway(gw, "GET", PATH)[0] == 502
