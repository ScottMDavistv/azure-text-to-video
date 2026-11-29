"""Evaluate the API template's owner-ID and ingress-IP validators with the real Bicep CLI.

The var block is taken verbatim from infra/backend-app.bicep, the two params become
literal vars, and `bicep console` evaluates the result. Skipped when Bicep is absent."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEXT = (ROOT / "infra/backend-app.bicep").read_text()
BICEP = shutil.which("bicep")
pytestmark = pytest.mark.skipif(BICEP is None, reason="Bicep CLI not installed")


def block(first, last):
    lines = [l for l in TEXT.splitlines() if l.startswith("var ")]
    start = next(i for i, l in enumerate(lines) if l.startswith(f"var {first} "))
    end = next(i for i, l in enumerate(lines) if l.startswith(f"var {last} "))
    return lines[start:end + 1]


def evaluate(param, value, first, last, result):
    script = [f"var {param} = '{value}'", *block(first, last), result, ""]
    proc = subprocess.run([BICEP, "console"], input="\n".join(script), capture_output=True, text=True, timeout=60)
    out = [l.strip() for l in proc.stdout.splitlines() if l.strip() in ("true", "false")]
    assert out, proc.stdout + proc.stderr
    return out[-1] == "true"


def ingress(value):
    return evaluate("ownerIngressIp", value, "ownerIpForCheck", "externalIngress", "externalIngress")


def owner(value):
    # intakeOn needs the two switches; evaluate the owner check itself
    return evaluate("oneClipIntakeOwnerId", value, "ownerIdForCheck", "ownerIdValid", "ownerIdValid")


@pytest.mark.parametrize("ip", ["1.2.3.4", "203.0.113.7", "255.255.255.255", "0.0.0.0"])
def test_canonical_ipv4_opens(ip):
    assert ingress(ip) is True


@pytest.mark.parametrize("ip", ["", "01.2.3.4", "1.2.3.4/24", "::1", "::", "2001:db8::", "::ffff:1.2.3.4",
                                "1.2.3.4.", "1.2.3", " 1.2.3.4"])
def test_anything_else_stays_internal(ip):
    assert ingress(ip) is False


@pytest.mark.parametrize("oid", ["00000000-0000-4000-8000-000000000000", "0123abcd-ef01-4abc-9def-0123456789ab"])
def test_canonical_owner_id_accepted(oid):
    assert owner(oid) is True


@pytest.mark.parametrize("oid", ["", "0123ABCD-ef01-4abc-9def-0123456789ab", "0123abcg-ef01-4abc-9def-0123456789ab",
                                 "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz", "0123abcd-ef01-4abc-9def-0123456789a",
                                 "0123abcdef01-4abc-9def-0123456789ab-", "0123abcd-ef01-4abc-9def-0123456789ab0",
                                 "0123abcd_ef01_4abc_9def_0123456789ab", "{0123abc-ef01-4abc-9def-0123456789ab}"])
def test_non_canonical_owner_id_rejected(oid):
    assert owner(oid) is False
