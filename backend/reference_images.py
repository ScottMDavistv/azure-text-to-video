"""Release 5.4: the owner's reference images, and the one way Fal can read them.

Upload: PNG, JPEG or WebP. The picture is decoded, turned upright, reduced to MAX_SIDE and written again as a
new JPEG, so no metadata or hidden content survives. It is stored privately, create-only, under the SHA-256 of
the new bytes, inside its project.

Grant: Fal reads an image from ``<public address>/fal-reference/<random 256-bit ID>``. The ID is made before the
approval, so the approved payload digest covers it. Only its SHA-256 is stored, as the key of a record that
names the one project, plan, shot, place, image and stored version. It answers only while the ledger says that
exact shot was authorized to be sent and is not final, and at most MAX_REQUESTS times and MAX_BODIES full
copies. Both limits are create-only rows, so two requests can never use the same place. Every refusal looks the
same. The ID is never logged, and never put in a path of the private API.

The sender checks the same records before it spends an attempt (``check_payload``). A failed fetch is never a
reason to send again."""
import re
import secrets
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import BytesIO

from ledger_client import COMMITTED

PARTITION = "reference"                     # in the payload table; no lane reads or cleans this partition
PURPOSE = "fal-render"
MAX_UPLOAD = 10 * 1024 * 1024
MAX_UPLOAD_SIDE = 8000
MIN_SIDE = 64
MAX_SIDE = 2048                             # what is kept and sent; the video is 1280 x 720
MAX_STORED = 12 * 1024 * 1024
MAX_REQUESTS = 20
MAX_BODIES = 10                             # full copies: ten times the image's size
LATE = timedelta(hours=24)                  # Fal may accept a request at the send limit and fetch later
SHA = re.compile(r"[0-9a-f]{64}")
GRANT = re.compile(r"[A-Za-z0-9_-]{43}")
ORIGIN = re.compile(r"https://[a-z0-9.-]{3,200}")
PATH = "/fal-reference/"


class ReferenceRefused(Exception):
    """A fixed code. ``unavailable`` means storage or the ledger could not be read; try again later."""


# ----------------------------------------------------------------------------------- upload
def clean(raw):
    """(new JPEG bytes, width, height) from an uploaded file, or ReferenceRefused."""
    import warnings
    from PIL import Image, ImageOps
    if type(raw) is not bytes or not raw:
        raise ReferenceRefused("image_invalid")
    if len(raw) > MAX_UPLOAD:
        raise ReferenceRefused("image_too_large")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")                          # a decompression-bomb warning is a refusal
            with Image.open(BytesIO(raw), formats=("PNG", "JPEG", "WEBP")) as im:
                if max(im.size) > MAX_UPLOAD_SIDE:                  # known from the header, before any decoding
                    raise ReferenceRefused("image_too_large")
                if min(im.size) < MIN_SIDE:
                    raise ReferenceRefused("image_too_small")
                if getattr(im, "n_frames", 1) != 1:
                    raise ReferenceRefused("image_invalid")
                im.draft("RGB", (MAX_SIDE, MAX_SIDE))
                im.load()
                im = ImageOps.exif_transpose(im)
                im.thumbnail((MAX_SIDE, MAX_SIDE))
                if min(im.size) < MIN_SIDE:                         # a very long, thin strip
                    raise ReferenceRefused("image_too_small")
                if im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info:
                    im = im.convert("RGBA")
                    page = Image.new("RGB", im.size, "white")
                    page.paste(im, mask=im.getchannel("A"))
                    im = page
                im = im.convert("RGB")
                new = Image.new("RGB", im.size)                     # pixels only: nothing of the old file's info
                new.paste(im)
                out = BytesIO()
                new.save(out, "JPEG", quality=95, subsampling=0)
    except ReferenceRefused:
        raise
    except MemoryError:
        raise ReferenceRefused("image_too_large") from None
    except Exception:                                               # Pillow raises many types on bad files
        raise ReferenceRefused("image_invalid") from None
    data = out.getvalue()
    if len(data) > MAX_STORED:
        raise ReferenceRefused("image_too_large")
    return data, *new.size


def blob_key(project_id, image):
    return f"references/{project_id}/{image}.jpg"


def store(container, project_id, data):
    """Create-only, then read back: the stored bytes are exactly these. Returns the image's SHA-256."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError, ResourceExistsError
    from azure.storage.blob import ContentSettings
    image = sha256(data).hexdigest()
    blob = container.get_blob_client(blob_key(project_id, image))
    try:
        try:
            blob.upload_blob(data, overwrite=False, length=len(data), max_concurrency=1, metadata={},
                             content_settings=ContentSettings(content_type="image/jpeg"))
        except ResourceExistsError:
            pass                                                    # the same picture, uploaded before
        props = blob.get_blob_properties()
        got = blob.download_blob(offset=0, length=len(data) + 1, etag=props["etag"],
                                 match_condition=MatchConditions.IfNotModified, max_concurrency=1).readall()
    except AzureError:
        raise ReferenceRefused("unavailable") from None
    if sha256(got).hexdigest() != image:
        raise ReferenceRefused("unavailable")
    return image


# ----------------------------------------------------------------------------------- grants
def _hash(grant):
    return sha256(grant.encode("ascii")).hexdigest()


def _props(container, project_id, image):
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    try:
        p = container.get_blob_client(blob_key(project_id, image)).get_blob_properties()
    except ResourceNotFoundError:
        raise ReferenceRefused("image_missing") from None
    except AzureError:
        raise ReferenceRefused("unavailable") from None
    return p.get("etag"), p.get("size")


def resolve(container, project_id, chosen, origin):
    """{shot number: stored reference documents} for ``chosen`` {shot number: [image SHA-256, ...]}, each with
    a new address. The images must already be stored in this project."""
    if type(origin) is not str or not ORIGIN.fullmatch(origin):
        raise ReferenceRefused("unavailable")
    seen, out = {}, {}
    for shot, images in chosen.items():
        docs = []
        for image in images:
            if type(image) is not str or not SHA.fullmatch(image):
                raise ReferenceRefused("reference_images_invalid")
            etag, size = seen.get(image) or seen.setdefault(image, _props(container, project_id, image))
            docs.append({"image": image, "etag": etag, "size_bytes": size, "media_type": "image/jpeg",
                         "url": origin + PATH + secrets.token_urlsafe(32)})
        out[shot] = docs
    return out


def _records(quote, last_send):
    """The exact grant record of every reference image in a quote."""
    for position, shot in enumerate(quote.shots, 1):
        for place, ref in enumerate(shot.references, 1):
            yield {"PartitionKey": PARTITION, "RowKey": _hash(ref.url.rpartition("/")[2]), "purpose": PURPOSE,
                   "projectId": quote.project_id, "ownerId": quote.owner_id, "quoteId": quote.quote_id,
                   "item": f"item:{quote.quote_id}:{position - 1:03d}", "place": place, "image": ref.image,
                   "blobKey": blob_key(quote.project_id, ref.image), "blobEtag": ref.etag, "sizeBytes": ref.size_bytes,
                   "expiresAt": (last_send + LATE).isoformat()}


def create_grants(table, quote, last_send):
    """Before the quote is stored. ``last_send``: the latest send limit this quote can get. A record alone
    opens nothing: the ledger must also have authorized the shot."""
    from azure.core.exceptions import AzureError
    try:
        for row in _records(quote, last_send):
            table.create_entity(row)
    except AzureError:
        raise ReferenceRefused("unavailable") from None


def _record(table, key):
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    try:
        return dict(table.get_entity(partition_key=PARTITION, row_key=key))
    except ResourceNotFoundError:
        raise ReferenceRefused("reference_grant_missing") from None
    except AzureError:
        raise ReferenceRefused("unavailable") from None


def check_quote(table, container, quote):
    """Right before the approval: every image of the quote is still the stored version it was made with, and its
    grant says exactly that. Reads only."""
    for want in _records(quote, datetime(2000, 1, 1, tzinfo=timezone.utc)):
        got = _record(table, want["RowKey"])
        if any(got.get(k) != v for k, v in want.items() if k != "expiresAt"):
            raise ReferenceRefused("reference_grant_missing")
        if _props(container, quote.project_id, want["image"]) != (want["blobEtag"], want["sizeBytes"]):
            raise ReferenceRefused("image_missing")


def check_payload(table, container, item_key, payload, now):
    """The sender, before it makes an attempt: each address in this shot's request is a grant for this very
    shot, in this order, not expired, for an image whose stored version is unchanged."""
    import json
    urls = json.loads(payload).get("reference_image_urls")
    if urls is None:
        return
    for place, url in enumerate(urls, 1):
        origin, _, grant = url.rpartition(PATH)
        if not ORIGIN.fullmatch(origin) or not GRANT.fullmatch(grant):
            raise ReferenceRefused("reference_grant_missing")
        r = _record(table, _hash(grant))
        if (r.get("purpose"), r.get("item"), r.get("place")) != (PURPOSE, item_key, place) \
                or now >= datetime.fromisoformat(r["expiresAt"]):
            raise ReferenceRefused("reference_grant_missing")
        if _props(container, r["projectId"], r["image"]) != (r["blobEtag"], r["sizeBytes"]):
            raise ReferenceRefused("image_missing")


def _take(table, key, kind, limit):
    """Use one of ``limit`` numbered places, atomically: each is a row that can be created only once."""
    from azure.core.exceptions import AzureError, ResourceExistsError
    for n in range(1, limit + 1):
        try:
            table.create_entity({"PartitionKey": PARTITION, "RowKey": f"{key}:{kind}:{n:02d}"})
            return
        except ResourceExistsError:
            continue
        except AzureError:
            raise ReferenceRefused("unavailable") from None
    raise ReferenceRefused("used_up")


def serve(table, container, client, grant, *, body, now):
    """(bytes or None, size) for one request from Fal, or ReferenceRefused. ``body`` False: headers only."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError
    if type(grant) is not str or not GRANT.fullmatch(grant):
        raise ReferenceRefused("reference_grant_missing")
    key = _hash(grant)
    r = _record(table, key)
    if r.get("purpose") != PURPOSE or now >= datetime.fromisoformat(r["expiresAt"]):
        raise ReferenceRefused("expired")
    item = client.read("item", {"key": r["item"]})
    if item.kind != COMMITTED or item.result.get("sent") is not True or item.result.get("state") != "admitted":
        raise ReferenceRefused("not_open")                          # not authorized yet, or already final
    _take(table, key, "request", MAX_REQUESTS)
    if not body:
        return None, r["sizeBytes"]
    _take(table, key, "body", MAX_BODIES)
    if type(r["sizeBytes"]) is not int or not 0 < r["sizeBytes"] <= MAX_STORED:
        raise ReferenceRefused("image_missing")
    try:
        data = container.get_blob_client(r["blobKey"]).download_blob(
            offset=0, length=r["sizeBytes"] + 1, etag=r["blobEtag"], match_condition=MatchConditions.IfNotModified,
            max_concurrency=1).readall()
    except AzureError:
        raise ReferenceRefused("image_missing") from None
    if len(data) != r["sizeBytes"] or sha256(data).hexdigest() != r["image"]:
        raise ReferenceRefused("image_missing")
    return data, len(data)


# ----------------------------------------------------------------------------------- settings
CONTAINER_ENV, ORIGIN_ENV = "STUDIO_REFERENCE_CONTAINER", "STUDIO_PUBLIC_ORIGIN"
_CONTAINER = re.compile(r"https://[a-z0-9]{3,24}\.blob\.core\.windows\.net/[a-z0-9](?:[a-z0-9-]{1,61})[a-z0-9]")


def open_container(env):
    """The private image container with this process's own identity, or ReferenceRefused when it is not set up."""
    from azure.storage.blob import ContainerClient
    from ledger_identity import managed_identity_credential
    url = env.get(CONTAINER_ENV, "")
    if not _CONTAINER.fullmatch(url) or not env.get("AZURE_CLIENT_ID"):
        raise ReferenceRefused("reference_images_off")
    return ContainerClient.from_container_url(url, credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env),
                                              connection_timeout=5, read_timeout=20, retry_total=1)
