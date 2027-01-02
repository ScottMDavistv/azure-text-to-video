"""5.5 (R220, R242, R188, R205): the gateway names a part only when it passes it on itself, and only on a plain yes of the API."""
import pytest

from studio_durable_gateway import versions as gw
from test_durable_owner_gateway import _Conn, _real, send_to_gateway
from test_r54_versions import FILM, READS, ROOT

HERE = {"segments": "STUDIO_ENABLE_SEGMENT_LIBRARY", "work": "STUDIO_ENABLE_WORK_IDS", "amounts": "STUDIO_ENABLE_MONEY_APART", "keys": "STUDIO_ENABLE_FAL_KEYS"}
SETUP = {"STUDIO_ENABLE_R184_SETUP": "true"}


@pytest.mark.parametrize("open_here", [set(), *({k} for k in HERE), set(HERE)], ids=lambda on: "-".join(sorted(on)) or "none")
def test_the_gateway_names_only_the_parts_that_it_passes_on_itself(open_here):
    """Plan 8 switches the API on first. Until Studio's own switch follows, the page must not ask for what would be refused."""
    plain = READS[0][1]
    env = {**FILM, **SETUP, **{HERE[k]: "true" for k in open_here}}
    g, _ = _real(_Conn(200, {**plain, **{k: True for k in HERE}}), env)
    status, got = send_to_gateway(g, "GET", ROOT + "film-versions")
    assert status == 200 and got == {**plain, **{k: True for k in open_here}}
    g, _ = _real(_Conn(200, plain), env)
    assert send_to_gateway(g, "GET", ROOT + "film-versions") == (200, plain)                # on here alone shows nothing


@pytest.mark.parametrize("name", HERE)
@pytest.mark.parametrize("value", [False, 1, "true", None])
def test_only_a_plain_yes_passes(name, value):
    with pytest.raises(ValueError):
        gw.read("lv-version-list", {**READS[0][1], name: value})
