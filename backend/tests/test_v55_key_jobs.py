"""R206, R207, R210: the jobs' side, the service's image, its rights in Azure, and the table that connects the ledger."""
import ast
import inspect
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import fal_key_jobs as jobs
import ledger_client as client_types
import ledger_wire_schema as wire
from fal_capacity_ledger import LedgerRefused
from ledger_client import COMMITTED, REFUSED, UNAVAILABLE
from ledger_key_names import ENTRIES, PURPOSES
from ledger_key_names import KEY_COMMANDS, KEY_READS, KEY_REFUSALS
from ledger_key_versions import KeyVersions, METHODS
from test_r184_capacity_ledger import ACCOUNT
from test_r184_protocol_v3 import H
from test_v55_key_versions import FP, NEW, V, World, w  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]


class Client:
    """A job's ledger client over the real commands, held to the typed contract in both directions."""

    def __init__(self, world, caller):
        self.w, self.caller, self.away = world, caller, False

    def _call(self, name, args, roles, required, optional, answer, nullable=False):
        if self.away:
            return SimpleNamespace(kind=UNAVAILABLE, code=None, result=None)
        args = args or {}
        assert self.caller.role in roles and set(required) <= set(args) <= set(required) | set(optional)
        assert all(client_types.ARG_TYPES[{**required, **optional}[k]](v) for k, v in args.items()), args
        try:
            got = getattr(self.w.k, METHODS[name])(self.caller, **args)
        except LedgerRefused as exc:
            assert exc.code in client_types.REFUSALS[422], exc.code
            return SimpleNamespace(kind=REFUSED, code=exc.code, result=None)
        assert (got is None and nullable) or wire.shape_ok(answer, got), (name, got)
        return SimpleNamespace(kind=COMMITTED, code=None, result=got)

    def command(self, name, args=None):
        roles, _, required, optional, answer = KEY_COMMANDS[name]
        return self._call(name, args, roles, required, optional, answer)

    def read(self, name, args=None):
        roles, required, answer, nullable = KEY_READS[name]
        return self._call(name, args, roles, required, {}, answer, nullable)


def test_the_contract_fits_the_code():
    methods = {n for n, f in inspect.getmembers(KeyVersions, inspect.isfunction) if not n.startswith("_")}
    assert set(METHODS) == set(KEY_COMMANDS) | set(KEY_READS)
    assert set(METHODS.values()) == methods - {"start_values", "permit_values", "read_keys_end", "may_return", "stamp", "sending"}
    for name in METHODS:
        given = set(inspect.signature(getattr(KeyVersions, METHODS[name])).parameters)
        row = KEY_COMMANDS.get(name)
        accepted = set(row[2]) | set(row[3]) if row else set(KEY_READS[name][1])
        assert given - {"self", "caller", "token", "sign_in"} == accepted, name
        assert ("token" in given) is bool(row and row[1]), name
    source = "".join((BACKEND / f).read_text() for f in ("ledger_key_versions.py", "sign_in_claims.py"))
    assert all(f'"{code}"' in source for code in KEY_REFUSALS)


def test_off_means_that_nothing_is_asked_and_half_set_stops():
    assert jobs.switched_on({}) is False and jobs.switched_on({"LEDGER_KEY_VERSIONS": "0"}) is False
    assert jobs.switched_on({"LEDGER_KEY_VERSIONS": "1"}) is True
    for odd in ("", "true", "yes", "2", " 1"):
        with pytest.raises(jobs.KeyVersionUnknown):
            jobs.switched_on({"LEDGER_KEY_VERSIONS": odd})


def test_a_job_reads_exactly_the_version_the_ledger_names(w):           # noqa: F811
    """Through the jobs' own, unchanged reading of the vault."""
    from studio_vault_credentials import _config, _read_secrets, _COLLECTOR
    ids = {"STUDIO_FAL_RENDER_CLIENT_ID": "00000000-0000-4000-8000-000000000001", "STUDIO_FAL_SETTLEMENT_CLIENT_ID": "00000000-0000-4000-8000-000000000002",
           "STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-4000-8000-000000000003", "AZURE_CLIENT_ID": "00000000-0000-4000-8000-000000000003",
           "STUDIO_FAL_VAULT_NAME": "kv-made-up", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION": "9" * 32}
    client = Client(w, w.collector)
    env = jobs.key_env(client, ids, ("billing", "requests"))
    assert _config(env, "collector")[2] == ((ENTRIES["billing"], V["billing"]), (ENTRIES["requests"], V["requests"]))
    assert ids["STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"] == "9" * 32 and "fal-billing-read" in str(_read_secrets(ids, _COLLECTOR))
    assert jobs.to_prove(client, ("billing", "requests")) is None
    w.saved("billing")
    assert jobs.to_prove(client, ("billing", "requests")) == "billing"
    proof = jobs.key_env(client, ids, ("billing", "requests"), proof="billing")
    assert _config(proof, "collector")[2] == ((ENTRIES["billing"], NEW), (ENTRIES["requests"], V["requests"]))
    with pytest.raises(jobs.KeyVersionUnknown):                         # the vault holds another key than the recorded one
        jobs.begin_use(client, "billing", NEW, "other:x", proof=True)
    uid = w.full_run(proof="billing")
    assert jobs.tell_proof(client, uid, True) == "active"
    assert jobs.key_env(client, ids, ("billing",))["STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"] == NEW


def test_without_an_answer_the_job_has_no_version(w):                   # noqa: F811
    client = Client(w, w.collector)
    client.away = True
    for call in (lambda: jobs.key_env(client, {}, ("billing",)), lambda: jobs.to_prove(client, ("billing",))):
        with pytest.raises(jobs.KeyVersionUnknown):
            call()
    with pytest.raises(jobs.KeyVersionUnknown):
        jobs.key_env(Client(World(started=False), w.collector), {}, ("billing",))
    other = Client(w, w.collector)
    other.read = lambda *_: SimpleNamespace(kind=COMMITTED, code=None, result={"entry": "fal-billing-read", "version": V["billing"]})
    with pytest.raises(jobs.KeyVersionUnknown):
        jobs.key_env(other, {}, ("billing",))


class Fal:
    """Fal's key list, as ``key_policy_attestation`` reads it."""

    def __init__(self, keys, username="someone"):
        self.keys, self.username = keys, username

    def begin(self): pass

    def end(self): pass

    def get(self, *_): return {"username": self.username}

    def pages(self, *_): return self.keys


def test_the_balance_reader_answers_with_fals_own_words(w, monkeypatch):  # noqa: F811
    import ledger_evidence_source as source
    monkeypatch.setattr(source, "account_fingerprint", lambda name: ACCOUNT if name == "someone" else "another")
    client, kid = Client(w, w.collector), "made-up-key-id"
    fp = __import__("hashlib").sha256(kid.encode()).hexdigest()
    listed = {"key_id": kid, "mode": "custom", "permissions": w.rights("billing"), "expires_at": w.fal("billing")["expiresAt"]}
    assert jobs.answer_check(client, Fal([listed]), ACCOUNT) is None                     # nothing asked, nothing read
    for fal, state, reason in [(Fal([listed]), "passed", None), (Fal([]), "refused", "key_not_from_account"),
                               (Fal([listed], "stranger"), "refused", "key_not_from_account"),
                               (Fal([{**listed, "expires_at": None}]), "refused", "key_without_end_date"),
                               (Fal([{**listed, "permissions": ["models:requests:submit"]}]), "refused", "key_wrong_rights")]:
        cid = w.k.open_check(w.api, purpose="billing", key_id_fp=fp)["checkId"]
        assert jobs.answer_check(client, fal, ACCOUNT) == state
        assert w.k.read_check(w.api, check_id=cid)["reason"] == reason
    w.k.open_check(w.api, purpose="billing", key_id_fp=fp)
    assert jobs.answer_check(client, Fal([{"odd": 1}]), ACCOUNT) == "key_list_unread"
    assert jobs.answer_check(client, Fal([listed, {**listed, "permissions": []}]), ACCOUNT) == "key_list_unread"     # one key twice


def test_the_mark_finds_an_unclear_write_without_reading_a_value(w):    # noqa: F811
    permit = w.permit(w.check("clip"))
    got = w.k.use_permit(w.keys, permit=permit, key_id_fp=H("new"))
    mark, end = got["mark"], datetime.fromisoformat(got["vaultExpiresAt"]).replace(microsecond=0)
    w.clock.step(minutes=10)
    whole = dict(version=NEW, tags={"permit-mark": mark}, enabled=True, expires_on=end)
    for odd in ({"enabled": False}, {"expires_on": None}, {"expires_on": end + timedelta(days=1)}):      # the mark alone is not enough
        listing = lambda entry, odd=odd: [tuple({**whole, **odd}[k] for k in ("version", "tags", "enabled", "expires_on"))]      # noqa: E731
        assert jobs.settle_unclear(Client(w, w.adopter), listing) == "vault_unexpected"
    assert int(w.row("keypermit:" + w.acct()["keyPermitId"])["looks"]) == 3                # each look counts, so ADMIN can end it
    assert jobs.settle_unclear(Client(w, w.adopter), lambda entry: []) == "unclear"
    props = [SimpleNamespace(version=V["clip"], tags=None, enabled=True, expires_on=None), SimpleNamespace(**whole)]
    vault = SimpleNamespace(list_properties_of_secret_versions=lambda entry: props if entry == ENTRIES["clip"] else 1 / 0)
    assert jobs.settle_unclear(Client(w, w.collector), jobs.vault_versions(vault)) is None
    assert jobs.settle_unclear(Client(w, w.adopter), lambda entry: 1 / 0) == "vault_unread"
    assert jobs.settle_unclear(Client(w, w.adopter), jobs.vault_versions(vault)) == "saved"
    assert w.slot("clip")["candidate"]["version"] == NEW


# ---------------------------------------------------------------- R206, R207: rights, network, image
BICEP = (BACKEND.parent / "infra" / "studio-fal-vault-key-service.bicep").read_text()


def test_the_role_has_two_rights_on_exactly_the_four_entries():
    assert re.findall(r"'(Microsoft\.KeyVault/vaults/secrets/[A-Za-z]+/action)'", BICEP) == [
        "Microsoft.KeyVault/vaults/secrets/setSecret/action", "Microsoft.KeyVault/vaults/secrets/update/action"]
    names = re.search(r"existing = \[for name in \[(.*?)\]", BICEP, re.S)[1]
    assert re.findall(r"'([a-z-]+)'", names) == list(ENTRIES.values())
    assert BICEP.count("roleAssignments@") == 1 and "scope: falSecrets[i]" in BICEP and "range(0, 4)" in BICEP


def test_the_template_cannot_open_the_vault_or_touch_its_lock():
    code = "\n".join(line.split("//")[0] for line in BICEP.splitlines())
    for word in ("publicNetworkAccess", "networkAcls", "ipRules", "locks", "accessPolicies", "value:", "vaults/secrets@2023-07-01' = "):
        assert word not in code
    assert re.findall(r"^resource (\w+) '[^']+' (existing )?=", code, re.M) == [
        ("vault", "existing "), ("falSecrets", "existing "), ("writerRole", ""), ("writeEachSecret", "")]


def test_the_services_image_holds_its_own_closure_and_nothing_else():
    recipe = (BACKEND / "Dockerfile.keys").read_text()
    copied = set(re.findall(r"(?<![\w/])\w+\.(?:py|json)", "\n".join(x for x in recipe.splitlines() if x.startswith("COPY")).replace(" ./", " ")))
    local, seen, todo = {p.stem for p in BACKEND.glob("*.py")}, set(), ["fal_key_service/service"]
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        for node in ast.walk(ast.parse((BACKEND / f"{name}.py").read_text())):
            found = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            todo += [m.split(".")[0] for m in found if m.split(".")[0] in local]
    assert copied == {f"{n}.py" for n in seen if "/" not in n} | {"ledger_writer_protocol.json", "fal_key_service.py"}
    worker = (BACKEND / "Dockerfile.worker").read_text()
    assert "COPY fal_key_service/service.py ./fal_key_service.py" in recipe
    line = lambda text: next(x for x in text.splitlines() if x.startswith("FROM "))          # noqa: E731
    assert line(recipe) == line(worker) and "--require-hashes" in recipe and "ffmpeg" not in recipe.lower().split("user")[1]
    assert "\nUSER 10001:10001\n" in recipe and re.findall(r"^(?:ENV|ARG) .*KEY.*$", recipe, re.M) == ["ENV FAL_KEY_SERVICE_ADDRESS=0.0.0.0"]      # an address, never a key


def _code(name):
    return "\n".join(line.split("//")[0] if "https://" not in line else line for line in (BACKEND.parent / "infra" / name).read_text().splitlines())


def test_the_services_app_is_private_single_and_off_by_default():
    code = _code("studio-fal-vault-key-service-app.bicep")
    assert "external: false" in code and "allowInsecure: false" in code and "maxReplicas: 1" in code and "param activate bool = false" in code
    assert "roleAssignments" not in code and "secrets:" not in code and "secretRef" not in code
    service = (BACKEND / "fal_key_service" / "service.py").read_text() + (BACKEND / "ledger_identity.py").read_text() + (BACKEND / "fal_key_callers.py").read_text()
    for name in re.findall(r"(?:name: '|^  )([A-Z][A-Z_]{5,})", code, re.M):
        assert f'"{name}"' in service, name


def test_the_email_looks_for_exactly_the_services_line():
    from ledger_key_names import notice_line
    code = _code("studio-fal-vault-key-saved-alert.bicep")
    assert 'tostring(line.event) in ("fal-key-saved", "fal-key-unclear")' in code and "name: 'notice'" in code and "param activate bool = false" in code
    from test_v55_key_service import KEY, Port, Secrets, URL, packet, permit
    from fal_key_service.service import KeyService, KeyVault
    w, lines = World(), []                                                   # the real line, as the alert will read it
    s = SimpleNamespace(w=w, service=KeyService(Port(w), KeyVault(URL, None, client=Secrets()), log=lambda text, flush: lines.append(text)))
    one = permit(s)
    s.service.save({"permit": one, "packet": packet(s.service.open({"permit": one})["key"], one)})
    assert [json.loads(x) for x in lines] == [{"event": "fal-key-saved", "purpose": "billing", "notice": "billing-000001"}] and KEY not in lines[0]
    assert notice_line({"event": "fal-key-saved", "purpose": "billing", "notice": "billing-000001"}) == lines[0]
