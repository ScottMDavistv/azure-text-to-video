"""B5 (Scott, 2026-11-29): the two read-only Fal keys are entered at settlement and never stored."""
import getpass
import io
import json
import os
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


def main_with(monkeypatch, capsys, argv=ARGV, **kw):
    seen = {}

    def factory(billing, requests_key):
        seen['args'] = (billing, requests_key)
        os.environ['FAL_BILLING_KEY'], os.environ['FAL_REQUESTS_KEY'] = billing, requests_key   # what production_deps does
        return 'DEPS'

    def fake_settle(*ids, enable_settlement, deps=None):
        seen['settle'] = (ids, enable_settlement, deps)
        seen['env_during'] = (os.environ.get('FAL_BILLING_KEY'), os.environ.get('FAL_REQUESTS_KEY'))
        if enable_settlement is not True:
            return {'status': 'held', 'reason': 'settlement not enabled'}
        return {'status': 'completed', 'replayed': False}

    monkeypatch.setattr(cli, 'settle', fake_settle)
    code = cli.main(argv, deps_factory=factory, **kw)
    return code, seen, capsys.readouterr()


def test_hidden_prompt_keys_used_for_one_run_then_removed(monkeypatch, capsys):
    code, seen, out = main_with(monkeypatch, capsys, prompt=prompts(BILL, REQ))
    assert code == cli.EXIT_OK and seen['args'] == (BILL, REQ)
    assert seen['env_during'] == (BILL, REQ)                     # in this process only, for the run
    assert 'FAL_BILLING_KEY' not in os.environ and 'FAL_REQUESTS_KEY' not in os.environ
    assert BILL not in out.out + out.err and REQ not in out.out + out.err


def test_keys_removed_even_when_settlement_raises(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError('settlement failed')
    monkeypatch.setattr(cli, 'settle', boom)
    with pytest.raises(RuntimeError):
        cli.main(ARGV, prompt=prompts(BILL, REQ), deps_factory=lambda b, r: os.environ.update(FAL_BILLING_KEY=b, FAL_REQUESTS_KEY=r))
    assert 'FAL_BILLING_KEY' not in os.environ and 'FAL_REQUESTS_KEY' not in os.environ


def test_piped_keys(monkeypatch, capsys):
    code, seen, _ = main_with(monkeypatch, capsys, argv=ARGV + ['--keys-stdin'], stdin=Pipe(BILL + '\n' + REQ + '\n'),
                              prompt=lambda _: pytest.fail('prompt used'))
    assert code == cli.EXIT_OK and seen['args'] == (BILL, REQ)


def test_keys_stdin_refuses_a_terminal(monkeypatch, capsys):
    code, seen, out = main_with(monkeypatch, capsys, argv=ARGV + ['--keys-stdin'], stdin=Tty(BILL + '\n' + REQ + '\n'))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert json.loads(out.out)['reason'] == '--keys-stdin needs piped input'


@pytest.mark.parametrize('name', ['FAL_BILLING_KEY', 'FAL_REQUESTS_KEY', 'FAL_KEY'])
def test_refuses_keys_already_in_the_environment(monkeypatch, capsys, name):
    monkeypatch.setenv(name, 'anything:set-in-shell')
    code, seen, out = main_with(monkeypatch, capsys, prompt=lambda _: pytest.fail('prompted'))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert 'must not be set in the environment' in out.out and 'set-in-shell' not in out.out


def test_echo_fallback_fails_closed(monkeypatch, capsys):
    def echoing(_label):
        warnings.warn('Can not control echo on the terminal.', getpass.GetPassWarning)
        return BILL
    code, seen, out = main_with(monkeypatch, capsys, prompt=echoing)
    assert code == cli.EXIT_HELD and 'settle' not in seen and 'use --keys-stdin' in out.out


@pytest.mark.parametrize('pair', [(BILL, BILL), ('', REQ), ('no-colon', REQ), (BILL, 'has space:x'), (BILL, 'k:' + 'x' * 600)])
def test_malformed_or_identical_keys_hold_without_settling(monkeypatch, capsys, pair):
    code, seen, out = main_with(monkeypatch, capsys, prompt=prompts(*pair))
    assert code == cli.EXIT_HELD and 'settle' not in seen
    assert all(k not in out.out for k in pair if len(k) > 3)


def test_without_enable_settlement_no_keys_are_asked(monkeypatch, capsys):
    code, seen, _ = main_with(monkeypatch, capsys, argv=ARGV[:-1], prompt=lambda _: pytest.fail('prompted'))
    assert code == cli.EXIT_HELD and seen['settle'][1] is False and seen['settle'][2] is None


def test_settle_without_supplied_keys_holds():
    out = cli.settle(*IDS, enable_settlement=True, deps=None)
    assert out == {'status': 'held', 'reason': 'read keys not supplied'}
