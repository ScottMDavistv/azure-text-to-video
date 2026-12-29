"""R184 v3: the adopter job entry (ledger_adopter_main): settings, exit codes, holds. No I/O."""
import io
import json

import pytest

import ledger_adopter_main as lam
import ledger_adopter as la
from ledger_client import COMMITTED

ADOPTER = "00000000-0000-0000-0000-000000000005"


def _env(**over):
    env = {"LV_QUOTE_STORAGE_ACCOUNT": "stq", "LV_QUOTE_TABLE": "LvLedgerF522",
           "LV_ARCHIVE_STORAGE_ACCOUNT": "sta", "LV_ARCHIVE_CONTAINER": "media",
           "AZURE_CLIENT_ID": ADOPTER, "STUDIO_FAL_VAULT_NAME": "kv-textvideo-test",
           "STUDIO_FAL_ADOPTER_CLIENT_ID": ADOPTER, "STUDIO_FAL_ADOPTER_SECRET_VERSION": "d" * 32,
           "STUDIO_FAL_RENDER_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
           "STUDIO_FAL_SETTLEMENT_CLIENT_ID": "00000000-0000-0000-0000-000000000002",
           "STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-0000-0000-000000000004",
           "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "120", "V50_LONG_VIDEO_MAX_SHOTS": "12",
           "V50_LONG_VIDEO_MAX_CONCURRENCY": "1", "V50_LONG_VIDEO_MAX_CENTS": "1200"}
    env.update(over)
    return {k: v for k, v in env.items() if v is not None}


class R:
    def __init__(self, kind, result=None, code=None):
        self.kind, self.result, self.code = kind, result, code


class Client:
    def __init__(self, fence, approval=None):
        self.fence, self.approval, self.reads, self.final = fence, approval, [], None

    def read(self, name, args=None):
        self.reads.append(name)
        if name == "pending_finals":                              # 5.3: the ledger's own work list
            done = self.approval is not None and self.approval.result.get("state") == "complete"
            return R(COMMITTED, {"approvals": ["q1"] if done and self.final is None else []})
        if name == "final":
            return R(COMMITTED, self.final) if self.final else R("refused", code="not_found")
        return self.fence if name == "fence" else self.approval

    def command(self, name, args):
        if name == "start_final_try":
            return R(COMMITTED, {"tries": 1})
        assert name == "record_final" and self.final is None
        self.final = {"blobKey": args["blob_key"], "blobEtag": args["blob_etag"], "sizeBytes": args["size_bytes"],
                      "sha256": args["sha256"]}
        return R(COMMITTED, {"recorded": True})


FINAL = {"blobKey": "k", "blobEtag": '"e"', "sizeBytes": 1, "sha256": "x"}


def _quote():
    from types import SimpleNamespace as NS
    return NS(quote_id="q1", project_id="p1", quote_digest="d1", shot_endpoint=lambda s: "fal-ai/x", shots=(NS(duration_s=5), NS(duration_s=5), NS(duration_s=5)))


def _main(env, *, args=(), client=None, deps=None, connect_error=None):
    out = io.StringIO()

    def connect(e):
        if connect_error:
            raise connect_error
        return client
    code = lam.main(list(args), env=env, connect=connect, deps=deps, out=out)
    return code, json.loads(out.getvalue())


@pytest.mark.parametrize("over", [{"LV_QUOTE_TABLE": None}, {"V50_LONG_VIDEO_MAX_CENTS": None}, {"AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},
                                  {"STUDIO_FAL_ADOPTER_SECRET_VERSION": "latest"},
                                  {"STUDIO_FAL_COLLECTOR_CLIENT_ID": None}, {"STUDIO_FAL_COLLECTOR_CLIENT_ID": ADOPTER},
                                  {"STUDIO_FAL_ADOPTER_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
                                   "AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000001"}])
def test_bad_settings_are_refused_before_any_connection(over):
    called = []
    out = io.StringIO()
    code = lam.main([], env=_env(**over), connect=lambda e: called.append(1), deps={}, out=out)
    assert code == 3 and called == [] and "refused" in json.loads(out.getvalue())


def test_writer_connection_failure_is_exit_4_and_dependency_failure_is_exit_5(monkeypatch):
    from ledger_identity import LedgerConfigError
    assert _main(_env(), connect_error=LedgerConfigError("writer unreachable"))[0] == 4

    def boom(env):
        raise RuntimeError("vault said no: secret-value-must-not-leak")
    monkeypatch.setattr(lam, "_production", boom)
    code, rep = _main(_env(), client=Client(R(COMMITTED, None)))
    assert code == 5 and rep["refused"] == "adopter dependencies unavailable" and "leak" not in json.dumps(rep)


def test_usage_error_is_64():
    assert _main(_env(), args=["bogus"], client=Client(R(COMMITTED, None)), deps={"fal": 0, "container": 0,
                 "load": 0, "validate": 0})[0] == 64


def test_no_fence_is_idle_and_an_unread_fence_halts():
    deps = {"fal": None, "container": None, "load": None, "validate": None}
    assert _main(_env(), client=Client(R(COMMITTED, None)), deps=deps) == (0, {"job": "adopter", "idle": True})
    code, rep = _main(_env(), client=Client(R("unavailable")), deps=deps)
    assert code == 2 and rep["halted"] == "fence_unread"


def test_a_quote_that_does_not_match_the_approval_is_held_and_nothing_is_adopted(monkeypatch):
    calls = []
    monkeypatch.setattr(la, "adopt_shot", lambda *a, **k: calls.append(1))
    c = Client(R(COMMITTED, {"approvalId": "q1"}), R(COMMITTED, {"quoteDigest": "other", "project": "p1"}))
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None)
    assert code == 2 and rep["held"] == "quote_mismatch" and calls == []


def test_shots_are_adopted_strictly_in_order_and_assembly_waits_for_complete(monkeypatch):
    states = iter([la.ARCHIVED, la.RUNNING, la.ARCHIVED])
    seen = []
    monkeypatch.setattr(la, "adopt_shot", lambda c, f, b, shot, validate: (seen.append(shot.position) or next(states), ""))
    assembled = []
    c = Client(R(COMMITTED, {"approvalId": "q1"}), R(COMMITTED, {"quoteDigest": "d1", "project": "p1", "state": "running"}))
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None, assemble=lambda *a: assembled.append(1))
    assert code == 0 and seen == [1, 2] and rep["allArchived"] is False and assembled == []

    monkeypatch.setattr(la, "adopt_shot", lambda *a, **k: (la.ARCHIVED, ""))
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None, assemble=lambda *a: assembled.append(1))
    assert code == 0 and rep["allArchived"] is True and assembled == []          # approval not yet complete

    c.approval = R(COMMITTED, {"quoteDigest": "d1", "project": "p1", "state": "complete"})
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None, assemble=lambda *a: dict(FINAL))
    assert code == 0 and rep["final"] == FINAL and c.final == FINAL              # 5.3: and its receipt recorded
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None, assemble=lambda *a: assembled.append(1))
    assert code == 0 and "final" not in rep and assembled == []                   # once only


def test_an_assembly_hold_is_exit_2_in_both_modes():
    def held(*a):
        raise la.AdopterHeld("final_mismatch")
    c = Client(R(COMMITTED, None), R(COMMITTED, {"quoteDigest": "d1", "project": "p1", "state": "complete"}))
    code, rep = lam.tick(c, None, None, lambda q: _quote(), validate=None, assemble=held)
    assert code == 2 and rep["finalHeld"] == {"q1": "final_mismatch"} and c.final is None
    code, rep = lam.assemble_only(c, None, lambda q: _quote(), "q1", assemble=held)
    assert code == 2 and rep["finalHeld"] == "final_mismatch"
