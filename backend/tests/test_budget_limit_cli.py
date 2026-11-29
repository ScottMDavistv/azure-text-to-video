"""BLOCKER7 owner CLI: check by default, create the two $1.00 USD limits once, never overwrite."""
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import jwt
import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from cryptography.hazmat.primitives.asymmetric import rsa

import budget_limit_cli as cli
import project_oidc
from finance_controls import PARTITION
from restricted_onboarding_cli import APP_ID, TENANT, oidc_environment

ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PROJECT = str(uuid4())
ADMIN_USER = str(uuid4())


def digest(sub):
    return hashlib.sha256((ISSUER + "|" + sub).encode()).hexdigest()


def token(sub="scott", **changes):
    now = datetime.now(timezone.utc)
    claims = {"iss": ISSUER, "aud": APP_ID, "tid": TENANT, "sub": sub, "ver": "2.0",
              "iat": int(now.timestamp()), "exp": int((now + timedelta(hours=1)).timestamp()),
              "scp": "access_as_user"}
    claims.update(changes)
    return jwt.encode(claims, KEY, algorithm="RS256", headers={"kid": "fixture-key"})


class Entity(dict):
    metadata = {"etag": 'W/"1"'}


class Table:
    def __init__(self, *, project_status="active", mapped=("scott",)):
        self.rows = {}
        self.writes = 0
        self.fail_next_commit = None
        for sub in mapped:
            self.rows[("project-oidc-users", digest(sub))] = {"active": True, "userId": ADMIN_USER}
        if project_status:
            self.rows[("projects", PROJECT)] = {"RowKey": PROJECT, "name": "R3 pilot",
                                                 "ownerId": ADMIN_USER, "status": project_status}

    def get_entity(self, *, partition_key, row_key):
        try:
            return Entity(self.rows[(partition_key, row_key)])
        except KeyError:
            raise ResourceNotFoundError("absent") from None

    def submit_transaction(self, actions, **_):
        if self.fail_next_commit:
            error, self.fail_next_commit = self.fail_next_commit, None
            if callable(error):
                error(self, actions)
            raise error if isinstance(error, Exception) else HttpResponseError("lost")
        for op, entity in actions:
            assert op == "create"
            key = (entity["PartitionKey"], entity["RowKey"])
            if key in self.rows:
                raise ResourceExistsError("exists")
        for _, entity in actions:
            self.rows[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)
        self.writes += 1

    def limit(self, scope):
        return self.rows.get((PARTITION, scope))


class KeyCache:
    def get(self, url, kid):
        assert url.endswith("/discovery/v2.0/keys") and kid == "fixture-key"
        return KEY.public_key()


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setattr(project_oidc, "CACHE", KeyCache())
    for name in oidc_environment():
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def policy(tmp_path):
    path = tmp_path / "finance-policy.json"
    path.write_text(json.dumps({"tenantId": TENANT, "apiClientId": APP_ID,
                                "storageAccount": cli.ACCOUNT, "tableName": cli.TABLE,
                                "financeAdminDigests": [digest("scott")]}))
    path.chmod(0o600)
    return path


def run(policy, table, *extra, tok=None, stdin=None, capsys=None):
    argv = ["--admin-policy", str(policy), "--project-id", PROJECT, *extra]
    code = cli.main(argv, prompt=lambda _: tok or token(), stdin=stdin,
                    table_factory=lambda: table)
    out = capsys.readouterr() if capsys else None
    return code, out


def test_check_is_default_and_writes_nothing(policy, capsys):
    table = Table()
    code, out = run(policy, table, capsys=capsys)
    assert code == cli.EXIT_OK and table.writes == 0
    assert "CHECK ONLY" in out.out and out.out.count('"state": "absent"') == 2


def test_execute_creates_both_usd_limits_once(policy, capsys):
    table = Table()
    code, out = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_OK and table.writes == 2
    for scope in ("global:fal", "project:" + PROJECT):
        row = table.limit(scope)
        assert (row["ceilingCents"], row["currency"], row["reservedCents"], row["spentCents"]) == (100, "USD", 0, 0)
    assert "PASS" in out.out
    code, out = run(policy, table, "--execute-writes", capsys=capsys)  # rerun: nothing new
    assert code == cli.EXIT_OK and table.writes == 2
    assert out.out.count('"state": "matching"') == 2


def test_partial_state_finishes_only_the_missing_limit(policy, capsys):
    table = Table()
    table.rows[(PARTITION, "global:fal")] = {"ceilingCents": 100, "currency": "USD",
                                            "reservedCents": 0, "spentCents": 0}
    code, _ = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_OK and table.writes == 1 and table.limit("project:" + PROJECT)


@pytest.mark.parametrize("existing", [
    {"ceilingCents": 500, "currency": "USD", "reservedCents": 0, "spentCents": 0},
    {"ceilingCents": 100, "reservedCents": 0, "spentCents": 0},          # legacy, no currency
    {"ceilingCents": 100, "currency": "USD", "reservedCents": 90, "spentCents": 20},
])
def test_any_differing_existing_limit_holds_without_writes(policy, capsys, existing):
    table = Table()
    table.rows[(PARTITION, "global:fal")] = existing
    code, out = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_HOLD and table.writes == 0 and "HOLD" in out.out
    assert table.limit("project:" + PROJECT) is None


def test_ambiguous_commit_is_decided_by_read_back(policy, capsys):
    table = Table()
    def commit_then_lose_ack(tbl, actions):
        for _, entity in actions:
            tbl.rows[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)
    table.fail_next_commit = commit_then_lose_ack
    code, out = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_OK and table.limit("global:fal")["ceilingCents"] == 100


def test_failed_write_holds_and_stops(policy, capsys):
    table = Table()
    table.fail_next_commit = HttpResponseError("boom")
    code, out = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_HOLD and table.limit("global:fal") is None
    assert table.limit("project:" + PROJECT) is None   # stopped before the second scope


@pytest.mark.parametrize("tok,mapped", [
    (token("someone-else"), ("scott", "someone-else")),   # registered but not a finance admin
    (token("scott", aud=f"api://{APP_ID}"), ("scott",)),   # not a real v2 audience
    (token("scott", scp="other"), ("scott",)),
    (token("scott", tid=str(uuid4())), ("scott",)),
    (token("scott"), ()),                                  # verified but unregistered
])
def test_unauthorized_tokens_write_nothing(policy, capsys, tok, mapped):
    table = Table(mapped=mapped)
    code, out = run(policy, table, "--execute-writes", tok=tok, capsys=capsys)
    assert code == cli.EXIT_BLOCKED and table.writes == 0
    assert tok not in out.out + out.err


@pytest.mark.parametrize("status", [None, "archived"])
def test_missing_or_inactive_project_blocks(policy, capsys, status):
    table = Table(project_status=status)
    code, _ = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_BLOCKED and table.writes == 0


def test_token_from_piped_stdin_and_never_printed(policy, capsys):
    tok = token()
    class Pipe(io.StringIO):
        def isatty(self):
            return False
    table = Table()
    code = cli.main(["--admin-policy", str(policy), "--project-id", PROJECT, "--token-stdin"],
                    prompt=lambda _: pytest.fail("prompt used"), stdin=Pipe(tok + "\n"),
                    table_factory=lambda: table)
    out = capsys.readouterr()
    assert code == cli.EXIT_OK and tok not in out.out + out.err


def test_token_stdin_refuses_a_terminal(policy, capsys):
    class Tty(io.StringIO):
        def isatty(self):
            return True
    code = cli.main(["--admin-policy", str(policy), "--project-id", PROJECT, "--token-stdin"],
                    stdin=Tty(token() + "\n"), table_factory=Table)
    assert code == cli.EXIT_BLOCKED


@pytest.mark.parametrize("edit", [
    lambda d: d.update(financeAdminDigests=[]),
    lambda d: d.update(financeAdminDigests=["ABC"]),
    lambda d: d.update(tenantId=str(uuid4())),
    lambda d: d.update(apiClientId=str(uuid4())),
    lambda d: d.update(storageAccount="other"),
])
def test_policy_file_must_be_exact(policy, capsys, edit):
    data = json.loads(policy.read_text()); edit(data); policy.write_text(json.dumps(data))
    table = Table()
    code, _ = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_BLOCKED and table.writes == 0


def test_group_writable_policy_rejected(policy, capsys):
    policy.chmod(0o664)
    table = Table()
    code, _ = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_BLOCKED and table.writes == 0


def test_project_id_must_be_canonical(policy, capsys):
    table = Table()
    code = cli.main(["--admin-policy", str(policy), "--project-id", PROJECT.upper()],
                    prompt=lambda _: token(), table_factory=lambda: table)
    assert code == cli.EXIT_BLOCKED


def test_ceiling_is_the_reviewed_constant_not_an_argument():
    assert cli.PILOT_CEILING_CENTS == 100
    with pytest.raises(SystemExit):
        cli.main(["--admin-policy", "x", "--project-id", PROJECT, "--ceiling-cents", "5000"])


def test_operator_cli_audience_is_the_v2_client_id():
    env = oidc_environment()
    assert env["PROJECT_OIDC_AUDIENCE"] == APP_ID
    assert env["PROJECT_OIDC_ISSUER"] == ISSUER


def test_ambiguous_admin_mapping_blocks_even_the_check(policy, capsys):
    data = json.loads(policy.read_text())
    data["financeAdminDigests"].append(digest("scott-alias"))
    policy.write_text(json.dumps(data))
    table = Table(mapped=("scott", "scott-alias"))   # two admin identities -> one user
    code, _ = run(policy, table, capsys=capsys)
    assert code == cli.EXIT_BLOCKED and table.writes == 0


def test_pass_needs_fresh_read_of_both_limits(policy, capsys):
    """Reviewer repro: global ceiling changed to 200 while the project limit was being created."""
    table = Table()
    original = table.submit_transaction
    def racing(actions, **kw):
        original(actions, **kw)
        if any(e["RowKey"].startswith("project:") for _, e in actions):
            table.rows[(PARTITION, "global:fal")]["ceilingCents"] = 200
    table.submit_transaction = racing
    code, out = run(policy, table, "--execute-writes", capsys=capsys)
    assert code == cli.EXIT_HOLD and "PASS" not in out.out and "final-conflict" in out.out


def test_getpass_echo_fallback_fails_closed(policy, capsys):
    import getpass, warnings
    def echoing_prompt(_):
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning)
        return token()
    table = Table()
    code = cli.main(["--admin-policy", str(policy), "--project-id", PROJECT, "--execute-writes"],
                    prompt=echoing_prompt, table_factory=lambda: table)
    assert code == cli.EXIT_BLOCKED and table.writes == 0
    assert "pipe the token" in capsys.readouterr().err


def test_second_concurrent_writer_is_blocked(policy, capsys, tmp_path):
    lock_path = str(tmp_path / "lock")
    held = cli.single_writer_lock(lock_path)
    try:
        table = Table()
        code = cli.main(["--admin-policy", str(policy), "--project-id", PROJECT, "--execute-writes"],
                        prompt=lambda _: token(), table_factory=lambda: table, lock_path=lock_path)
        assert code == cli.EXIT_BLOCKED and table.writes == 0
    finally:
        held.close()
