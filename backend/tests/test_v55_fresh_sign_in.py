"""R208, R259: only a sign-in made after the action was opened, with a second factor, by the owner, counts."""
import sys as _sys
from pathlib import Path as _Path

_sys.path.insert(0, str(_Path(__file__).resolve().parents[2] / "gateway"))               # GitHub's run has only the backend on its path

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from fresh_sign_in import MAX_AGE, START_LIFETIME, NotFresh, check_fresh_sign_in, verify_fresh_sign_in
from project_oidc import ProjectIdentityError, ProjectScopeDenied

TENANT = "00000000-0000-4000-8000-0000000000aa"
APP = "00000000-0000-4000-8000-0000000000bb"
STUDIO = "00000000-0000-4000-8000-0000000000cc"
OWNER = "00000000-0000-4000-8000-0000000000dd"
OTHER = "00000000-0000-4000-8000-0000000000ee"
NOW = datetime(2027, 1, 2, 12, 0, 0, 400000, tzinfo=timezone.utc)
START = NOW - timedelta(seconds=90)
ISSUER = f"https://login.microsoftonline.com/{TENANT}/v2.0"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def claims(**changes):
    base = {"oid": OWNER, "tid": TENANT, "auth_time": int((NOW - timedelta(seconds=30)).timestamp()),
            "amr": ["pwd", "mfa"], "iat": int(NOW.timestamp())}
    return {k: v for k, v in {**base, **changes}.items() if v is not ...}


def check(now=NOW, started_at=START, owner=OWNER, **changes):
    return check_fresh_sign_in(claims(**changes), owner_object_id=owner, started_at=started_at, now=now)


def refused(code, **kw):
    with pytest.raises(NotFresh) as caught:
        check(**kw)
    assert caught.value.code == str(caught.value) == code


def at(delta):
    return int((NOW + delta).timestamp())


def test_a_new_sign_in_with_a_second_factor_passes():
    ok = check()
    assert ok.object_id == OWNER and ok.signed_in_at == datetime.fromtimestamp(claims()["auth_time"], timezone.utc)


def test_the_issue_time_never_stands_in_for_the_sign_in_time():
    refused("sign_in_time_missing", auth_time=...)
    refused("sign_in_not_new", auth_time=at(-timedelta(hours=3)), iat=int(NOW.timestamp()))


@pytest.mark.parametrize("value", [True, 0, -1, 2 ** 40, 1.5, "1798891200", [], {}])
def test_an_odd_sign_in_time_refuses(value):
    refused("sign_in_time_unreadable", auth_time=value)


def test_a_sign_in_from_before_the_action_was_opened_refuses():
    refused("sign_in_not_new", auth_time=int(START.timestamp()) - 6)
    assert check(auth_time=int(START.timestamp()) - 5)
    assert check(auth_time=int(START.timestamp()))


def test_a_sign_in_in_the_future_or_too_old_refuses():
    refused("sign_in_time_unreadable", auth_time=at(timedelta(seconds=6)))
    start = NOW - timedelta(minutes=8)
    refused("sign_in_too_old", started_at=start, auth_time=at(-MAX_AGE - timedelta(seconds=1)))
    assert check(started_at=start, auth_time=at(-MAX_AGE) + 1)


def test_an_action_that_was_opened_too_long_ago_or_in_the_future_refuses():
    refused("sign_in_start_expired", started_at=NOW - START_LIFETIME - timedelta(seconds=1))
    refused("sign_in_start_expired", started_at=NOW + timedelta(seconds=6))


@pytest.mark.parametrize("amr,code", [
    (..., "second_factor_not_reported"), (None, "second_factor_not_reported"), ([], "second_factor_missing"),
    (["pwd"], "second_factor_missing"), (["pwd", "otp"], "second_factor_missing"), (["MFA"], "second_factor_missing"),
    ("mfa", "second_factor_unreadable"), (["mfa", 1], "second_factor_unreadable"), ({"mfa": 1}, "second_factor_unreadable")])
def test_without_a_reported_second_factor_it_refuses(amr, code):
    refused(code, amr=amr)


def test_another_account_refuses():
    refused("sign_in_wrong_account", oid=OTHER)
    refused("sign_in_wrong_account", oid=...)
    refused("sign_in_wrong_account", tid=None)
    refused("sign_in_wrong_account", owner="")
    refused("sign_in_wrong_account", owner=OWNER.upper())


def test_one_sign_in_has_one_id_however_many_tokens_are_made_from_it():
    first = check(uti="first-token")
    again = check(uti="second-token", iat=at(timedelta(seconds=3)), now=NOW + timedelta(seconds=4))
    assert first.sign_in_id == again.sign_in_id
    assert check(auth_time=claims()["auth_time"] + 1).sign_in_id != first.sign_in_id


def test_times_without_a_zone_are_a_programming_error():
    with pytest.raises(TypeError):
        check(started_at=datetime(2027, 1, 2, 12))
    with pytest.raises(NotFresh, match="unreadable"):
        check_fresh_sign_in(None, owner_object_id=OWNER, started_at=START, now=NOW)


# ---------------------------------------------------------------- the whole token, for the API's audience
@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv("PROJECT_OIDC_ISSUER", ISSUER)
    monkeypatch.setenv("PROJECT_OIDC_JWKS_URL", f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys")
    monkeypatch.setenv("PROJECT_OIDC_AUDIENCE", APP)


def signed(key=KEY, **changes):
    now = datetime.now(timezone.utc)
    body = {"iss": ISSUER, "aud": APP, "tid": TENANT, "oid": OWNER, "sub": "s", "azp": STUDIO, "scp": "access_as_user",
            "iat": int(now.timestamp()), "exp": int((now + timedelta(hours=1)).timestamp()),
            "auth_time": int(now.timestamp()) - 20, "amr": ["pwd", "mfa"], **changes}
    return jwt.encode(body, key, algorithm="RS256", headers={"kid": "k"})


def verify(token, client_id=STUDIO):
    jwks = MagicMock()
    jwks.get_signing_key_from_jwt.return_value = MagicMock(key=KEY.public_key())
    return verify_fresh_sign_in(token, owner_object_id=OWNER, client_id=client_id,
                                started_at=datetime.now(timezone.utc) - timedelta(seconds=60),
                                jwks_client_factory=lambda _: jwks)


def test_a_signed_token_passes_and_a_silent_renewal_of_an_old_sign_in_does_not(configured):
    assert verify(signed()).object_id == OWNER
    with pytest.raises(NotFresh, match="sign_in_not_new"):
        verify(signed(auth_time=int(datetime.now(timezone.utc).timestamp()) - 3600))


def test_signature_audience_client_scope_and_configuration_are_checked_first(configured):
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    for token, error in [(signed(stranger), ProjectIdentityError), (signed(aud=OTHER), ProjectIdentityError),
                         (signed(tid=OTHER), ProjectIdentityError), (signed(azp=OTHER), ProjectScopeDenied),
                         (signed(scp="other"), ProjectScopeDenied), ("", ProjectIdentityError)]:
        with pytest.raises(error):
            verify(token)
    with pytest.raises(NotFresh, match="not_configured"):
        verify(signed(), client_id="")


def test_without_a_record_of_the_start_the_age_still_counts():
    assert check(started_at=None, auth_time=at(-MAX_AGE) + 1)
    refused("sign_in_too_old", started_at=None, auth_time=at(-MAX_AGE - timedelta(seconds=1)))
    refused("second_factor_not_reported", started_at=None, amr=...)
    with pytest.raises(TypeError):
        check_fresh_sign_in(claims(), owner_object_id=OWNER, now=NOW)      # leaving it out is never silent


# ---------------------------------------------------------------- the shape agreed for R259
USER, PROJECT = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"


@pytest.fixture
def api(configured, monkeypatch):
    """The real owner check of the API and the real token check, over a table and signing keys in memory."""
    from contextlib import contextmanager
    import fresh_sign_in
    import long_video_routes as lv
    import project_oidc
    from project_models import ProjectRole, ProjectStatus
    state = {"role": ProjectRole.OWNER}
    table = MagicMock()
    table.get_entity.return_value = {"active": True, "userId": USER}

    @contextmanager
    def tables():
        yield table, None
    monkeypatch.setattr(lv, "_ledger_tables", tables)
    monkeypatch.setattr(lv, "get_project", lambda t, p: MagicMock(project_id=p, status=ProjectStatus.ACTIVE))
    monkeypatch.setattr(lv, "get_membership_role", lambda t, p, u: state["role"] if u == USER else None)
    monkeypatch.setattr(project_oidc.CACHE, "get", lambda url, kid: KEY.public_key())
    monkeypatch.setenv("ENABLE_PROJECT_ROUTES", "true")
    monkeypatch.setenv("ENABLE_AUTHENTICATED_VIDEO_JOBS", "true")
    state["table"], state["module"] = table, fresh_sign_in
    return state


def ask(token, more=()):
    from starlette.datastructures import Headers
    from fresh_sign_in import proven
    return proven(PROJECT, Headers(raw=[(b"authorization", b"Bearer " + token.encode()), *more]))


def not_proven(code, *args, **kw):
    with pytest.raises(NotFresh) as caught:
        ask(*args, **kw)
    assert caught.value.code == code and caught.value.__cause__ is None
    return caught.value


def studio(**changes):
    from fresh_sign_in import STUDIO_CLIENT
    return signed(**{"azp": STUDIO_CLIENT, **changes})


def test_proven_gives_the_owners_user_id(api):
    assert ask(studio()) == USER


def test_proven_refuses_everything_else_without_a_word_of_the_token(api):
    from project_models import ProjectRole
    now = int(datetime.now(timezone.utc).timestamp())
    for code, token in [("sign_in_too_old", studio(auth_time=now - 301)), ("sign_in_time_missing", studio(auth_time=None)),
                        ("second_factor_missing", studio(amr=["pwd"])), ("second_factor_not_reported", studio(amr=None)),
                        ("sign_in_unclear", signed()), ("sign_in_unreadable", "a.b.c")]:
        error = not_proven(code, token)
        assert token not in repr(error) and OWNER not in repr(error)
    not_proven("sign_in_unreadable", studio(), more=[(b"authorization", b"Bearer x")])
    api["role"] = ProjectRole.ADMIN
    not_proven("sign_in_wrong_account", studio())
    api["role"] = ProjectRole.OWNER
    api["table"].get_entity.side_effect = RuntimeError("storage away")
    not_proven("sign_in_unclear", studio())


def test_a_missing_header_refuses(api):
    from fresh_sign_in import proven
    for headers in ({}, {"authorization": None}, {"authorization": "Basic x"}):
        with pytest.raises(NotFresh, match="unreadable"):
            proven(PROJECT, headers)


def test_the_pinned_client_is_the_one_the_gateway_pins():
    from fresh_sign_in import STUDIO_CLIENT
    from studio_owner_gateway import pins
    assert STUDIO_CLIENT == pins.STUDIO_SPA_CLIENT_ID


def test_no_argument_of_the_claims_script_can_break_az_on_windows():
    """There az is a batch file: brackets, quotes, "&", "|", "<", ">", "^" or "%" in an argument change the command."""
    import re
    from pathlib import Path
    text = (Path(__file__).resolve().parents[2] / "frontend/sign-in-check/sign_in_claims.ps1").read_text()
    calls = re.findall(r"Az-Json @\((.*?)\)(?:\s*\||\s*$)", text, re.M)
    assert len(calls) == 4
    for call in calls:
        for word in re.findall(r"'([^']*)'|\"([^\"]*)\"", call):
            assert not re.search(r"[()'\"&|<>^%\s]", "".join(word)), word


@pytest.mark.parametrize("amr,code", [(["fido", "mfa"], None), (["mfa", "fido", "rsa"], None), (["pwd", "mfa"], "passkey_missing"), (["mfa"], "passkey_missing"), (["FIDO", "mfa"], "passkey_missing"),
                                      (["fido"], "second_factor_missing"), ([], "second_factor_missing"), (None, "second_factor_not_reported"), ("fido mfa", "second_factor_unreadable"), (["fido", "mfa", 1], "second_factor_unreadable")])
def test_a_change_of_a_fal_key_needs_a_passkey_and_the_second_factor_both_reported(amr, code):
    """WorkSpace, Jan 1, 2027, after the live test: fido alone is no proof, and mfa after a password can come from an earlier sign-in."""
    ask = lambda **k: check_fresh_sign_in(claims(amr=amr, **k), owner_object_id=OWNER, started_at=START, now=NOW, passkey=True)  # noqa: E731
    if code is None:
        assert ask().object_id == OWNER
        with pytest.raises(NotFresh, match="sign_in_not_new|sign_in_too_old"):
            ask(auth_time=int(NOW.timestamp()) - 900)
    else:
        with pytest.raises(NotFresh, match=f"^{code}$"):
            ask()
