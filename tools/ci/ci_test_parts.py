#!/usr/bin/env python3
"""The backend tests on GitHub, in parts side by side (release 5.5, R219). Every test runs exactly once, and that is proven, not assumed.

  python tools/ci/ci_test_parts.py run 3 ran.txt       runs part 3 and writes down every test that it ran
  python tools/ci/ci_test_parts.py check <folder>      in the last job: collects all tests anew and compares them with what the parts wrote

Most files stay whole: each goes to the part that has the least to do so far. The files in ``BY_TEST`` are long and each of their tests stands
alone: every part takes every
``PARTS``-th test of them, four at a time. A file that nobody has measured counts as ``UNKNOWN`` seconds; it is never left out.

This module is also the small pytest plugin that does the taking and the writing down (``-p ci_test_parts``)."""
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PARTS = 16
BY_TEST = re.compile(r"/test_[^/]*rollout[^/]*\.py$|/test_[^/]*old_entries_script\.py$|/test_r55_coverage[^/]*\.py$")
REHEARSES = re.compile(r"^(from|import) test_r55_rollout\b", re.M)
UNKNOWN = 2
SECONDS = {      # measured on GitHub, January 1, 2027; only to divide the work evenly. What is not here counts as UNKNOWN
    "test_r55_segments.py": 206, "test_r53_redo.py": 181, "test_r53_acceptance.py": 150, "test_r55_voice_job_watch.py": 128,
    "test_r53_funding.py": 112, "test_r55_check_evidence.py": 112, "test_r54_part1.py": 92, "test_long_video_hosted.py": 86, "test_r54_part2.py": 85,
    "test_r55_price_cards.py": 82, "test_r544_voice_job.py": 72, "test_r54_part3.py": 68, "test_one_clip_playback_check.py": 62,
    "test_r52_intake_scopes.py": 60, "test_r55_later_evidence.py": 60, "test_v55_claims_script.py": 57, "test_r55_voices.py": 56,
    "test_one_clip_media.py": 50, "test_one_clip_collect.py": 49, "test_r55_together.py": 49, "test_one_clip_settle_pins.py": 46,
    "test_r54_part4.py": 42, "test_studio_one_clip.py": 42, "test_r55_voice_job_every_minute.py": 39, "test_r55_override.py": 34,
    "test_r522_round3.py": 31, "test_project_draft_confirm.py": 29, "test_v55_kept_sentences.py": 28, "test_long_video_settlement.py": 27,
    "test_r134_dummy_secret_outage.py": 26, "test_r522_ledger_split.py": 26, "test_settle_key_entry.py": 26, "test_a20_settle_review6.py": 25,
    "test_r55_close_if_never_approved.py": 25, "test_r55_content_safety.py": 25, "test_r55_one_of_a_finished.py": 25, "test_r60_happywan.py": 23,
    "test_restricted_onboarding.py": 23, "test_r184_ledger_client.py": 22, "test_r184_v3_e2e.py": 22, "test_r542_stop.py": 22,
    "test_one_clip_receipts.py": 21, "test_r522_review_fixes.py": 21, "test_r55_truthful_logs.py": 21, "test_studio_vault_credentials.py": 20,
    "test_r184_capacity_ledger.py": 19, "test_r55_stored_quotes.py": 19, "test_v55_work_ids.py": 18, "test_a18_teardown_manifest.py": 16,
    "test_one_clip_billing_source.py": 15, "test_long_video_assembly.py": 14, "test_project_video_journey.py": 14,
    "test_r4_integrated_paid_off.py": 14, "test_v55_fresh_sign_in.py": 14, "test_fal_one_clip.py": 13, "test_r53_ledger.py": 13,
    "test_v43_private_paths.py": 13, "test_hosted_studio_one_clip.py": 12, "test_r184_ledger_studio.py": 12, "test_r55_finished_safety.py": 12,
    "test_r184_v3_runtime.py": 11, "test_backend_app_validators_bicep.py": 10, "test_long_video_cancel.py": 10, "test_render_budget.py": 10,
}
UUID = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{8}(-?)[0-9a-fA-F]{4}\1[0-9a-fA-F]{4}\1[0-9a-fA-F]{4}\1[0-9a-fA-F]{12}(?![0-9a-fA-F])")


# ------------------------------------------------------------------ which part runs what
def files(root=ROOT):
    return sorted(p.relative_to(root).as_posix() for p in (root / "backend/tests").rglob("test_*.py"))


def by_test(every):
    """By name, and every file that uses the rehearsals of the rollout: also one that is written later under another name."""
    def rehearses(f):
        return (ROOT / f).is_file() and bool(REHEARSES.search((ROOT / f).read_text(encoding="utf-8")))
    return [f for f in every if BY_TEST.search("/" + f) or rehearses(f)]


def whole(every, parts=PARTS):
    """[the whole files of each part]: the longest first, each to the part with the least to do. The same answer on every machine."""
    out, load = [[] for _ in range(parts)], [0] * parts
    for f in sorted(set(every) - set(by_test(every)), key=lambda f: (-SECONDS.get(Path(f).name, UNKNOWN), f)):
        n = load.index(min(load))
        out[n].append(f)
        load[n] += SECONDS.get(Path(f).name, UNKNOWN)
    return [sorted(x) for x in out]


# ------------------------------------------------------------------ the plugin
def pytest_addoption(parser):
    parser.addoption("--ci-take", default="", help="n/parts: only every parts-th test, beginning with the n-th")
    parser.addoption("--ci-write", default="", help="write down every test that ran (with --collect-only: that was found)")


def pytest_configure(config):
    config.ci_seen = []


def pytest_collection_modifyitems(config, items):
    take = config.getoption("--ci-take")
    if take:
        n, parts = map(int, take.split("/"))
        config.hook.pytest_deselected(items=[x for i, x in enumerate(items) if i % parts != n - 1])
        items[:] = items[n - 1::parts]


def pytest_collection_finish(session):
    if session.config.getoption("collectonly"):
        session.config.ci_seen += [x.nodeid for x in session.items]


def pytest_runtest_logreport(report):
    if report.when == "setup":                                       # once for each run of a test, also for one that is skipped
        _SEEN.append(report.nodeid)


_SEEN = []


def pytest_sessionfinish(session):
    config = session.config
    if config.getoption("--ci-write") and not hasattr(config, "workerinput"):      # with several processes the first one hears of every test
        with open(config.getoption("--ci-write"), "a", encoding="utf-8") as f:
            f.writelines(x.replace("\n", "\\n") + "\n" for x in (config.ci_seen or _SEEN))


# ------------------------------------------------------------------ the two commands
def _pytest(*args):
    """``--rootdir``: so that a test has the same name whether its file is named alone or with its folder."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([*filter(None, [os.environ.get("PYTHONPATH")]), str(Path(__file__).resolve().parent)])}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "ci_test_parts", "--rootdir", str(ROOT), *args], cwd=ROOT, env=env).returncode


def run(part, ran):
    every = files()
    mine, slow = whole(every)[part - 1], by_test(every)
    print(f"part {part} of {PARTS}: {len(mine)} of {len(every)} files whole, and every {PARTS}th test of {len(slow)} more", flush=True)
    Path(ran).write_text("")
    codes = [_pytest("--durations=15", "--ci-write", ran, *mine)] if mine else []
    if slow:
        # the rollout rehearsals mostly wait for the stand-in of Azure, each in a folder of its own
        codes.append(_pytest("--durations=15", "-n", "4", "--ci-take", f"{part}/{PARTS}", "--ci-write", ran, *slow))
    return int(any(codes))


def differences(found, ran):
    """What was left out and what ran more often than it was found. Some names hold an ID that is new in every process: it does not count."""
    found, ran = (Counter(UUID.sub("<uuid>", x) for x in each) for each in (found, ran))
    return sorted((found - ran).elements()), sorted((ran - found).elements())


def check(folder):
    lists = sorted(Path(folder).rglob("ran-*.txt"))
    if sorted(p.name for p in lists) != sorted(f"ran-{n}.txt" for n in range(1, PARTS + 1)):
        print(f"not every part has said what it ran: {len(lists)} of {PARTS}")
        return 1
    each = [p.read_text(encoding="utf-8").splitlines() for p in lists]
    all_of_them = Path(folder) / "all.txt"
    all_of_them.write_text("")
    if _pytest("--collect-only", "-qq", "--ci-write", str(all_of_them), "backend/tests"):
        print("the tests could not be collected")
        return 1
    left, more = differences(all_of_them.read_text(encoding="utf-8").splitlines(), [x for one in each for x in one])
    for word, names in (("LEFT OUT", left), ("RUN MORE THAN ONCE, OR UNKNOWN", more)):
        for x in names[:50]:
            print(f"{word}: {x}")
    print(f"{sum(map(len, each))} tests ran in {PARTS} parts; {len(left)} left out, {len(more)} too many")
    return int(bool(left or more or not any(each)))


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "run" and sys.argv[2].isdecimal() and 1 <= int(sys.argv[2]) <= PARTS:
        sys.exit(run(int(sys.argv[2]), str(Path(sys.argv[3]).resolve())))
    if len(sys.argv) == 3 and sys.argv[1] == "check":
        sys.exit(check(Path(sys.argv[2]).resolve()))
    sys.exit(__doc__)
