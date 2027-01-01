"""R220: may an API that does not know the bin come back, as far as the saved clips go? It compares the lines of three checks, plan by plan:

    python tools/rollout/clips_way_back.py <whole Azure name of the approved table> <bin> <holds money> <holds files>

Each of the last three is a file with that check's one JSON line. It prints one reason for each thing that is not proven; only without a
single one the exit code is 0. **That is no permission.** There is no plan for that way back in 5.5; it would need its own review, and it
would have to bind these files, the same Stop and the proof that every newer API has ended."""
import hashlib
import json
import sys
from pathlib import Path


def reasons(table, bin_, money, files):
    """Every reason why not. All four lists of plans are compared by the plans themselves, never by how many there are."""
    for name, got, kind in (("bin", bin_, "bin"), ("money", money, "holds"), ("files", files, "holds")):
        if type(got) is not dict or got.get("check") != kind or got.get("pass") is not True or (kind == "holds" and got.get("what") != name):
            return [f"{name}: no whole answer"]
    lists = [bin_.get("plans"), *(money.get(k) for k in ("closed", "complete", "open", "unknown")), files.get("receipts")]
    if any(type(x) is not list or any(type(q) is not str for q in x) or len(set(x)) != len(x) for x in lists):
        return ["a list of plans is missing or names one twice"]
    plans, closed, complete, open_, unknown, receipts = lists
    print_ = hashlib.sha256("\n".join(sorted(plans)).encode()).hexdigest()
    sorted_out = closed + complete + open_ + unknown
    facts = [
        (type(table) is str and table and bin_.get("table") == table, "bin: not the approved table"),
        (bin_.get("empty") is True and bin_.get("binned") == 0, "bin: a clip is in the bin"),
        (all(x.get("plansSha256") == print_ for x in (bin_, money, files)), "the three checks were not asked about the same plans"),
        (sorted(sorted_out) == sorted(plans), "money: not every plan is in exactly one list"),
        (not open_, "money: a plan is at work"),
        (not unknown, "money: a plan could still be approved"),
        (money.get("idle") is True, "money: the ledger is not stopped and settled"),
        (set(receipts) == set(complete), "files: the finished plans are not exactly those with a receipt"),
    ]
    return [why for good, why in facts if not good]


def main(argv):
    if len(argv) != 5:
        print(__doc__)
        return 2
    try:
        found = reasons(argv[1], *(json.loads(Path(p).read_text(encoding="utf-8-sig")) for p in argv[2:]))
    except (OSError, ValueError) as exc:
        found = [f"a file cannot be read: {type(exc).__name__}"]
    print(json.dumps({"proven": not found, "missing": found}))
    return 0 if not found else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
