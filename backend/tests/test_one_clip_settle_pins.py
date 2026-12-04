"""A20.5 (ChatGPT collect-window review, Medium): settlement of the A10 pilot is pinned.

- Production storage is the owner-collected target only (account, VideoJobs, oneclip-pilot)
  through the owner- and tenant-bound credential; never the 'videos' default.
- Before any ledger write, the live job row, the submission intent and the stored bytes
  must be exactly the pinned pilot; otherwise settlement holds and the reservation is untouched.
"""
import pytest

from finance_controls import load
from test_one_clip_r3_fixes import billing_event, platform_for, settle_deps
from test_one_clip_media import clip  # noqa: F401  (fixture)


@pytest.fixture
def world(monkeypatch, clip):
    from test_one_clip_receipts import prepared
    args, wire, bill, container = prepared(monkeypatch, clip)
    container.container_name = 'oneclip-pilot'
    job = args['jobs_table'].rows['video', args['job_id']]
    pilot = {'job_id': args['job_id'], 'project_id': args['project_id'], 'owner_id': args['owner_id'],
             'request_id': wire.rid, 'sha256': job['artifactSha256'], 'bytes': job['artifactBytes']}
    d = settle_deps(args, bill, platform_for(args, wire.rid, [billing_event(wire.rid)]))
    d['pilot'] = pilot
    ids = (args['job_id'], args['project_id'], args['owner_id'])
    return args, d, ids, container


def reservation(args):
    return load(args['finance_table'], 'reservation:' + args['job_id'])


def test_pinned_settlement_completes_once(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': False}
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'completed', 'replayed': True}
    assert reservation(args)['state'] == 'settled'


@pytest.mark.parametrize('field,value', [
    ('job_id', 'bedab896-f256-52ca-a017-7231c9c48009'), ('project_id', '00000000-0000-0000-0000-000000000000'),
    ('owner_id', '00000000-0000-0000-0000-000000000000'), ('request_id', '01a2348b-600e-7841-8444-4b142760b780'),
    ('sha256', 'a9ab75e4b8f2df079b2f1f05bb3f32da8f66e9454ef45027b305b721d3a9d88f'), ('bytes', 979963)])
def test_any_pin_difference_holds_before_ledger_write(world, field, value):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['pilot'] = dict(d['pilot'], **{field: value})
    calls = len(d['session'].calls)
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out == {'status': 'held', 'reason': 'pilot pin mismatch'}
    assert reservation(args)['state'] == 'reserved'
    assert args['jobs_table'].rows['video', args['job_id']]['status'] == 'processing'
    assert len(d['session'].calls) == calls            # no Fal read either


def test_wrong_container_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    container.container_name = 'videos'
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'
    assert reservation(args)['state'] == 'reserved'


def test_stored_bytes_changed_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, container = world
    container.data = container.data[:-1] + bytes([container.data[-1] ^ 1])
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_stored_blob_missing_holds(world):
    import one_clip_settle_cli as cli
    from azure.core.exceptions import ResourceNotFoundError
    args, d, ids, container = world

    def gone():
        raise ResourceNotFoundError('missing')
    container.download_blob = gone
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_job_not_awaiting_settlement_holds(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    args['jobs_table'].rows['video', args['job_id']]['billingStatus'] = 'something-else'
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'
    assert reservation(args)['state'] == 'reserved'


def test_intent_rebound_to_other_request_holds(world):
    import one_clip_settle_cli as cli
    from provider_submission_ledger import read_intent
    args, d, ids, _ = world
    d['pilot'] = dict(d['pilot'], request_id=read_intent(args['submission_table'], args['job_id'])['providerRequestId'] + 'x')
    assert cli.settle(*ids, enable_settlement=True, deps=d)['reason'] == 'pilot pin mismatch'


def test_production_deps_are_owner_bound_and_pinned(monkeypatch):
    import one_clip_settle_cli as cli
    import one_clip_collect_cli
    from one_clip_collect import APPROVED_OWNER_OID, PILOT
    seen = {}

    def fake_owner_file_deps(oid):
        seen['oid'] = oid
        return {'jobs_table': 'T', 'finance_table': 'T', 'submission_table': 'T',
                'authorize_job': 'A', 'artifact_writer': 'W'}
    monkeypatch.setattr(one_clip_collect_cli, 'owner_file_deps', fake_owner_file_deps)
    d = cli.production_deps('kb:1', 'kr:2')
    assert seen['oid'] == APPROVED_OWNER_OID
    assert d['pilot'] == PILOT and d['billing_key'] == 'kb:1' and d['requests_key'] == 'kr:2'
    assert d['session'].trust_env is False


def test_production_storage_never_uses_videos_default():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[1] / 'one_clip_settle_cli.py').read_text()
    assert 'get_blob_container_client' not in src and 'get_jobs_table_client' not in src
    assert 'owner_file_deps(APPROVED_OWNER_OID)' in src


def test_owner_file_deps_refuse_other_storage_targets(monkeypatch):
    from one_clip_collect import APPROVED_OWNER_OID, CollectHeld
    from one_clip_collect_cli import owner_file_deps
    for name, value in (('AZURE_BLOB_CONTAINER', 'videos'), ('AZURE_JOBS_TABLE', 'Other'),
                        ('AZURE_STORAGE_ACCOUNT', 'otheraccount')):
        with pytest.raises(CollectHeld):
            owner_file_deps(APPROVED_OWNER_OID, environ={name: value}, credential=object(), clients=('t', 'c'))


# --- review 1 High: pins hold on every read settlement acts on (not one snapshot) ---------------
def _drift_on_call(d, n, mutate):
    """authorize_job runs right AFTER each authorized row read: 1 pilot_pin_check, 2 settle start,
    3+ ledger-boundary verifier, last before finalization. Mutating during call n changes what
    the NEXT read sees. n may also be a predicate on the call number."""
    inner, count = d['authorize_job'], {'n': 0}

    def hooked(*a):
        count['n'] += 1
        if (n(count['n']) if callable(n) else count['n'] == n):
            mutate()
        return inner(*a)
    d['authorize_job'] = hooked


def _intent_key(args):
    from provider_submission_ledger import PARTITION
    return (PARTITION, args['job_id'])


OTHER_RID = 'ffffffff-ffff-4fff-8fff-ffffffffffff'


def _rebind_intent(args):
    """Consistent drift (the reviewer's reproduction): another request ID with matching polling
    URLs, so every pre-existing binding check still passes."""
    from fal_one_clip import one_clip_urls
    intent = args['submission_table'].rows[_intent_key(args)]
    status, result = one_clip_urls(OTHER_RID)
    intent.update(providerRequestId=OTHER_RID, statusUrl=status, responseUrl=result)


@pytest.mark.parametrize('what', ['sha', 'bytes', 'blob', 'request', 'request-consistent'])
def test_drift_after_pin_check_holds_before_any_fal_read(world, what):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows

    def mutate():
        job = rows['video', args['job_id']]
        if what == 'sha': job['artifactSha256'] = '0' * 64
        if what == 'bytes': job['artifactBytes'] = job['artifactBytes'] + 1
        if what == 'blob': job['blobName'] = 'renders/other.mp4'
        if what == 'request': args['submission_table'].rows[_intent_key(args)]['providerRequestId'] = OTHER_RID
        if what == 'request-consistent': _rebind_intent(args)
    writer, first = d['artifact_writer'], {'x': True}
    real_verify = writer.verify

    def verify_then_drift(*a):                        # the pin check's stored-bytes verify is its LAST step
        out = real_verify(*a)
        if first['x']:
            first['x'] = False
            mutate()                                  # drift right after the pin check passed
        return out
    writer.verify = verify_then_drift
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert d['session'].calls == []                   # no Fal read for the drifted (or any) request
    assert not any(OTHER_RID in c[1] for c in d['session'].calls)
    assert reservation(args)['state'] == 'reserved'


@pytest.mark.parametrize('what', ['sha', 'request', 'request-consistent'])
def test_drift_at_ledger_boundary_keeps_reservation(world, what):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows

    def mutate():
        if what == 'sha': rows['video', args['job_id']]['artifactSha256'] = '0' * 64
        if what == 'request': args['submission_table'].rows[_intent_key(args)]['providerRequestId'] = OTHER_RID
        if what == 'request-consistent': _rebind_intent(args)
    _drift_on_call(d, 2, mutate)                      # after settlement's first read, before the ledger boundary
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'
    assert rows['video', args['job_id']]['status'] == 'processing'


def test_drift_before_finalization_does_not_complete(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    rows = args['jobs_table'].rows
    done = {'x': False}

    def once_settled(_n):                             # first authorized read after the ledger settled
        if not done['x'] and reservation(args)['state'] == 'settled':
            done['x'] = True
            return True
        return False
    _drift_on_call(d, once_settled, lambda: _rebind_intent(args))
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'
    assert done['x'] and rows['video', args['job_id']]['status'] == 'processing'


def test_pinned_request_is_the_only_one_queried(world):
    # review 2 Low: parse both endpoint types; each must carry exactly the pinned request ID.
    from urllib.parse import urlsplit, parse_qs
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    rid = d['pilot']['request_id']
    kinds = set()
    for method, url, kw in d['session'].calls:
        parts = urlsplit(url)
        assert parts.path in ('/v1/models/requests/by-endpoint', '/v1/models/billing-events')
        kinds.add(parts.path)
        assert parse_qs(parts.query).get('request_id') == [rid]
    assert kinds == {'/v1/models/requests/by-endpoint', '/v1/models/billing-events'}


# --- review 1 Medium: the approved window bounds the whole settlement ------------------------------
def _at(minutes):
    from datetime import datetime, timedelta, timezone
    return datetime.now(timezone.utc) + timedelta(minutes=minutes)


def test_window_already_ending_holds_before_anything(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['not_after'] = _at(4)                            # under the 5-minute margin
    assert cli.settle(*ids, enable_settlement=True, deps=d) == {'status': 'held', 'reason': 'approved window ending'}
    assert d['session'].calls == [] and reservation(args)['state'] == 'reserved'


def test_window_ending_during_settlement_holds_at_the_ledger_boundary(world):
    import one_clip_settle_cli as cli
    from datetime import timedelta
    args, d, ids, _ = world
    d['not_after'] = _at(30)
    calls = {'n': 0}
    base = _at(0)

    def clock():                                      # each check is 10 minutes later than the last
        calls['n'] += 1
        return base + timedelta(minutes=10 * (calls['n'] - 1))
    d['clock'] = clock
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held'
    assert reservation(args)['state'] == 'reserved'


def test_window_with_time_left_settles(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['not_after'] = _at(50)
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'


def test_cli_not_after_validation_and_no_prompt_when_ending(monkeypatch, capsys):
    import one_clip_settle_cli as cli
    from one_clip_collect import PILOT
    ids = ['--job-id', PILOT['job_id'], '--project-id', PILOT['project_id'], '--owner-id', PILOT['owner_id'], '--enable-settlement']
    for bad in ('2026-12-03 10:00:00', 'tomorrow', '2026-12-03T10:00:00+00:00'):
        assert cli.main(ids + ['--not-after', bad], prompt=lambda p: pytest.fail('prompted')) == cli.EXIT_USAGE
    prompted = []
    ending = _at(2).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert cli.main(ids + ['--not-after', ending], prompt=lambda p: prompted.append(p) or 'k:v') == cli.EXIT_HELD
    assert prompted == [] and 'approved window ending' in capsys.readouterr().out


def test_cli_key_prompt_is_time_limited(monkeypatch, capsys):
    import time
    import one_clip_settle_cli as cli
    from one_clip_collect import PILOT
    monkeypatch.setattr(cli, 'KEY_PROMPT_SECONDS', 1)
    # CI's backend-tests.yml sets FAL_KEY='' (and FAL_API_KEY=''); read_keys correctly refuses any Fal key
    # variable, even empty, so this test clears them to reach the prompt it is testing.
    for name in cli.KEY_ENV + ('FAL_KEY', 'FAL_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    ids = ['--job-id', PILOT['job_id'], '--project-id', PILOT['project_id'], '--owner-id', PILOT['owner_id'], '--enable-settlement']

    def slow(p):
        time.sleep(3)
        return 'k:v'
    assert cli.main(ids, prompt=slow, deps_factory=lambda *a: pytest.fail('ran')) == cli.EXIT_HELD
    assert 'key entry timed out' in capsys.readouterr().out


# --- review 2 Highs: the exact rows used by the final writes are bound --------------------------------
def test_finalization_never_completes_a_row_changed_after_settlement_checks(world, monkeypatch):
    """The reviewer's reproduction: the row finalization reads (and writes against) carries a
    replacement artifact. It must hold, and the job must not be completed."""
    import one_clip_settle_cli as cli
    import paid_job_finalization
    import one_clip_receipts
    args, d, ids, _ = world
    real = paid_job_finalization.finalize_paid_job

    def swap_then_finalize(**kw):
        row = args['jobs_table'].rows['video', args['job_id']]
        row['artifactSha256'] = 'f' * 64                  # replacement artifact on the very row finalize reads
        return real(**kw)
    monkeypatch.setattr(one_clip_receipts, 'finalize_paid_job', swap_then_finalize, raising=False)
    monkeypatch.setattr(paid_job_finalization, 'finalize_paid_job', swap_then_finalize)
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'committed'
    assert args['jobs_table'].rows['video', args['job_id']]['status'] == 'processing'


def test_replay_of_a_completed_job_checks_the_completed_row(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    args['jobs_table'].rows['video', args['job_id']]['artifactSha256'] = 'f' * 64
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'held'


def test_ledger_batch_never_debits_another_project(world, monkeypatch):
    """The reviewer's reproduction: after the final verifier returns, the reservation's project
    changes; the batch must not be built against the other project."""
    import copy
    import finance_recovery
    import one_clip_settle_cli as cli
    from finance_controls import load, scope_key
    args, d, ids, _ = world
    table = args['finance_table']
    other = '11111111-2222-4333-8444-555555555555'
    real = finance_recovery.settle_unique_receipt

    def move_project_then_settle(tbl, **kw):
        res_key = [k for k in tbl.rows if k[1] == 'reservation:' + args['job_id']][0]
        proj_key = [k for k in tbl.rows if k[1] == scope_key(args['project_id'])][0]
        other_row = copy.deepcopy(tbl.rows[proj_key]); other_row['RowKey'] = scope_key(other)
        tbl.rows[(proj_key[0], scope_key(other))] = other_row; tbl.tags[(proj_key[0], scope_key(other))] = 1
        tbl.rows[res_key]['projectId'] = other
        return real(tbl, **kw)
    monkeypatch.setattr(finance_recovery, 'settle_unique_receipt', move_project_then_settle)
    before = {p: load(table, scope_key(p)).get('spentCents') for p in (args['project_id'],)}
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'not_written'
    assert load(table, scope_key(args['project_id'])).get('spentCents') == before[args['project_id']]
    assert load(table, scope_key(other)).get('spentCents') == before[args['project_id']]
    assert load(table, 'reservation:' + args['job_id'])['state'] == 'reserved'


# --- review 2 Medium: the time budget covers the reads; a re-check precedes each write -----------------
def test_final_billing_read_crossing_the_window_writes_nothing(world):
    """Reproduction: the last billing read finishes after the window; no ledger batch may follow."""
    import one_clip_settle_cli as cli
    from datetime import timedelta
    args, d, ids, _ = world
    from datetime import datetime, timezone
    d['not_after'] = _at(30)
    shift = {'m': 0}
    d['clock'] = lambda: datetime.now(timezone.utc) + timedelta(minutes=shift['m'])
    real = d['session'].request
    count = {'n': 0}

    def slow_last_read(method, url, **kw):
        out = real(method, url, **kw)
        count['n'] += 1
        if count['n'] == 6:                           # the ledger-boundary re-fetch's billing read
            shift['m'] = 27                           # it "took" until 3 minutes before the window ends
        return out
    d['session'].request = slow_last_read
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'not_written'
    assert count['n'] == 6
    assert reservation(args)['state'] == 'reserved'


def test_reads_get_only_the_remaining_budget_and_none_after_it():
    from datetime import datetime, timedelta, timezone
    import pytest as _p
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API
    now = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)
    seen = []

    class S:
        def request(self, method, url, **kw):
            seen.append(kw['timeout'])
            raise RuntimeError('stop after recording the timeout')
    with _p.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                clock=lambda: now, deadline=now + timedelta(seconds=12))
    assert seen == [12.0]
    with _p.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                clock=lambda: now, deadline=now)
    assert seen == [12.0]                             # no request once the budget is gone


def test_uncertain_ledger_commit_is_reported_as_uncertain(world, monkeypatch):
    import finance_recovery
    import one_clip_settle_cli as cli
    from finance_controls import AmbiguousCommit

    def ambiguous(table, actions, op_id=None, send_guard=None):
        raise AmbiguousCommit('outcome unknown')
    monkeypatch.setattr(finance_recovery, 'commit', ambiguous)
    args, d, ids, _ = world
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out == {'status': 'held', 'ledger': 'uncertain', 'detail': 'AmbiguousCommit',   # round 10: the reason
                   'reason': 'ledger outcome uncertain; reconcile read-only, never re-run settlement'}


def test_hold_before_any_write_says_nothing_was_written(world):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    d['session'].routes.clear()                       # Fal unreachable: nothing can be verified
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'not_written'


# --- review 3 Mediums ----------------------------------------------------------------------------------
def test_a_page_that_finishes_after_the_deadline_is_rejected():
    """Reproduction: the request starts in time, but the streamed body finishes after the cutoff."""
    from datetime import datetime, timedelta, timezone
    import pytest as _p
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API
    t = {'now': datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)}
    deadline = t['now'] + timedelta(seconds=20)

    class Slow:
        status_code = 200

        def iter_content(self, chunk_size):
            yield b'{"items": [], "has_more": false, '
            t['now'] += timedelta(seconds=25)        # the terminal chunk arrives after the cutoff
            yield b'"next_cursor": null}'

        def close(self):
            pass

    class S:
        def request(self, method, url, **kw):
            return Slow()
    with _p.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                clock=lambda: t['now'], deadline=deadline)


def test_bound_finalization_is_sent_once_without_sdk_retries(world, monkeypatch):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    table = args['jobs_table']
    real = table.update_entity
    seen = []

    def spy(*a, **kw):
        if (kw.get('entity') or {}).get('status') == 'completed':
            seen.append(kw.get('retry_total', 'absent'))
        return real(*a, **{k: v for k, v in kw.items() if k != 'retry_total'})
    monkeypatch.setattr(table, 'update_entity', spy)
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    assert seen == [0]


def test_lost_finalization_ack_is_reported_uncertain_not_retried(world, monkeypatch):
    import one_clip_settle_cli as cli
    from azure.core.exceptions import ServiceResponseError
    args, d, ids, _ = world
    table = args['jobs_table']
    real = table.update_entity
    sent = []

    def lost_ack(*a, **kw):
        if (kw.get('entity') or {}).get('status') == 'completed':
            sent.append(1)
            real(*a, **{k: v for k, v in kw.items() if k != 'retry_total'})   # applied...
            raise ServiceResponseError('connection reset')                       # ...ack lost
        return real(*a, **kw)
    monkeypatch.setattr(table, 'update_entity', lost_ack)
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'committed' and out['finalize'] == 'uncertain'
    assert 'never re-run settlement' in out['reason'] and sent == [1]


def test_interrupt_during_the_ledger_commit_reports_uncertain(world, monkeypatch):
    """Ctrl-C while the batch is being sent: never a generic hold; uncertain, reconcile read-only."""
    import finance_recovery
    import one_clip_settle_cli as cli

    def interrupted(table, actions, op_id=None, send_guard=None):
        from deadline_send import emulate_dispatch
        emulate_dispatch(send_guard.options())                                  # dispatched
        raise KeyboardInterrupt()
    monkeypatch.setattr(finance_recovery, 'commit', interrupted)
    args, d, ids, _ = world
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'uncertain' and out.get('interrupted') is True
    assert 'never re-run settlement' in out['reason']


def test_interrupt_before_any_write_reports_not_written(world, monkeypatch):
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    real = d['session'].request

    def interrupted(*a, **kw):
        raise KeyboardInterrupt()
    d['session'].request = interrupted
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'not_written' and out.get('interrupted') is True


# --- review 4 Mediums --------------------------------------------------------------------------------
def test_a_stalled_page_returns_at_the_deadline_and_is_closed():
    """Reproduction: requests' timeout is per-read inactivity; a trickling or stalled response must
    not keep the caller past the deadline. Real wall-clock here."""
    import time
    from datetime import datetime, timedelta, timezone
    import pytest as _p
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API
    closed = []

    class Trickle:
        status_code = 200

        def iter_content(self, chunk_size):
            time.sleep(0.2)
            yield b' '
            time.sleep(2.5)                           # stalls inside one read; no chunk boundary to check at
            yield b' '

        def close(self):
            closed.append(1)

    class S:
        def request(self, method, url, **kw):
            return Trickle()
    start = time.monotonic()
    with _p.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                deadline=datetime.now(timezone.utc) + timedelta(seconds=1.1))
    took = time.monotonic() - start
    assert took < 1.4, took
    for _ in range(40):                               # review 5: the reading thread closes it, not the caller
        if closed:
            break
        time.sleep(0.1)
    assert closed


def test_a_hung_header_phase_returns_at_the_deadline():
    import time
    from datetime import datetime, timedelta, timezone
    import pytest as _p
    from fal_billing_capture import capture, CaptureFailed
    from fal_capture_envelope import API

    class S:
        def request(self, method, url, **kw):
            time.sleep(3)                             # no headers yet
            raise RuntimeError('too late')
    start = time.monotonic()
    with _p.raises(CaptureFailed):
        capture(kind='k', base_url=API + '/x?a=1', items_key='items', session=S(), read_key='k:v',
                deadline=datetime.now(timezone.utc) + timedelta(seconds=1.1))
    assert time.monotonic() - start < 1.4


def _finalize_world(world):
    from finance_controls import load
    import one_clip_settle_cli as cli
    args, d, ids, _ = world
    return args, d, ids, args['jobs_table']


def test_completion_late_at_dispatch_is_not_sent(world):
    """The deadline reaches the transport: a send that would leave after it is refused at dispatch."""
    from datetime import timedelta
    import paid_job_finalization as pf
    import pytest as _p
    args, d, ids, table = _finalize_world(world)
    import one_clip_settle_cli as cli
    from datetime import datetime, timezone
    calls = {'n': 0}
    base = datetime.now(timezone.utc)

    def clock():                                      # in time for the checks, late at the dispatch hook
        calls['n'] += 1
        return base if calls['n'] < 2 else base + timedelta(minutes=10)
    row = table.rows['video', args['job_id']]
    with _p.raises(pf.FinalizationBlocked):
        pf.finalize_paid_job(job_id=args['job_id'], jobs_table=table, finance_table=args['finance_table'],
                             submission_table=args['submission_table'], expect=lambda *a: True,
                             send_deadline=base + timedelta(minutes=5), clock=clock)


def _completion_failure(world, monkeypatch, failure):
    import one_clip_settle_cli as cli
    args, d, ids, table = _finalize_world(world)
    real = table.update_entity

    def fail_after_dispatch(*a, **kw):
        if (kw.get('entity') or {}).get('status') == 'completed':
            from deadline_send import emulate_dispatch
            emulate_dispatch(kw)                                                    # dispatched
            raise failure()
        return real(*a, **kw)
    monkeypatch.setattr(table, 'update_entity', fail_after_dispatch)
    return cli.settle(*ids, enable_settlement=True, deps=d)


def test_http_500_after_dispatch_is_uncertain(world, monkeypatch):
    from azure.core.exceptions import HttpResponseError
    out = _completion_failure(world, monkeypatch, lambda: _http(500))
    assert out['ledger'] == 'committed' and out['finalize'] == 'uncertain'
    assert 'never re-run settlement' in out['reason'] and 're-run settles nothing twice' not in out['reason']


def test_ctrl_c_after_dispatch_is_uncertain(world, monkeypatch):
    out = _completion_failure(world, monkeypatch, KeyboardInterrupt)
    assert out['ledger'] == 'committed' and out['finalize'] == 'uncertain' and out.get('interrupted') is True


def test_412_after_dispatch_is_a_definite_rejection(world, monkeypatch):
    out = _completion_failure(world, monkeypatch, lambda: _http(412))
    assert out['ledger'] == 'committed' and 'finalize' not in out
    assert out['reason'] == 'ledger settled; completion was rejected (not applied); reconcile read-only; never repeat the approved settlement command; any recovery write is a separate decision'
    assert 're-run' not in out['reason'] or 'never' in out['reason']


def test_completion_send_carries_the_remaining_time(world, monkeypatch):
    import one_clip_settle_cli as cli
    args, d, ids, table = _finalize_world(world)
    d['not_after'] = _at(30)
    real = table.update_entity
    seen = {}

    def spy(*a, **kw):
        out = real(*a, **kw)
        if (kw.get('entity') or {}).get('status') == 'completed':
            sent = table.sent_options                 # what the dispatch hook left for the transport
            seen.update({k: sent.get(k) for k in ('retry_total', 'connection_timeout', 'read_timeout')})
        return out
    monkeypatch.setattr(table, 'update_entity', spy)
    assert cli.settle(*ids, enable_settlement=True, deps=d)['status'] == 'completed'
    assert seen['retry_total'] == 0 and 0 < seen['connection_timeout'] <= 30 and 0 < seen['read_timeout'] <= 30


def _http(status):
    from azure.core.exceptions import HttpResponseError
    e = HttpResponseError('status %d' % status)
    e.status_code = status
    return e


# --- review 5 Low: Ctrl-C after an acknowledged completion -------------------------------------------------
def test_ctrl_c_after_acknowledged_completion_reports_applied(world, monkeypatch):
    import one_clip_settle_cli as cli
    import paid_job_finalization as pf
    args, d, ids, _ = world
    real = pf.finalize_paid_job

    def applied_then_interrupted(**kw):
        real(**kw)                                    # marks 'applied'
        raise KeyboardInterrupt()
    monkeypatch.setattr(pf, 'finalize_paid_job', applied_then_interrupted)
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['ledger'] == 'committed' and out['finalize'] == 'applied' and out.get('interrupted') is True
    assert 'not applied' not in out['reason']
    assert 'never re-run settlement' in out['reason']


def test_interrupt_before_the_batch_dispatch_reports_not_written(world, monkeypatch):
    """Review 6: 'sending' is recorded only at the real dispatch; Ctrl-C before it wrote nothing."""
    import finance_recovery
    import one_clip_settle_cli as cli

    def interrupted(table, actions, op_id=None, send_guard=None):
        raise KeyboardInterrupt()
    monkeypatch.setattr(finance_recovery, 'commit', interrupted)
    args, d, ids, _ = world
    out = cli.settle(*ids, enable_settlement=True, deps=d)
    assert out['status'] == 'held' and out['ledger'] == 'not_written' and out.get('interrupted') is True
