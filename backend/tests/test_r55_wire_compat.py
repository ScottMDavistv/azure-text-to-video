"""Release 5.5 (R219, offline): the comparison of old and new programs over the ledger's wire notices a difference, and finds none
where there is none. The whole comparison (``wire_compat.py`` with its own list of tests) is run by hand before the install."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/rollout/rehearsal"))
import wire_compat as wc  # noqa: E402

FEW = ("test_r184_owner_preview.py",)
LIVE = "adf00c33c6a74629c4c30cbd447d8a9dff0b6eb6"               # 5.4.4


@pytest.fixture
def copy(tmp_path):
    """The client's side only: its programs and the protocol."""
    (tmp_path / "backend").mkdir()
    for p in [*(ROOT / "backend").glob("*.py"), *(ROOT / "backend").glob("*.json")]:
        shutil.copy(p, tmp_path / "backend")
    return tmp_path


def test_a_client_that_expects_something_else_is_noticed(copy):
    n, unseen, bad = wc.compare(ROOT, copy, FEW)
    assert n > 20 and bad == [] and "/v1/read/activation" not in unseen and "/v1/commands/mark_sending" in unseen      # it says what it did not see
    path = copy / "backend/ledger_writer_protocol.json"
    doc = json.loads(path.read_text())
    doc["readTypes"]["activation"].pop("vaultVersion")
    path.write_text(json.dumps(doc))
    assert {b["path"] for b in wc.compare(ROOT, copy, FEW)[2]} == {"/v1/read/activation"}


def test_the_live_client_understands_todays_writer(tmp_path):
    if subprocess.run(["git", "cat-file", "-e", LIVE], cwd=ROOT, capture_output=True).returncode:
        pytest.skip("the live release is not in this copy of the repository")
    tar = subprocess.run(["git", "archive", LIVE, "backend"], cwd=ROOT, capture_output=True, check=True).stdout
    subprocess.run(["tar", "x", "-C", str(tmp_path)], input=tar, check=True)
    assert wc.compare(ROOT, tmp_path, FEW)[2] == []
