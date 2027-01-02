"""R219: the backend tests on GitHub are divided so that every test runs exactly once, and a mistake in that is seen."""
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/ci"))
import ci_test_parts as ci  # noqa: E402

sys.path.remove(str(ROOT / "tools/ci"))
WORKFLOW = (ROOT / ".github/workflows/backend-tests.yml").read_text(encoding="utf-8")


def test_every_file_is_in_exactly_one_part_or_divided_by_test():
    every = ci.files()
    parts = ci.whole(every)
    assert len(parts) == ci.PARTS and all(parts) and len(every) > 200
    assert Counter([f for p in parts for f in p] + ci.by_test(every)) == Counter(every)
    assert {Path(f).name for f in ci.by_test(every)} >= {"test_r55_rollout.py", "test_r55_rollout_rehearsal.py"}
    assert Path(__file__).resolve().relative_to(ROOT).as_posix() in every


def test_a_new_file_finds_its_part_without_anybody_naming_it():
    every = ci.files() + ["backend/tests/test_zz_new.py", "backend/tests/deeper/test_new_rollout.py"]
    assert sum(f.endswith("test_zz_new.py") for p in ci.whole(every) for f in p) == 1 and ci.by_test(every)[-1].endswith("deeper/test_new_rollout.py")


def test_a_file_that_uses_the_rehearsals_is_divided_whatever_its_name_is():
    """The plans of R246 came with long rehearsals in a file without "rollout" in its name; one part took nine minutes for it."""
    for f in ci.files():
        if re.search(r"^(from|import) test_r55_rollout\b", (ROOT / f).read_text(encoding="utf-8"), re.M):
            assert f in ci.by_test(ci.files()), f


def test_no_part_has_much_more_to_do_than_another():
    load = [sum(ci.SECONDS.get(Path(f).name, ci.UNKNOWN) for f in p) for p in ci.whole(ci.files())]
    assert max(load) <= 1.25 * sum(load) / len(load)


def test_the_workflow_runs_all_parts_and_the_last_job_keeps_its_name_and_asks_for_the_proof():
    (row,) = re.findall(r"part: \[([0-9, ]+)\]", WORKFLOW)
    assert [int(x) for x in row.split(",")] == list(range(1, ci.PARTS + 1)) and f"part ${{{{ matrix.part }}}} of {ci.PARTS}\n" in WORKFLOW
    first, last = WORKFLOW.split("  backend-tests:\n")
    assert 'ci_test_parts.py run "$PART"' in first and "upload-artifact" in first and "if-no-files-found: error" in first
    assert "name: Backend tests (Python 3.12)" in last and "needs: regression" in last and 'test "$RESULT" = success' in last      # the branch rules ask for this name
    assert last.index("download-artifact") < last.index("ci_test_parts.py check") and "continue-on-error" not in WORKFLOW


SUITE = """
import uuid, pytest
@pytest.mark.parametrize("n", range(23))
def test_n(n): assert n != 99
@pytest.mark.parametrize("x", [str(uuid.uuid4()), uuid.uuid4().hex, "a\\nb"])
def test_ids_that_are_new_in_every_process(x): pass
@pytest.mark.skip
def test_skipped(): pass
@pytest.mark.skipif(True, reason="not here")
class TestAll:
    def test_one(self): pass
"""


def suite(tmp_path, *args):
    import os
    env = {**os.environ, "PYTHONPATH": str(ROOT / "tools/ci")}
    got = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "ci_test_parts", "--rootdir", str(tmp_path), *args, str(tmp_path / "test_small.py")],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert got.returncode == 0, got.stdout + got.stderr
    return got.stdout


@pytest.mark.parametrize("processes", [None, 3])
def test_the_parts_of_one_file_together_run_every_test_once(tmp_path, processes):
    if processes:
        pytest.importorskip("xdist")
    (tmp_path / "test_small.py").write_text(SUITE if processes is None else SUITE.replace("str(uuid.uuid4()), uuid.uuid4().hex", "'1', '2'"))      # with several processes names must be the same in all of them; xdist refuses others itself
    suite(tmp_path, "--collect-only", "--ci-write", str(tmp_path / "all"))
    for n in range(1, 5):
        suite(tmp_path, "--ci-take", f"{n}/4", "--ci-write", str(tmp_path / "ran"), *(["-n", str(processes)] if processes else []))
    found, ran = [(tmp_path / x).read_text().splitlines() for x in ("all", "ran")]
    assert len(found) == len(ran) == 28 and ci.differences(found, ran) == ([], [])
    assert ci.differences(found, ran[1:])[0] and not ci.differences(found, ran[1:])[1]       # one left out
    assert ci.differences(found, [*ran, ran[5]])[1] and not ci.differences(found, [*ran, ran[5]])[0]      # one run twice
    ran.remove(next(x for x in ran if "new_in_every_process" in x))
    assert len(ci.differences(found, ran)[0]) == 1                          # also one of those whose names differ each time


def test_the_proof_needs_the_list_of_every_part_and_finds_what_is_missing(tmp_path, monkeypatch, capsys):
    found = [f"backend/tests/test_x.py::test_{n}" for n in range(64)]

    def collect(*args):
        Path(args[args.index("--ci-write") + 1]).write_text("\n".join(found) + "\n")
        return 0
    monkeypatch.setattr(ci, "_pytest", collect)

    def parts(names):
        for n in range(1, ci.PARTS + 1):
            (tmp_path / f"ran-{n}").mkdir(exist_ok=True)
            (tmp_path / f"ran-{n}/ran-{n}.txt").write_text("".join(x + "\n" for x in names[n - 1::ci.PARTS]))
    parts(found)
    assert ci.check(tmp_path) == 0
    parts(found[:-1])
    assert ci.check(tmp_path) == 1 and "LEFT OUT: backend/tests/test_x.py::test_63" in capsys.readouterr().out
    parts([*found, found[0]])
    assert ci.check(tmp_path) == 1 and "RUN MORE THAN ONCE" in capsys.readouterr().out
    parts(found)
    (tmp_path / "ran-7/ran-7.txt").unlink()
    assert ci.check(tmp_path) == 1 and f"{ci.PARTS - 1} of {ci.PARTS}" in capsys.readouterr().out
    parts(found)
    monkeypatch.setattr(ci, "_pytest", lambda *a: 2)                         # a file that cannot be read is no small list
    assert ci.check(tmp_path) == 1
