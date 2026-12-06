"""B5 (Scott, 2026-11-29): the two read-only Fal keys are entered at settlement and never stored."""
import getpass
import io
import json
import logging
import os
import subprocess
import sys
import warnings
from uuid import uuid4

import pytest

import one_clip_settle_cli as cli

BILL = 'fkbill01:FAKESECRET-BILLING-x1'
REQ = 'fkreq002:FAKESECRET-REQUESTS-y2'
IDS = [str(uuid4()) for _ in range(3)]
ARGV = ['--job-id', IDS[0], '--project-id', IDS[1], '--owner-id', IDS[2], '--enable-settlement']


class Pipe(io.StringIO):
    def isatty(self):
        return False


class Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture(autouse=True)
def no_keys_in_env(monkeypatch):
    for name in ('FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'FAL_KEY'):
        monkeypatch.delenv(name, raising=False)


def prompts(*values):
    it = iter(values)
    return lambda _label: next(it)


def main_with(monkeypatch, capfd, argv=ARGV, **kw):
    seen = {}

    def factory(billing, requests_key):
        seen['args'] = (billing, requests_key)
        return {'billing_key': billing, 'requests_key': requests_key}

    def fake_settle(*ids, enable_settlement, deps=None):
        seen['settle'] = (ids, enable_settlement, deps)
        seen['env_during'] = (os.environ.get('FAL_BILLING_KEY'), os.environ.get('FAL_REQUESTS_KEY'))
        # a child process (as the Azure CLI credential would start) must not inherit the keys
        # The child reports the two key-variable names it sees and whether any variable holds
        # either key value. Unrelated FAL_* settings of the host (CI sets some) don't matter.
        probe = ('import os, sys; names = sorted(k for k in ("FAL_BILLING_KEY", "FAL_REQUESTS_KEY") if k in os.environ); '
                 'vals = sum(1 for v in os.environ.values() if v in (sys.argv[1], sys.argv[2])); print(names, vals)')
        child = subprocess.run([sys.executable, '-I', '-c', probe, BILL, REQ],
                               capture_output=True, text=True, check=True)
        seen['child_fal_vars'] = child.stdout.strip()
        if enable_settlement is not True:
            return {'status': 'held', 'reason': 'settlement not enabled'}
        return {'status': 'completed', 'replayed': False}

    monkeypatch.setattr(cli, 'settle', fake_settle)
    code = cli.main(argv, deps_factory=kw.pop('deps_factory', factory), **kw)
    return code, seen, capfd.readouterr()


def no_secret(out, *keys):
    text = out.out + out.err
    return all(k not in text for k in keys + ('FAKESECRET',)) and 'Traceback' not in text


@pytest.mark.parametrize("studio_args", [
    ["--studio"],
    ["--studio", "--request-id", "offline-request", "--artifact-sha256", "a" * 64,
     "--artifact-bytes", "100"],
    ["--request-id", "offline-request"],
    ["--artifact-sha256", "a" * 64],
    ["--artifact-bytes", "100"],
])
def test_retired_studio_command_holds_before_keys_or_dependencies(monkeypatch, capfd, studio_args):
    from datetime import datetime, timedelta, timezone

    deadline = (datetime.now(timezone.utc) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr("studio_one_clip.approved_job", lambda *_: True)
    attempts = []

    def forbidden(*_args, **_kwargs):
        attempts.append("unexpected")
        raise AssertionError("Retired Studio path must not ask for keys or open dependencies")

    monkeypatch.setattr(cli, "read_keys", forbidden)
    monkeypatch.setattr(cli, "settle", forbidden)
    code = cli.main(ARGV + ["--not-after", deadline, *studio_args], deps_factory=forbidden)
    out = capfd.readouterr()
    assert code == cli.EXIT_HELD
    assert attempts == []
    assert json.loads(out.out) == {
        "status": "held",
        "reason": "Studio settlement CLI retired; use Studio Admin reconciliation",
    }
    assert out.err == ""


def test_hidden_prompt_keys_stay_in_memory_never_in_env(monkeypatch, capfd):
    code, seen, out = main_with(monkeypatch, capfd, prompt=prompts(BILL, REQ))
    assert code == cli.EXIT_OK and seen['args'] == (BILL, REQ)
    assert seen['settle'][2] == {'billing_key': BILL, 'requests_key': REQ}     # passed explicitly
    assert seen['env_during'] == (None, None)                                   # never exported
    assert seen['child_fal_vars'] == '[] 0'                                      # nothing for a child to inherit
    assert no_secret(out, BILL, REQ)


def test_production_deps_never_touch_the_environment(monkeypatch):
    """D117: this test never reaches a real Azure sign-in. GitHub runners have an az that isn't signed in,
    so the owner-file dependencies are replaced, and any child process (az included) fails the test."""
    import subprocess
    import one_clip_collect_cli
    seen = []

    def fake_owner_file_deps(expected):
        seen.append(expected)
        return {'jobs_table': 'TABLE', 'finance_table': 'FINANCE', 'container': 'CONTAINER'}

    def no_child(*a, **k):
        raise AssertionError('production_deps started a child process: ' + repr(a[:1]))
    monkeypatch.setattr(one_clip_collect_cli, 'owner_file_deps', fake_owner_file_deps)
    monkeypatch.setattr(subprocess, 'Popen', no_child)
    before = dict(os.environ)
    d = cli.production_deps(BILL, REQ)
    assert dict(os.environ) == before
    assert (d['billing_key'], d['requests_key']) == (BILL, REQ)
    from one_clip_collect import APPROVED_OWNER_OID
    assert seen == [APPROVED_OWNER_OID]
    assert d['pinned_event'] is True and d['session'].trust_env is False


@pytest.mark.parametrize('where', ['settle', 'deps'])
def test_failures_give_a_fixed_hold_and_never_the_key(monkeypatch, capfd, where):
    def boom(*a, **k):
        raise RuntimeError('boom with ' + BILL + ' and ' + REQ)
    if where == 'settle':
        monkeypatch.setattr(cli, 'settle', boom)
        code = cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=lambda b, r: {})
    else:
        code = cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=boom)
    out = capfd.readouterr()
    assert code == cli.EXIT_HELD
    want = ({'status': 'held', 'ledger': 'uncertain', 'reason': 'unexpected failure; ledger outcome unknown; '
             'reconcile read-only, never re-run settlement'} if where == 'settle'
            else {'status': 'held', 'reason': 'settlement setup failed'})
    assert json.loads(out.out) == want
    assert out.err == '' and no_secret(out, BILL, REQ)
    assert 'FAL_BILLING_KEY' not in os.environ and 'FAL_REQUESTS_KEY' not in os.environ


def noisy(*_args, **_kw):
    """A dependency that emits diagnostics on every channel before failing, as the Azure SDK
    credential chain can."""
    print('stdout diag ' + BILL)
    print('stderr diag ' + REQ, file=sys.stderr)
    logging.getLogger('azure.identity').warning('credential diag %s', BILL)
    logging.warning('root diag %s', REQ)
    warnings.warn('warning diag ' + BILL)
    os.write(1, ('fd1 diag ' + REQ + '\n').encode())
    os.write(2, ('fd2 diag ' + BILL + '\n').encode())
    subprocess.run([sys.executable, '-I', '-c', 'import sys; print("child out"); print("child err", file=sys.stderr)'])
    raise RuntimeError('boom ' + BILL)


@pytest.mark.parametrize('where', ['deps', 'settle'])
def test_diagnostics_emitted_before_a_failure_never_reach_the_screen(monkeypatch, capfd, where):
    if where == 'settle':
        monkeypatch.setattr(cli, 'settle', noisy)
        code = cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=lambda b, r: {})
    else:
        code = cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=noisy)
    out = capfd.readouterr()
    assert code == cli.EXIT_HELD
    want = ({'status': 'held', 'ledger': 'uncertain', 'reason': 'unexpected failure; ledger outcome unknown; '
             'reconcile read-only, never re-run settlement'} if where == 'settle'
            else {'status': 'held', 'reason': 'settlement setup failed'})
    assert json.loads(out.out.strip()) == want
    assert out.err == ''
    assert 'diag' not in out.out and 'child' not in out.out


def test_streams_logging_and_warnings_are_restored_after_settlement(monkeypatch, capfd):
    streams = (sys.stdout, sys.stderr)
    disabled = logging.root.manager.disable
    code, seen, out = main_with(monkeypatch, capfd, prompt=prompts(BILL, REQ))
    assert code == cli.EXIT_OK and (sys.stdout, sys.stderr) == streams
    assert logging.root.manager.disable == disabled
    assert json.loads(out.out) == {'status': 'completed', 'replayed': False}


def test_interrupt_at_the_prompt_is_a_fixed_hold(monkeypatch, capfd):
    def interrupted(_label):
        raise KeyboardInterrupt()
    code, seen, out = main_with(monkeypatch, capfd, prompt=interrupted)
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert json.loads(out.out) == {'status': 'held', 'reason': 'key entry failed'} and out.err == ''


def test_piped_keys(monkeypatch, capfd):
    code, seen, out = main_with(monkeypatch, capfd, argv=ARGV + ['--keys-stdin'], stdin=Pipe(BILL + '\n' + REQ + '\n'),
                                prompt=lambda _: pytest.fail('prompt used'))
    assert code == cli.EXIT_OK and seen['args'] == (BILL, REQ) and no_secret(out, BILL, REQ)


def test_piped_keys_with_crlf(monkeypatch, capfd):
    code, seen, _ = main_with(monkeypatch, capfd, argv=ARGV + ['--keys-stdin'], stdin=Pipe(BILL + '\r\n' + REQ + '\r\n'))
    assert code == cli.EXIT_OK and seen['args'] == (BILL, REQ)


@pytest.mark.parametrize('data', [
    BILL + '\n',                                  # one line
    BILL + '\n' + REQ,                            # second line incomplete (no newline)
    BILL + '\n' + REQ + '\nextra\n',              # trailing input
    BILL + '\n' + REQ + '\n\n',                   # trailing empty line
    BILL + '\n' + REQ + '\n' + 'x' * 2000,         # oversized
    '',
])
def test_piped_input_must_be_exactly_two_complete_lines(monkeypatch, capfd, data):
    code, seen, out = main_with(monkeypatch, capfd, argv=ARGV + ['--keys-stdin'], stdin=Pipe(data))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert json.loads(out.out)['reason'] == 'piped input must be exactly two key lines'
    assert no_secret(out, BILL, REQ)


def test_keys_stdin_refuses_a_terminal(monkeypatch, capfd):
    code, seen, out = main_with(monkeypatch, capfd, argv=ARGV + ['--keys-stdin'], stdin=Tty(BILL + '\n' + REQ + '\n'))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert json.loads(out.out)['reason'] == '--keys-stdin needs piped input'


@pytest.mark.parametrize('value', ['anything:set-in-shell', ''])
@pytest.mark.parametrize('name', ['FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'FAL_KEY'])
def test_refuses_any_key_variable_in_the_environment_even_empty(monkeypatch, capfd, name, value):
    monkeypatch.setenv(name, value)
    code, seen, out = main_with(monkeypatch, capfd, prompt=lambda _: pytest.fail('prompted'))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert 'must not be set in the environment' in out.out and 'set-in-shell' not in out.out


def test_echo_fallback_fails_closed(monkeypatch, capfd):
    def echoing(_label):
        warnings.warn('Can not control echo on the terminal.', getpass.GetPassWarning)
        return BILL
    code, seen, out = main_with(monkeypatch, capfd, prompt=echoing)
    assert code == cli.EXIT_HELD and 'settle' not in seen and 'use --keys-stdin' in out.out


@pytest.mark.parametrize('pair', [(BILL, BILL), ('', REQ), ('no-colon', REQ), (BILL, 'has space:x'), (BILL, 'k:' + 'x' * 600),
                                  (' ' + BILL, REQ)])
def test_malformed_or_identical_keys_hold_without_settling(monkeypatch, capfd, pair):
    code, seen, out = main_with(monkeypatch, capfd, prompt=prompts(*pair))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert all(k not in out.out for k in pair if len(k) > 3)


def test_without_enable_settlement_no_keys_are_asked(monkeypatch, capfd):
    code, seen, _ = main_with(monkeypatch, capfd, argv=ARGV[:-1], prompt=lambda _: pytest.fail('prompted'))
    assert code == cli.EXIT_HELD and seen['settle'][1] is False and seen['settle'][2] is None


def test_settle_without_supplied_keys_holds():
    out = cli.settle(*IDS, enable_settlement=True, deps=None)
    assert out == {'status': 'held', 'reason': 'read keys not supplied'}


def test_as_a_script_setup_failure_is_one_fixed_line_on_stdout_and_nothing_on_stderr(tmp_path):
    """End to end in a real child process: no storage configured, so setup fails after the keys
    are read. Output must be the fixed HOLD line only; neither key appears anywhere."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    stub = tmp_path / 'stub'
    stub.mkdir()
    # storage that fails at setup, so the child never builds a credential or touches the network
    (stub / 'storage.py').write_text(
        'class PrivateOneClipWriter:\n    pass\n'
        'import logging, os, sys, warnings\n'
        'def get_jobs_table_client():\n'
        '    print("stub stdout diag", flush=True)\n'
        '    print("stub stderr diag", file=sys.stderr, flush=True)\n'
        '    logging.getLogger("azure.identity").warning("DefaultAzureCredential failed (stub)")\n'
        '    warnings.warn("stub warning")\n'
        '    os.write(2, b"stub fd2 diag\\n")\n'
        '    raise RuntimeError("storage unavailable")\n'
        'def get_blob_container_client():\n    raise RuntimeError("storage unavailable")\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FAL_', 'AZURE_'))}
    env.update(PYTHONPATH=os.pathsep.join([str(stub), here]), HTTPS_PROXY='http://127.0.0.1:9',
               HTTP_PROXY='http://127.0.0.1:9', NO_PROXY='')
    proc = subprocess.run([sys.executable, '-m', 'one_clip_settle_cli', *ARGV, '--keys-stdin'],
                          input=BILL + '\n' + REQ + '\n', capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60)
    assert proc.returncode == cli.EXIT_HELD
    assert json.loads(proc.stdout) == {'status': 'held', 'reason': 'settlement setup failed'}
    assert proc.stderr == ''
    assert BILL not in proc.stdout + proc.stderr and REQ not in proc.stdout + proc.stderr


# ---- reviewer finding (7a0972b1): containment must fail closed, and the result line must survive
@pytest.mark.parametrize('fault', ['sink-open', 'redirect-stderr'])
def test_no_dependency_runs_unless_both_descriptors_are_redirected(monkeypatch, capfd, fault):
    ran = []
    real_open, real_dup2 = os.open, os.dup2
    if fault == 'sink-open':
        monkeypatch.setattr(cli.os, 'open', lambda path, *a, **k: (_ for _ in ()).throw(OSError('no sink')) if path == os.devnull else real_open(path, *a, **k))
    else:
        def dup2(src, dst, *a, **k):
            if dst == 2 and src not in (1, 2):
                raise OSError('cannot redirect stderr')
            return real_dup2(src, dst, *a, **k)
        monkeypatch.setattr(cli.os, 'dup2', dup2)
    code = cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=lambda b, r: ran.append(1) or {})
    monkeypatch.undo()
    out = capfd.readouterr()
    assert code == cli.EXIT_HELD and ran == []
    assert json.loads(out.out) == {'status': 'held', 'reason': 'output containment unavailable'} and out.err == ''


WRAPPER = r'''
import os, runpy, sys
fault = sys.argv.pop(1)
real_open, real_dup2 = os.open, os.dup2
state = {'redirected': 0}
def fopen(path, *a, **k):
    if fault == 'sink-open' and path == os.devnull:
        raise OSError('no sink')
    return real_open(path, *a, **k)
def fdup2(src, dst, *a, **k):
    if fault == 'restore-stdout' and dst == 1 and state['redirected'] >= 2:
        raise OSError('cannot restore stdout')          # restoring fd 1 fails; fd 1 stays on the sink
    r = real_dup2(src, dst, *a, **k)
    state['redirected'] += 1
    return r
os.open, os.dup2 = fopen, fdup2
sys.argv[0] = 'one_clip_settle_cli'
runpy.run_module('one_clip_settle_cli', run_name='__main__')
'''


@pytest.mark.parametrize('fault, reason', [('sink-open', 'output containment unavailable'),
                                           ('restore-stdout', 'settlement setup failed')])
def test_as_a_script_containment_faults(tmp_path, fault, reason):
    """Real child process. sink-open: nothing runs (the noisy stub would print if it did).
    restore-stdout: fd 1 cannot be restored, yet the fixed line still arrives on the
    original stdout through the receipt descriptor."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    stub = tmp_path / 'stub'
    stub.mkdir()
    (stub / 'storage.py').write_text(
        'import os, sys\n'
        'class PrivateOneClipWriter:\n    pass\n'
        'def get_jobs_table_client():\n'
        '    os.write(1, b"STUB RAN fd1\\n"); os.write(2, b"STUB RAN fd2\\n")\n'
        '    print("STUB RAN", file=sys.stderr, flush=True)\n'
        '    raise RuntimeError("storage unavailable")\n'
        'def get_blob_container_client():\n    raise RuntimeError("storage unavailable")\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FAL_', 'AZURE_'))}
    env.update(PYTHONPATH=os.pathsep.join([str(stub), here]), HTTPS_PROXY='http://127.0.0.1:9',
               HTTP_PROXY='http://127.0.0.1:9', NO_PROXY='')
    proc = subprocess.run([sys.executable, '-c', WRAPPER, fault, *ARGV, '--keys-stdin'],
                          input=BILL + '\n' + REQ + '\n', capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=60)
    assert proc.returncode == cli.EXIT_HELD, proc.stdout + proc.stderr
    assert json.loads(proc.stdout) == {'status': 'held', 'reason': reason}
    assert proc.stderr == '' and 'STUB RAN' not in proc.stdout
    assert BILL not in proc.stdout + proc.stderr and REQ not in proc.stdout + proc.stderr


def test_ctrl_c_during_containment_teardown_keeps_the_known_result(monkeypatch, capfd):
    """Settle review 6 (Low): settle() returned success, then Ctrl-C arrives while output containment is
    being restored. The known result is kept: finalize applied, interrupted, never re-run."""
    import contextlib
    import json
    real_quiet = cli._quiet

    @contextlib.contextmanager
    def quiet_then_interrupt():
        with real_quiet():
            yield
        raise KeyboardInterrupt()
    monkeypatch.setattr(cli, '_quiet', quiet_then_interrupt)
    code, seen, out = main_with(monkeypatch, capfd, prompt=prompts(BILL, REQ))
    line = json.loads(out.out.strip().splitlines()[-1])
    assert code == cli.EXIT_HELD
    assert line['status'] == 'completed' and line['finalize'] == 'applied' and line['interrupted'] is True
    assert 'never re-run settlement' in line['reason'] and 'unexpected failure' not in out.out
    assert no_secret(out, BILL, REQ)
