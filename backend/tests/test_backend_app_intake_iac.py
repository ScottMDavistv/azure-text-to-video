"""API template: Entra v2 project-route settings, intake and external ingress all default off."""
import re
from pathlib import Path

import pytest

import project_oidc

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "infra/backend-app.bicep").read_text()


def param_default(name):
    match = re.search(rf"^param {name} string = '([^']*)'$", TEXT, re.M)
    assert match, name
    return match.group(1)


def env_value(name):
    match = re.search(rf"name: '{name}'\n\s+value: ([^\n]+)", TEXT)
    assert match, name
    return match.group(1).strip()


def test_switches_default_off_and_owner_empty():
    assert param_default("enableProjectRoutes") == "false"
    assert param_default("enableOneClipIntake") == "false"
    assert param_default("oneClipIntakeOwnerId") == ""
    assert param_default("ownerIngressCidr") == ""


def test_intake_needs_routes_intake_and_owner_together():
    assert ("var intakeOn = enableProjectRoutes == 'true' && enableOneClipIntake == 'true' "
            "&& !empty(oneClipIntakeOwnerId)") in TEXT
    assert env_value("ENABLE_ONE_CLIP_INTAKE") == "intakeOn ? 'true' : 'false'"
    assert env_value("ONE_CLIP_INTAKE_OWNER_ID") == "intakeOn ? oneClipIntakeOwnerId : ''"
    assert env_value("ENABLE_PROJECT_ROUTES") == env_value("ENABLE_AUTHENTICATED_VIDEO_JOBS") == "enableProjectRoutes"


def test_external_ingress_only_with_one_owner_allow_rule():
    assert "var externalIngress = !empty(ownerIngressCidr)" in TEXT
    assert "external: externalIngress" in TEXT
    rules = TEXT.split("ipSecurityRestrictions:")[1].split("] : []")[0]
    assert rules.count("action: 'Allow'") == 1 and "ipAddressRange: ownerIngressCidr" in rules
    assert "allowInsecure: false" in TEXT
    assert "external: true" not in TEXT


def test_legacy_job_api_auth_unchanged():
    assert "secretRef: 'jobs-api-access-token'" in TEXT
    assert env_value("ALLOW_UNAUTHENTICATED_DEV") == "'false'"


def test_default_oidc_settings_pass_the_runtime_validator(monkeypatch):
    tenant, app = param_default("entraTenantId"), param_default("apiClientId")
    expand = lambda v: v.strip("'").replace("${entraTenantId}", tenant)
    monkeypatch.setenv("PROJECT_OIDC_ISSUER", expand(env_value("PROJECT_OIDC_ISSUER")))
    monkeypatch.setenv("PROJECT_OIDC_JWKS_URL", expand(env_value("PROJECT_OIDC_JWKS_URL")))
    assert env_value("PROJECT_OIDC_AUDIENCE") == "apiClientId"
    monkeypatch.setenv("PROJECT_OIDC_AUDIENCE", app)   # v2 tokens: aud is the bare client ID
    issuer, audience, _ = project_oidc.oidc_config()
    assert issuer.endswith("/v2.0") and audience == app


@pytest.mark.parametrize("name", ["ENABLE_PAID_FAL_WORKER", "ENABLE_FAL_ONE_CLIP", "FAL_KEY",
                                  "FAL_BILLING_KEY", "FAL_REQUESTS_KEY"])
def test_api_never_gets_paid_switches_or_fal_keys(name):
    assert f"name: '{name}'" not in TEXT
