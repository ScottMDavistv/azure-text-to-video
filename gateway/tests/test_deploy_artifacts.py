"""Offline checks of the redirect preview and the deployment template text."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("redirect_preview", ROOT / "scripts" / "v43_studio_redirect_preview.py")
rp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rp)

CODESPACE = "https://synthetic-codespace-5173.app.github.dev"   # fixture; real value is read back
BASE = {"appId": rp.STUDIO_SPA_CLIENT_ID, "signInAudience": "AzureADMyOrg",
        "spa": ["http://localhost:5173", CODESPACE]}


def test_preview_adds_exactly_one_redirect_and_preserves_the_rest():
    out = rp.preview(json.loads(json.dumps(BASE)))
    assert out["proposed"] == ["http://localhost:5173", CODESPACE, rp.NEW_REDIRECT]
    assert out["added"] == [rp.NEW_REDIRECT] and out["removed"] == [] and out["applied"] is False
    assert out["rollbackPatchBody"] == {"spa": {"redirectUris": BASE["spa"]}}
    plus = [line for line in out["diff"].splitlines() if line.startswith("+") and not line.startswith("+++")]
    minus = [line for line in out["diff"].splitlines() if line.startswith("-") and not line.startswith("---")]
    assert plus == ["+" + rp.NEW_REDIRECT] and minus == []


@pytest.mark.parametrize("change", [
    {"appId": "a5a09b74-aead-455f-9de7-9b844c8a8465"},
    {"signInAudience": "AzureADMultipleOrgs"},
    {"spa": [CODESPACE]},
    {"spa": ["http://localhost:5173", rp.NEW_REDIRECT]},
    {"spa": ["http://localhost:5173", rp.NEW_REDIRECT + "/"]},
    {"spa": ["http://localhost:5173", "http://localhost:5173"]},
    {"spa": None},
])
def test_preview_refuses_unexpected_registrations(change):
    with pytest.raises(rp.PreviewRefused):
        rp.preview({**BASE, **change})


def test_preview_redirect_matches_frontend_and_gateway_pins():
    from studio_owner_gateway import pins
    core = (ROOT / "frontend" / "src" / "entraAuthCore.ts").read_text()
    assert f"'{rp.NEW_REDIRECT}'" in core
    assert rp.NEW_REDIRECT == pins.STUDIO_ORIGIN
    assert rp.STUDIO_SPA_CLIENT_ID == pins.STUDIO_SPA_CLIENT_ID


def test_template_is_one_owner_only_read_entry():
    text = (ROOT / "infra" / "v43-studio-owner-gateway.bicep").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    assert re.findall(r"^resource (\w+) '([^']+)'(?: existing)?", code, re.M) == [
        ("runtimeEnvironment", "Microsoft.App/managedEnvironments@2025-07-01"),
        ("pullIdentity", "Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31"),
        ("gateway", "Microsoft.App/containerApps@2025-07-01"),
    ]
    assert code.count(" existing = {") == 2
    assert "var appName = 'ca-textvideo-studio-owner-v43'" in code
    assert "var environmentName = 'cae-textvideo-priv'" in code
    assert "resourceGroup().name == 'rg-textvideo-r4-window'" in code
    assert "lifecycle: 'None'" in code and "allowInsecure: false" in code
    assert "ipAddressRange: '${ownerIngressIp}/32'" in code
    assert "secrets: []" in code and "corsPolicy" not in code
    for forbidden in ("roleAssignments", "Microsoft.Storage", "Microsoft.ContainerRegistry/registries'",
                      "ca-textvideo-api-priv", "Microsoft.Graph", "ALLOW_WRITE", "ENABLE_WRITE"):
        assert forbidden not in code
    env_names = re.findall(r"\{ name: '([A-Z_]+)', value", code)
    assert env_names == ["STUDIO_OWNER_ENTRA_OBJECT_ID", "STUDIO_OWNER_PROJECT_ID"]
