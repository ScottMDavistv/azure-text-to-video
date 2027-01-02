"""Release 5.5: see-through logos (R240) and the estimate for the logo page (R241)."""
import io

import pytest
from PIL import Image, ImageDraw

import film_logo as fl
from test_r54_part2 import logo_file, make, show, studio  # noqa: F401


def test_a_see_through_logo_keeps_every_pixel_when_its_background_shall_go():
    for page in ((0, 0, 0, 0), (255, 255, 255, 10)):
        raw = logo_file(page=page)
        assert fl.clean(raw, remove_background=True) == fl.clean(raw)
    im = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
    ImageDraw.Draw(im).rectangle((0, 0, 299, 99), outline="red", width=20)     # a frame: solid at every corner, see-through inside
    out = io.BytesIO()
    im.save(out, "PNG")
    assert fl.clean(out.getvalue(), remove_background=True)[0] == fl.clean(out.getvalue())[0]


def test_the_page_and_the_server_place_a_logo_alike():
    """The same numbers as frontend/tests/r55Studio.test.mjs."""
    def at(w, h, percent, position):
        width, height, x, y = fl.placed({"width": w, "height": h}, {"width_percent": percent, "position": position})
        return {"x": x, "y": y, "width": width, "height": height}
    assert at(400, 100, 20, "bottom-right") == {"x": 973, "y": 605, "width": 256, "height": 64}
    assert at(301, 51, 18, "top-left") == {"x": 51, "y": 51, "width": 230, "height": 38}
    assert at(100, 100, 48, "center") == {"x": 333, "y": 53, "width": 614, "height": 614}
    with pytest.raises(fl.LogoRefused):
        at(100, 200, 80, "center")


def test_the_estimate_is_the_logos_real_maximum_and_only_there_when_switched_on(studio, monkeypatch):  # noqa: F811
    assert "prices" not in studio.get("film-versions").json()
    monkeypatch.setenv("STUDIO_FILM_PRICES", "1")
    got = studio.get("film-versions")
    studio.checked("lv-version-list", got)
    doc = studio.ask(studio.upload().json()["image"])
    assert got.json()["prices"] == {"film": studio.preview(doc).json()["maximum_micro"]}
    assert show()["position"] == "bottom-right"
