"""R184 v3: the adopter's vault lane reads only fal-adopter-read, at a pinned version, as its own identity."""
import contextlib
from datetime import datetime, timedelta, timezone

import pytest

import studio_vault_credentials as v

ADOPTER = "00000000-0000-0000-0000-000000000005"


def _env(**over):
    env = {"STUDIO_FAL_VAULT_NAME": "kv-textvideo-test",
           "STUDIO_FAL_RENDER_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
           "STUDIO_FAL_SETTLEMENT_CLIENT_ID": "00000000-0000-0000-0000-000000000002",
           "STUDIO_FAL_COLLECTOR_CLIENT_ID": "00000000-0000-0000-0000-000000000003",
           "STUDIO_FAL_ADOPTER_CLIENT_ID": ADOPTER, "AZURE_CLIENT_ID": ADOPTER,
           "STUDIO_FAL_ADOPTER_SECRET_VERSION": "d" * 32}
    env.update(over)
    return {k: val for k, val in env.items() if val is not None}


def test_the_adopter_reads_only_its_own_pinned_secret_as_its_own_identity():
    url, client_id, refs = v._config(_env(), "adopter")
    assert client_id == ADOPTER and refs == (("fal-adopter-read", "d" * 32),)
    for over in ({"AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000002"},          # running as settlement
                 {"STUDIO_FAL_ADOPTER_CLIENT_ID": "00000000-0000-0000-0000-000000000003"},  # shared with collector
                 {"STUDIO_FAL_ADOPTER_CLIENT_ID": "00000000-0000-0000-0000-000000000001",
                  "AZURE_CLIENT_ID": "00000000-0000-0000-0000-000000000001"},             # shared with render
                 {"STUDIO_FAL_ADOPTER_CLIENT_ID": "not-a-guid", "AZURE_CLIENT_ID": "not-a-guid"},
                 {"STUDIO_FAL_ADOPTER_SECRET_VERSION": "latest"},
                 {"STUDIO_FAL_ADOPTER_SECRET_VERSION": None},
                 {"FAL_KEY": "x"}):
        with pytest.raises(ValueError):
            v._config(_env(**over), "adopter")


def test_read_adopter_key_returns_the_one_value_and_never_reads_another_secret():
    reads, seen = [], []

    class Secret:
        def __init__(self, url, name, version):
            self.id = f"{url}/secrets/{name}/{version}"
            self.value = "adopterid:adoptersecret"
            self.properties = type("P", (), {"expires_on": datetime.now(timezone.utc) + timedelta(days=90),
                                             "not_before": None, "enabled": True})()

    @contextlib.contextmanager
    def factory(url, cid):
        seen.append(cid)

        class Client:
            def get_secret(self, name, version, logging_enable=False):
                reads.append((name, version))
                return Secret(url, name, version)
        yield Client()
    assert v.read_adopter_key(env=_env(), client_factory=factory) == "adopterid:adoptersecret"
    assert reads == [("fal-adopter-read", "d" * 32)] and seen == [ADOPTER]


def test_a_vault_failure_returns_no_key():
    class Client:
        def get_secret(self, name, version, logging_enable=False):
            raise RuntimeError("forbidden")

    @contextlib.contextmanager
    def factory(url, cid):
        yield Client()
    with pytest.raises(v.VaultCredentialUnavailable):
        v.read_adopter_key(env=_env(), client_factory=factory)
