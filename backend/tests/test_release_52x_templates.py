"""The public 5.2.x deployment templates hold no account values, and the renderer refuses anything incomplete."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[2]
FOLDER = ROOT / "deploy" / "templates" / "release-5.2.x"
TEMPLATES = sorted(FOLDER.glob("*.template"))
DOCS = [ROOT / "docs" / n for n in ("release-5.2.x.md", "release-5.2.x-runbook.md", "release-5.2.x-scripts.csv")]
spec = importlib.util.spec_from_file_location("render_template", FOLDER / "render_template.py")
rt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rt)

FORBIDDEN = {
    "guid": r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    "ip address": r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])",
    "email": r"\b[\w.+-]+@[\w-]+\.[a-z]{2,}\b",
    "azure host": r"\b[a-z0-9][a-z0-9.-]*\.(?:azurecontainerapps\.io|vault\.azure\.net|blob\.core\.windows\.net|table\.core\.windows\.net)",
    "registry name": r"\bacr[a-z]*\d[a-z0-9]*",
    "storage or vault name": r"\b(?:stvr|kv-vr-)[a-z0-9-]+",
    "private path": r"(?i)[a-z]:\\users\\|/home/[a-z]",
    "account fingerprint": r"\bfal-[0-9a-f]{16,}",
}


def values():
    return {n: "a1" for t in TEMPLATES for n in rt.names(t.read_text(encoding="utf-8"))}


def test_every_public_file_is_free_of_account_values():
    files = [*FOLDER.iterdir(), *DOCS]
    assert len(TEMPLATES) == 3
    for path in (p for p in files if p.is_file()):
        text = path.read_text(encoding="utf-8")
        for kind, pattern in FORBIDDEN.items():
            assert not re.search(pattern, text), f"{kind} in {path.name}"


def test_example_lists_every_value_and_no_real_one():
    example = json.loads((FOLDER / "values.example.json").read_text(encoding="utf-8"))
    assert set(example) == set(values())
    assert set(example.values()) == {""}


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda p: p.name)
def test_filled_template_has_no_placeholder(template):
    assert "@@" not in rt.fill(template.read_text(encoding="utf-8"), values())


@pytest.mark.parametrize("change", [{"SUBSCRIPTION_ID": ""}, {"SUBSCRIPTION_ID": "x'; exit"}, {"SUBSCRIPTION_ID": "a\nb"},
                                    {"SUBSCRIPTION_ID": 5}, {"SUBSCRIPTION_ID": "@@X@@"}, {"SUBSCRIPTION_ID": "a@"}, {"SUBSCRIPTON_ID": "a1"}])
def test_bad_values_are_refused(change):
    with pytest.raises(ValueError):
        rt.fill(TEMPLATES[0].read_text(encoding="utf-8"), values() | change)


def test_cli_writes_once_outside_the_repository_and_checks_the_hash(tmp_path, capsys):
    v, out = tmp_path / "v.json", tmp_path / "out.ps1"
    v.write_text(json.dumps(values()), encoding="utf-8")
    args = [str(TEMPLATES[0]), str(v)]
    assert rt.main([*args, str(out), "--expect-sha256", "0" * 64]) == 2 and not out.exists()
    inside = FOLDER / "filled.ps1"
    assert rt.main([*args, str(inside)]) == 2 and not inside.exists()
    assert rt.main([*args, str(out)]) == 0
    first = out.read_bytes()
    assert hashlib.sha256(first).hexdigest() in capsys.readouterr().out
    assert rt.main([*args, str(out)]) == 2 and out.read_bytes() == first
