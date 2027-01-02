"""Release 5.4 part 2: the owner's logo file and where it appears (design section 6.4).

An upload is decoded and written again as a new PNG: no original byte, name or metadata is kept or served. SVG is
refused, because it can carry active content. Settings are whole numbers inside fixed ranges; anything else is
refused, whoever or whatever filled the form in.
"""
import re
from hashlib import sha256
from io import BytesIO

MAX_UPLOAD = 5 * 1024 * 1024
MAX_SIDE = 8000
MIN_SIDE = 16
KEPT = (1280, 720)                              # never drawn larger than the picture
WIDTH, HEIGHT, FPS, INSET = 1280, 720, 24, 51   # 4% of the width from the edges
SHA = re.compile(r"[0-9a-f]{64}")
POSITIONS = ("top-left", "top-right", "bottom-left", "bottom-right", "center")
MAX_APPEARANCES = 12                            # one for each shot of a two-minute film
MIN_SHOWN_MS, MAX_FADE_MS = 500, 5000
_KEYS = {"start_ms", "end_ms", "position", "width_percent", "fade_in_ms", "fade_out_ms", "black_from_ms", "black_to_ms"}


class LogoRefused(Exception):
    """A fixed code."""


def clean(raw, *, remove_background=False, white=False):
    """(PNG bytes, width, height, brightness 0 to 255 of what shows) from an uploaded file."""
    import warnings
    from PIL import Image, ImageChops, ImageOps, ImageStat
    if type(raw) is not bytes or not raw:
        raise LogoRefused("logo_invalid")
    if len(raw) > MAX_UPLOAD:
        raise LogoRefused("logo_too_large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")                          # a decompression-bomb warning is a refusal
            with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as im:
                if max(im.size) > MAX_SIDE:
                    raise LogoRefused("logo_too_large")
                if min(im.size) < MIN_SIDE:
                    raise LogoRefused("logo_too_small")
                if getattr(im, "n_frames", 1) != 1:
                    raise LogoRefused("logo_invalid")
                im.load()
                im = ImageOps.exif_transpose(im).convert("RGBA")
        im.thumbnail(KEPT)
        colour, alpha = im.convert("RGB"), im.getchannel("A")
        w, h = im.size
        corners = [im.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
        # 5.5 (R240): a logo that is see-through already has no background to take away; it stays as it is
        if remove_background and not (any(c[3] < 250 for c in corners) or sum(alpha.histogram()[:16]) * 100 >= w * h):
            plain = corners[0][:3]
            if any(max(abs(a - b) for a, b in zip(c[:3], plain)) > 24 for c in corners):
                raise LogoRefused("logo_background_not_plain")
            apart = ImageChops.difference(colour, Image.new("RGB", im.size, plain)).split()
            far = ImageChops.lighter(ImageChops.lighter(*apart[:2]), apart[2])
            alpha = ImageChops.multiply(alpha, far.point([max(0, min(255, (d - 24) * 4)) for d in range(256)]))
        shown = alpha.getbbox()
        if shown is None or alpha.getextrema()[1] < 128:
            raise LogoRefused("logo_empty")
        if white:
            colour = Image.new("RGB", im.size, "white")
        new = Image.merge("RGBA", (*colour.split(), alpha)).crop(shown)
        if min(new.size) < 2:
            raise LogoRefused("logo_too_small")
        light = round(ImageStat.Stat(new.convert("RGB").convert("L"), mask=new.getchannel("A").point(lambda a: 255 * (a >= 128))).mean[0])
        out = BytesIO()
        new.save(out, "PNG")
    except LogoRefused:
        raise
    except MemoryError:
        raise LogoRefused("logo_too_large") from None
    except Exception:                                               # Pillow raises many types on bad files
        raise LogoRefused("logo_invalid") from None
    return out.getvalue(), *new.size, light


def blob_key(project_id, logo):
    return f"logos/{project_id}/{logo}.png"


def _whole(value, low, high):
    return type(value) is int and low <= value <= high


def checked(doc, seconds):
    """The logo part of a version's settings, exactly as given, or LogoRefused. ``seconds``: the film's length."""
    if type(doc) is not dict or set(doc) != {"image", "width", "height", "light", "appearances"} or type(doc["image"]) is not str \
            or not SHA.fullmatch(doc["image"]) or not _whole(doc["width"], 2, KEPT[0]) or not _whole(doc["height"], 2, KEPT[1]) \
            or not _whole(doc["light"], 0, 255):
        raise LogoRefused("logo_settings_invalid")
    rows, end = doc["appearances"], 0
    if type(rows) is not list or not 1 <= len(rows) <= MAX_APPEARANCES:
        raise LogoRefused("logo_settings_invalid")
    for a in rows:
        if type(a) is not dict or set(a) != _KEYS or type(a["position"]) is not str or a["position"] not in POSITIONS \
                or not _whole(a["start_ms"], 0, seconds * 1000) or not _whole(a["end_ms"], 0, seconds * 1000) \
                or not _whole(a["width_percent"], 5, 80) or not _whole(a["fade_in_ms"], 0, MAX_FADE_MS) \
                or not _whole(a["fade_out_ms"], 0, MAX_FADE_MS):
            raise LogoRefused("logo_settings_invalid")
        shown = a["end_ms"] - a["start_ms"]
        if shown < MIN_SHOWN_MS or a["fade_in_ms"] + a["fade_out_ms"] > shown:
            raise LogoRefused("logo_time_invalid")
        if a["start_ms"] < end:
            raise LogoRefused("logo_times_overlap")                 # in order, one at a time
        end = a["end_ms"]
        dark = (a["black_from_ms"], a["black_to_ms"])
        if dark != (None, None) and not (_whole(dark[0], a["start_ms"], a["end_ms"]) and _whole(dark[1], dark[0] + 1, a["end_ms"])):
            raise LogoRefused("logo_time_invalid")
        placed(doc, a)
    return doc


def placed(doc, a):
    """(width, height, x, y) in the picture, whole and even."""
    w = WIDTH * a["width_percent"] // 100 // 2 * 2
    h = max(2, round(w * doc["height"] / doc["width"] / 2) * 2)
    if h > HEIGHT - 2 * INSET:
        raise LogoRefused("logo_too_tall")
    if a["position"] == "center":
        return w, h, (WIDTH - w) // 2, (HEIGHT - h) // 2
    down, side = a["position"].split("-")
    return w, h, INSET if side == "left" else WIDTH - INSET - w, INSET if down == "top" else HEIGHT - INSET - h


def frames(ms):
    """The frame a time falls on: always the same rounding, everywhere."""
    return (ms * FPS + 500) // 1000


def store(container, project_id, data):
    """Create-only and read back. Returns the logo's SHA-256."""
    from azure.core.exceptions import AzureError, ResourceExistsError
    from azure.storage.blob import ContentSettings
    logo = sha256(data).hexdigest()
    blob = container.get_blob_client(blob_key(project_id, logo))
    try:
        try:
            blob.upload_blob(data, overwrite=False, length=len(data), max_concurrency=1, metadata={},
                             content_settings=ContentSettings(content_type="image/png"))
        except ResourceExistsError:
            pass
    except AzureError:
        raise LogoRefused("unavailable") from None
    try:
        stored(container, project_id, logo)
    except LogoRefused:
        raise LogoRefused("unavailable") from None
    return logo


def stored(container, project_id, logo):
    """The stored PNG's bytes, checked against its own name."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    if type(logo) is not str or not SHA.fullmatch(logo):
        raise LogoRefused("logo_missing")
    try:
        blob = container.get_blob_client(blob_key(project_id, logo))
        props, got = blob.get_blob_properties(), b""
        if not 0 < props["size"] <= MAX_KEPT:
            raise LogoRefused("logo_changed")
        while len(got) < props["size"]:                             # pinned to the one version read first
            part = blob.download_blob(offset=len(got), length=min(_CHUNK, props["size"] - len(got)), etag=props["etag"],
                                      match_condition=MatchConditions.IfNotModified, max_concurrency=1).readall()
            if not part:
                break
            got += part
    except ResourceNotFoundError:
        raise LogoRefused("logo_missing") from None
    except AzureError:
        raise LogoRefused("unavailable") from None
    if sha256(got).hexdigest() != logo:
        raise LogoRefused("logo_changed")
    return got


_CHUNK = 2 * 1024 * 1024
MAX_KEPT = 5 * 1024 * 1024                      # 1280 x 720 with alpha is at most 3.7 MB before compression


def facts(data):
    """{image, width, height, light} of a PNG this module wrote. What the form cannot know, the server adds."""
    from PIL import Image, ImageStat
    with Image.open(BytesIO(data), formats=("PNG",)) as im:
        im.load()
        light = round(ImageStat.Stat(im.convert("RGB").convert("L"), mask=im.getchannel("A").point(lambda a: 255 * (a >= 128))).mean[0])
        return {"image": sha256(data).hexdigest(), "width": im.width, "height": im.height, "light": light}
