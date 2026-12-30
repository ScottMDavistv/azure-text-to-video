"""Release 5.4.2: the daily limits, the previews' own limit and the storage are for the whole installation, not for each project."""
from uuid import uuid4

import pytest

import film_versions as fv
from test_r54_part2 import approved, begun, gave, reason, vid, world      # noqa: F401  (fixture)

OTHER = str(uuid4())


def of(store, limits, n, project, **more):
    return begun(store, limits, n, project=project, **more)


def test_two_projects_share_one_daily_limit(world):      # noqa: F811
    store, limits, *_ = world
    done = 0
    for n in range(1, 200):
        project = OTHER if n % 2 else None
        doc = of(store, limits, n, project) if project else begun(store, limits, n)
        try:
            store.approve(doc["id"], limits)
        except fv.VersionRefused as no:
            assert str(no) == "daily_limit_reached"
            break
        done += doc["maximum"]
    money = store.money(limits)
    assert done == money["reserved_micro"] and done + doc["maximum"] > limits.daily - limits.held_back >= done
    first = begun(store, limits, 300)
    assert reason(store.approve, first["id"], limits) == "daily_limit_reached"      # whichever project asks


def test_two_projects_at_once_never_both_get_the_last_of_the_money(world):      # noqa: F811
    store, limits, _, table = world
    n = 0
    while limits.daily - limits.held_back - store._budget()[0]["reserved"] >= 2 * limits.maximum("film", begun(store, limits, 900 + n)["settings"]):
        n += 1
        approved(store, limits, n)
    a, b = begun(store, limits, 500), of(store, limits, 501, OTHER)
    got = []

    def other():
        got.append(fv.Store(table, clock=store.clock).approve(b["id"], limits)["state"])
    table.during = other
    assert reason(store.approve, a["id"], limits) == "daily_limit_reached" and got == ["approved"]
    assert store._budget()[0]["reserved"] <= limits.daily - limits.held_back


def test_spent_money_of_one_project_counts_for_the_other_and_a_new_day_starts_for_both(world):      # noqa: F811
    store, limits, clock, _ = world
    approved(store, limits, 1)
    _, mine = store.claim(vid(1), limits)
    assert store.finish(mine, "ready", receipt=gave(1), used=1)
    spent = store.money(limits)["spent_micro"]
    doc = of(store, limits, 2, OTHER)
    store.approve(doc["id"], limits)
    assert spent == mine["runPrice"] and store.money(limits)["spent_micro"] == spent and store.money(limits)["reserved_micro"] == doc["maximum"]
    clock.go(days=1)
    assert store.money(limits)["spent_micro"] == 0 and store.money(limits)["reserved_micro"] == doc["maximum"]      # open approvals stay


def test_storage_is_shared_too(world):      # noqa: F811
    store, limits, *_ = world
    store.count_upload(OTHER, "a", limits.storage - 5, limits)
    with pytest.raises(fv.VersionRefused, match="storage_full"):
        store.count_upload(str(uuid4()), "b", 6, limits)
