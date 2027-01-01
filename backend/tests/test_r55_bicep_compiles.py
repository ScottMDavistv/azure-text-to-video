"""The templates that are new in 5.5 compile. Nothing is sent to Azure. GitHub's runner has the Bicep CLI; elsewhere this is skipped."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

INFRA = Path(__file__).resolve().parents[2] / "infra"
BICEP = shutil.which("bicep")
NEW = ("studio-fal-vault-key-service.bicep", "studio-fal-vault-key-service-app.bicep", "studio-fal-vault-key-saved-alert.bicep")


def test_every_template_of_the_keys_is_in_this_list():
    assert {p.name for p in INFRA.glob("studio-fal-vault-key-*.bicep")} == set(NEW)


@pytest.mark.skipif(BICEP is None, reason="Bicep CLI not installed")
@pytest.mark.parametrize("name", NEW)
def test_it_compiles(name):
    got = subprocess.run([BICEP, "build", "--stdout", str(INFRA / name)], capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout)["resources"], name
    assert "Error" not in got.stderr, got.stderr
