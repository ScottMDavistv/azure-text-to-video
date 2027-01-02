"""5.5 (R242, R188, R205): the list of versions says which parts the API has on. Studio shows only these."""
import itertools

import pytest

from test_r54_part3 import make, studio  # noqa: F401

SWITCH = {"work": "STUDIO_WORK_IDS", "amounts": "STUDIO_MONEY_APART", "keys": "STUDIO_FAL_KEYS"}
EACH = [set(c) for n in range(4) for c in itertools.combinations(SWITCH, n)]


@pytest.mark.parametrize("on", EACH, ids=lambda on: "-".join(sorted(on)) or "none")
def test_the_list_names_exactly_the_parts_that_the_api_has_on(studio, monkeypatch, on):  # noqa: F811
    for k, name in SWITCH.items():
        monkeypatch.setenv(name, "1" if k in on else "0")
    got = studio.get("film-versions")
    assert set(got.json()) - {"versions", "money", "as_of"} == on and all(got.json()[k] is True for k in on)
    studio.checked("lv-version-list", got)
