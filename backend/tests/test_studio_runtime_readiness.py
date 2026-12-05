from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest

from one_clip_fixtures import Table
from studio_runtime_readiness import PARTITION, config_hash, publish, read_public

NOW = datetime(2026, 12, 5, tzinfo=timezone.utc)
PROJECT, RENDER, SETTLEMENT = (str(UUID(int=i)) for i in range(1, 4))
ENV = {
    "STUDIO_FAL_VAULT_NAME": "offline-vault",
    "STUDIO_FAL_RENDER_CLIENT_ID": RENDER,
    "STUDIO_FAL_SETTLEMENT_CLIENT_ID": SETTLEMENT,
    "STUDIO_FAL_RENDER_SECRET_VERSION": "1" * 32,
    "STUDIO_FAL_BILLING_SECRET_VERSION": "2" * 32,
    "STUDIO_FAL_REQUESTS_SECRET_VERSION": "3" * 32,
}


class FixtureTable(Table):
    def create_entity(self, entity, **kwargs):
        assert kwargs == {"retry_total": 0, "permit_redirects": False}
        return super().create_entity(entity)


def save(table, checked=NOW, expires=NOW + timedelta(days=1), role="render", client_id=RENDER):
    publish(table, project=PROJECT, role=role, client_id=client_id, config=config_hash(ENV, role),
            checked=checked, expires=expires)


def test_readiness_returns_only_status_and_dates_and_expires_on_rotation():
    table = FixtureTable()
    save(table)
    row = table.rows[PARTITION, f"{PROJECT}:render"]
    row["rawDiagnostic"] = "never-return-this"
    read = read_public(table, PROJECT, env=ENV, now=NOW)
    assert read["render"] == {"state": "verified", "checked_at": NOW.isoformat(),
                              "expires_at": (NOW + timedelta(days=1)).isoformat()}
    assert read["settlement"]["state"] == "unverified"
    for env in (dict(ENV, STUDIO_FAL_RENDER_SECRET_VERSION="4" * 32),
                dict(ENV, STUDIO_FAL_VAULT_NAME="other-vault"),
                dict(ENV, STUDIO_FAL_RENDER_CLIENT_ID=SETTLEMENT)):
        assert read_public(table, PROJECT, env=env, now=NOW)["render"]["state"] == "unverified"


def test_failed_probe_reports_unavailability_and_cannot_be_overwritten_by_older_success():
    table = FixtureTable()
    save(table)
    save(table, NOW + timedelta(seconds=1), None)
    with pytest.raises(ValueError, match="stale"):
        save(table)
    assert read_public(table, PROJECT, env=ENV, now=NOW + timedelta(minutes=1))["render"] == {
        "state": "unavailable", "checked_at": (NOW + timedelta(seconds=1)).isoformat(), "expires_at": None}
    assert read_public(table, PROJECT, env=ENV, now=NOW + timedelta(minutes=16))["render"]["state"] == "unverified"


@pytest.mark.parametrize("field,value", [
    ("clientId", SETTLEMENT), ("role", "settlement"), ("projectId", SETTLEMENT),
    ("checkedAt", (NOW + timedelta(seconds=1)).isoformat()), ("expiresAt", NOW.isoformat()),
])
def test_unbound_and_future_readiness_never_displays_verified(field, value):
    table = FixtureTable()
    save(table)
    table.rows[PARTITION, f"{PROJECT}:render"][field] = value
    assert read_public(table, PROJECT, env=ENV, now=NOW)["render"]["state"] == "unverified"
