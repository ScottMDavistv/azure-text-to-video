"""0026 round (D101): L-40, L-41, L-47, L-48 on the settlement path."""
import pytest

from fal_one_clip import OneClipHeld
from test_one_clip_media import clip  # noqa: F401  (fixture)


def test_l40_detail_is_rendered_from_an_allow_list():
    from one_clip_receipts import safe_detail
    assert safe_detail('Fal read failed: billing events: Fal platform read failed (HTTP 403)') .startswith('Fal read failed')
    assert safe_detail('Missing verified charge: HOLD_PILOT_EVENT_MISMATCH').endswith('MISMATCH')
    for leak in ('x' * 300, 'body {"error": "denied"}', 'Key abc', 'token key_0123456789abcdef0123456789:s3cr3t',
                 'line\nbreak', None, 7):
        assert safe_detail(leak) == 'detail withheld'


def test_l40_phases_are_attached_even_if_the_detail_cannot_render(monkeypatch):
    import one_clip_receipts as m

    def broken(*a):
        raise RuntimeError('render failed')
    monkeypatch.setattr(m, 'hold_detail', broken)
    monkeypatch.setattr(m, '_settle', lambda **kw: (_ for _ in ()).throw(OneClipHeld('x')))
    with pytest.raises(OneClipHeld) as e:
        m.settle_one_clip(job_id='j', project_id='p', owner_id='o', jobs_table=None, finance_table=None,
                          submission_table=None, authorize_job=None, artifact_writer=None)
    assert e.value.ledger == 'not_written' and e.value.finalize == 'not_sent'
    assert e.value.detail == 'detail unavailable'


@pytest.mark.parametrize('kind,label', [('fal_request_record', 'request record'),
                                        ('fal_billing_events', 'billing events')])
def test_l41_a_failed_read_names_which_read(kind, label, monkeypatch):
    import fal_billing_capture as m

    def denied(*a, **kw):
        raise m.CaptureFailed('Fal platform read failed (HTTP 403)')
    monkeypatch.setattr(m, '_read_page', denied)
    with pytest.raises(m.CaptureFailed) as e:
        m.capture(kind=kind, base_url=m.API + 'x', items_key='items', session=object(), read_key='k')
    assert str(e.value).startswith(label + ': ')


def test_l41_a_verifier_hold_keeps_its_reason():
    from one_clip_receipts import hold_detail
    assert hold_detail(Exception(), None, {'verify_hold': 'Missing verified charge: HOLD_PILOT_EVENT_MISMATCH'}) == \
        'at the ledger boundary: Missing verified charge: HOLD_PILOT_EVENT_MISMATCH'


def test_l47_duplicate_json_keys_are_refused():
    import json
    import fal_billing_capture as m
    with pytest.raises(ValueError):
        json.loads('{"a": 1, "a": 2}', object_pairs_hook=m._no_duplicate_keys)
    assert json.loads('{"a": {"b": 1}}', object_pairs_hook=m._no_duplicate_keys) == {'a': {'b': 1}}


@pytest.mark.parametrize('policy', [None, 1, 'yes'])
def test_l48_the_evidence_policy_must_be_given(policy):
    from one_clip_billing_source import CapturedBillingSource
    with pytest.raises(OneClipHeld):
        CapturedBillingSource(job_id='j', project_id='p', submission_table=None, finance_table=None,
                              captures=None, clock=None, pinned_event=policy)
    with pytest.raises(TypeError):
        CapturedBillingSource(job_id='j', project_id='p', submission_table=None, finance_table=None,
                              captures=None, clock=None)


def test_l48_production_uses_the_pinned_event():
    import one_clip_settle_cli as cli
    import inspect
    src = inspect.getsource(cli)
    assert "pinned_event=d.get('pinned_event') is True" in src and "'pinned_event': True" in src


def test_l41_a_changed_but_settleable_event_on_a_verifier_read_is_named(monkeypatch, clip):
    """Pre-review M1: the event changes on the verifier's read to one the evaluator would still settle
    (percent_discount 0 instead of null: a different digest and receipt ID): the hold names the change."""
    import copy
    from test_one_clip_billing_source import prepared, source_for, captures, created_for, event
    from one_clip_receipts import settle_one_clip
    args, wire, bill, _ = prepared(monkeypatch, clip)
    good = [event(created_for(args), wire.rid)]
    moved = copy.deepcopy(good); moved[0]['percent_discount'] = 0
    src = source_for(args, wire.rid, good)
    calls = {'n': 0}

    def seq():
        calls['n'] += 1
        return captures(created_for(args), wire.rid, moved if calls['n'] == 2 else good)
    src.captures = seq
    bill['source'] = src
    before = copy.deepcopy(args['finance_table'].rows)
    with pytest.raises(OneClipHeld) as e:
        settle_one_clip(**bill)
    assert args['finance_table'].rows == before and e.value.ledger == 'not_written'
    assert e.value.detail == 'at the ledger boundary: Billing evidence changed between reads'


def test_l41_a_window_or_pin_failure_in_the_verifier_is_named():
    from one_clip_receipts import hold_detail
    assert hold_detail(Exception(), None, {'verify_hold': 'Settlement window closed'}).endswith('Settlement window closed')
