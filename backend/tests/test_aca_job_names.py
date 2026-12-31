"""R170: Container Apps job names must be 2-32 characters. Offline; no Azure access."""

import sys
from pathlib import Path

import pytest

# CI puts only backend on PYTHONPATH; the offline checkers live in scripts.
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import aca_job_names as names  # noqa: E402

# Templates already in the repo whose longest name Azure would refuse. Each is
# recorded so the check stays strict for every other template; fixing or
# retiring one means deleting its entry here (the test then requires a pass).
KNOWN_OVER_LIMIT = {
    # 36 chars; scheduled reconciler, created only with activateReconciliation=true (default false).
    ("dispatch-reconcile-job.bicep", "scheduledReconciler"): "job-textvideo-dispatch-reconcile-dev",
    # 35 chars with role=settlement; render (31 chars) is within the limit.
    ("v44-hosted-fal-job.bicep", "canary"): "job-v44-fal-settlement-aaaaaaaaaaaa",
    ("v44-pilot-fal-job.bicep", "canary"): "job-v44-fal-settlement-aaaaaaaaaaaa",
    # Name is a free param with no @maxLength; the default (24 chars) is fine.
    ("worker-job.bicep", "worker"): "",
}


@pytest.mark.parametrize("name", [
    "ab",
    "a" * 32,
    "job-lv-settlement-0123456789ab",
    "job-v501-copy-1416cfc0f2a4",
])
def test_valid_names_pass(name):
    assert names.check_name(name) == []


@pytest.mark.parametrize("name,why", [
    ("a", "length 1"),
    ("a" * 33, "length 33"),
    ("job-v44-fal-settlement-0123456789ab", "length 35"),
    ("Job-upper", "lowercase"),
    ("1job", "start with a letter"),
    ("job-", "end with a letter or digit"),
    ("job--x", "'--'"),
    ("job_x", "lowercase letters, digits and hyphens"),
])
def test_invalid_names_refused(name, why):
    problems = names.check_name(name)
    assert problems and any(why in p for p in problems), problems


def test_cli_exit_codes(capsys):
    assert names.main(["name", "a" * 32]) == 0
    assert names.main(["name", "a" * 33]) == 2
    assert "REFUSED" in capsys.readouterr().out


TEMPLATE = """
@minLength(12)
@maxLength(12)
param runId string
@allowed(['render', 'settle'])
param role string
param free string
var roles = [
  {{ name: 'worker', index: 1 }}
  {{ name: 'assembly', index: 2 }}
]
resource j 'Microsoft.App/jobs@2024-03-01' = [for r in roles: if (true) {{
  name: {name}
  location: 'eastus'
}}]
"""


@pytest.mark.parametrize("expr,longest", [
    ("'job-${r.name}-${runId}'", "job-assembly-aaaaaaaaaaaa"),              # loop field: longest element
    ("'job-${role}-${take(runId, 4)}'", "job-render-aaaa"),                   # @allowed and take()
    ("'job-twenty-chars-xx-${runId}'", "job-twenty-chars-xx-aaaaaaaaaaaa"),   # exactly 32
])
def test_template_longest_name_within_limit(expr, longest):
    [result] = names.job_names(TEMPLATE.format(name=expr))
    assert result.longest == longest and len(longest) <= 32
    assert result.problems == ()


def test_template_33_chars_refused():
    [result] = names.job_names(TEMPLATE.format(name="'job-twenty-chars-xxx-${runId}'"))
    assert len(result.longest) == 33
    assert result.problems and "length 33" in result.problems[0]


@pytest.mark.parametrize("expr", ["free", "'job-${free}'", "'job-${concat(role)}'", "'job-${r.missing}'"])
def test_template_unbounded_refused(expr):
    [result] = names.job_names(TEMPLATE.format(name=expr))
    assert result.problems and result.longest == ""


def test_every_infra_job_name_fits_or_is_recorded():
    results = names.check_infra(ROOT / "infra")
    assert len(results) >= 10, "job resources were not found; has the parser drifted?"
    seen = set()
    for r in results:
        key = (r.file, r.resource)
        if key in KNOWN_OVER_LIMIT:
            seen.add(key)
            assert r.problems, f"{key} now passes; remove it from KNOWN_OVER_LIMIT"
            assert r.longest == KNOWN_OVER_LIMIT[key], f"{key} changed: {r.longest!r}"
            continue
        assert r.problems == (), f"{r.file}:{r.resource} {r.expression} -> {r.longest!r}: {r.problems}"
    assert seen == set(KNOWN_OVER_LIMIT), set(KNOWN_OVER_LIMIT) - seen
