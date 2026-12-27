"""Offline diagnostics only. Evidence rules and response shapes must remain intact."""
import json
from uuid import uuid4

import pytest
from fal_capacity_ledger import LedgerRefused
from test_r184_protocol_v3 import V3World, _attested_activation, _record, _ticks, code
import r184_observability as diag
from ledger_client import LedgerClient, REFUSED

@pytest.fixture
def events(monkeypatch):
    data = []
    monkeypatch.setattr(diag, '_write', lambda line: data.append(json.loads(line)))
    return data


def test_expired_attested_observation_logs_the_exact_gate_and_does_not_relax_it(events):
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 11)
    with pytest.raises(LedgerRefused) as exc:
        _record(w, ch, values)
    assert code(exc) == 'evidence_incomplete'
    e = [e for e in events if e.get('predicate') == 'observation_age'][-1]
    assert e['age_ms'] > e['limit_ms'] == 600000 and e['remaining_ms'] < 0
    assert e['outcome'] == 'refused' and e['retryable'] is False
    assert w.ledger._activation(w.acct()) is None


def test_missing_final_tick_logs_retryable_condition_and_still_refuses(events):
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.observe(w.current_balance())
    w.recon()
    with pytest.raises(LedgerRefused) as exc:
        _record(w, ch, values)
    assert code(exc) == 'evidence_incomplete'
    assert any(e.get('predicate') == 'latest_tick_missing' and e['retryable'] is True for e in events)
    assert w.ledger._activation(w.acct()) is None


def test_allowlist_discards_tokens_urls_provider_data_and_unknown_reasons(events):
    diag.emit('activation_evidence', predicate='observation_age', age_ms=1,
              reason='arbitrary_secret', token='secret_token', nonce='secret_nonce',
              request_ids=['provider-id'], url='https://example.invalid/private', raw='private')
    assert len(events)==1 and events[0]['age_ms']==1
    assert not set(events[0]) & {'reason','token','nonce','request_ids','url','raw'}
    assert diag.route_label('/projects/' + str(uuid4()) + '/ledger/setup/secret_value') is None


def test_client_trace_header_is_bound_and_no_token_or_payload_in_diagnostic(events):
    trace = str(uuid4())
    token = diag.TRACE.set(trace)
    sent = []
    def transport(method, url, headers, body, timeout):
        sent.append(headers)
        return 422, b'{"code":"evidence_incomplete"}'
    try:
        client = LedgerClient('https://writer.invalid', account='test', environment='prod',
                              token=lambda: 'private_bearer', transport=transport)
        # A simple read is sufficient to exercise the common trace transport.
        o = client.read('account')
    finally:
        diag.TRACE.reset(token)
    assert sent[0]['X-Video-Trace-Id'] == trace
    assert o.kind == REFUSED and o.code == 'evidence_incomplete'
    assert events[-1]['correlation_id'] == trace and events[-1]['outcome'] == 'refused'
    assert 'private_bearer' not in json.dumps(events)


def test_telemetry_sink_failure_cannot_change_the_ledger_refusal(monkeypatch):
    def fail(_): raise OSError('sink unavailable')
    monkeypatch.setattr(diag, '_write', fail)
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    _ticks(w, 11)
    with pytest.raises(LedgerRefused) as exc:
        _record(w, ch, values)
    assert code(exc) == 'evidence_incomplete'


def test_trace_duplicates_and_invalid_values_do_not_propagate():
    trace = str(uuid4())
    assert diag.request_id([(diag.HEADER,trace.encode())]) == trace
    assert diag.request_id([(diag.HEADER, trace.encode()),(diag.HEADER, trace.encode())]) != trace
    assert diag.request_id([(diag.HEADER,b'private-token')]) != 'private-token'


def test_api_trace_is_propagated_to_real_writer_service_and_back(events):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from test_r184_owner_preview import HttpSetupWorld
    from test_r184_protocol_v3 import _attested_activation, _ticks
    import ledger_setup as setup
    from ledger_studio import StudioHeld
    from fastapi.responses import JSONResponse
    from datetime import timedelta
    w = HttpSetupWorld()
    w.clock.step(minutes=-11)  # keep the final synthetic owner JWT within real PyJWT time
    w.new_epoch(); w.cutover(0); w.scope(); w.freeze_id=w.freeze(); w.poll(20); w.corroborate(); w.baseline()
    ch, values = _attested_activation(w)
    dashboard=values['dashboard']
    args = dict(challenge_id=ch['challengeId'], dashboard_endpoints=dashboard['endpoints'],
                dashboard_ips=dashboard['ipAllowlist'], dashboard_evidence_sha256=dashboard['evidenceSha256'],
                dashboard_team_fp=dashboard['teamFp'], dashboard_key_id_fp=dashboard['keyIdFp'])
    _ticks(w,11)
    app = FastAPI()
    app.add_middleware(diag.ApiTraceMiddleware)
    @app.post('/projects/{project}/ledger/setup/record-activation')
    def confirm(project: str):
        preview = setup.preview(w.client, 'record-activation', args)
        try:
            setup.run(w.client,'record-activation',args,confirm=preview['confirm'],attempt=uuid4().hex,
                      owner_token=w.owner_token())
        except StudioHeld as exc:
            return JSONResponse({'code':str(exc)},status_code=422)
        raise AssertionError('should refuse the old evidence')
    trace=str(uuid4())
    response=TestClient(app).post(f'/projects/{uuid4()}/ledger/setup/record-activation',headers={'X-Video-Trace-Id':trace})
    assert response.status_code==422 and response.json()=={'code':'evidence_incomplete'}
    assert response.headers['X-Video-Trace-Id']==trace
    matching=[e for e in events if e.get('correlation_id')==trace]
    assert any(e.get('event')=='r184.api_request' and e.get('status')==422 for e in matching)
    assert any(e.get('predicate')=='observation_age' and e.get('challenge_id')==ch['challengeId'] for e in matching)
    assert any(e.get('event')=='r184.ledger_exchange' and e.get('outcome')=='refused' for e in matching)


def test_committed_tick_with_unread_reconciliation_is_not_evidence_valid(events):
    w = V3World(activate=False)
    ch, values = _attested_activation(w)
    w.observe(w.current_balance())
    w.recon(status='unread')
    w.end_tick()
    with pytest.raises(LedgerRefused) as exc:
        _record(w,ch,values)
    assert code(exc) == 'evidence_incomplete'
    e=[e for e in events if e.get('predicate')=='reconciliation_unread'][-1]
    assert e['read_status']=='unread' and e['requests']==e['bills']==0
    assert e['outcome']=='refused' and w.ledger._activation(w.acct()) is None
