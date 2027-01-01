"""Release 5.4: the owner's reference images, and the one way Fal can read them.

Upload: PNG, JPEG or WebP. The picture is decoded, turned upright, reduced to MAX_SIDE and written again as a
new JPEG, so no metadata or hidden content survives. It is stored privately, create-only, under the SHA-256 of
the new bytes, inside its project.

Grant: Fal reads an image from ``<public address>/fal-reference/<ID>``. The ID is made before the approval, so
the approved payload digest covers it. It holds 256 random bits, its expiry, a commitment (SHA-256) to its whole
record, and a signature:
- the record names the one project, plan, shot, place, image, stored version, size and expiry. The sender and
  the serving path recompute the commitment from the record they read, so a record changed after the approval is
  refused by both; nothing in storage can point an approved address at other bytes;
- the signature lets the gateway refuse any made-up or expired ID by itself, with no call behind it.
Only the ID's SHA-256 is stored, as the record's key. It answers only while the ledger says that exact shot was
authorized to be sent and is not final, and at most MAX_REQUESTS times and MAX_BODIES full copies; any use at all
counts against MAX_TRIES first. The limits are create-only rows in the table, so two requests, two processes or a
restart can never use the same place twice. Every refusal looks the same. The ID is
never logged, and never put in a path of the private API.

The sender checks the same records before it spends an attempt (``check_payload``). A failed fetch is never a
reason to send again."""
import base64
import hmac
import json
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
CHECK_SIDE = 1280                           # the length of a video's picture
MAX_TRIES = 40                              # every use of a real address, whatever its answer
MAX_REQUESTS = 20
MAX_BODIES = 10                             # full copies: ten times the image's size
LATE = timedelta(hours=24)                  # Fal may accept a request at the send limit and fetch later
CONTAINER_ENV, ORIGIN_ENV, KEY_ENV = "STUDIO_REFERENCE_CONTAINER", "STUDIO_PUBLIC_ORIGIN", "STUDIO_REFERENCE_KEY"
SHA = re.compile(r"[0-9a-f]{64}")
GRANT = re.compile(r"[A-Za-z0-9_-]{112}")          # 32 random + 4 expiry + 32 commitment + 16 signature, in bytes
SIGNED = b"vr-reference-v1"
ORIGIN = re.compile(r"https://[a-z0-9.-]{3,200}")
PATH = "/fal-reference/"


class ReferenceRefused(Exception):
    """A fixed code. ``unavailable`` means storage or the ledger could not be read; try again later."""


# ----------------------------------------------------------------------------------- upload
def clean(raw, *, side=MAX_SIDE, quality=95):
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
                im.draft("RGB", (side, side))
                im.load()
                im = ImageOps.exif_transpose(im)
                im.thumbnail((side, side))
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
                new.save(out, "JPEG", quality=quality, subsampling=0)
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


def smaller(data):
    """A smaller copy of a stored picture, for the content check alone: Azure takes at most 4 MB. It is kept nowhere and never
    sent to Fal. ADMIN allowed this use of Pillow on December 31, 2026; it opens the picture in the one place above."""
    return clean(data, side=CHECK_SIDE, quality=88)[0]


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


def signing_key(env):
    """32 bytes shared only by this API and the Studio gateway. It proves an ID was made here; it opens nothing."""
    raw = env.get(KEY_ENV, "")
    if not re.fullmatch(r"[0-9a-f]{64}", raw):
        raise ReferenceRefused("reference_images_off")
    return bytes.fromhex(raw)


_COMMITTED = ("purpose", "projectId", "ownerId", "quoteId", "item", "place", "image", "blobKey", "blobEtag", "sizeBytes",
              "expiresAt")


def _commitment(record):
    """Everything the record says. Missing or other-typed fields give another value, never an exception."""
    return sha256(json.dumps([record.get(k) for k in _COMMITTED], ensure_ascii=True, separators=(",", ":"),
                             default=str).encode()).digest()


def _make(key, record):
    head = secrets.token_bytes(32) + int(datetime.fromisoformat(record["expiresAt"]).timestamp()).to_bytes(4, "big") \
        + _commitment(record)
    return base64.urlsafe_b64encode(head + hmac.new(key, SIGNED + head, "sha256").digest()[:16]).decode()


def _commits_to(grant, record):
    return hmac.compare_digest(base64.urlsafe_b64decode(grant)[36:68], _commitment(record))


def signed(key, grant, now):
    """Made here and not expired. The gateway makes the same check before anything else (its own copy)."""
    if type(grant) is not str or not GRANT.fullmatch(grant):
        return False
    raw = base64.urlsafe_b64decode(grant)
    return (hmac.compare_digest(raw[68:], hmac.new(key, SIGNED + raw[:68], "sha256").digest()[:16])
            and now.timestamp() < int.from_bytes(raw[32:36], "big"))


def _props(container, project_id, image):
    from azure.core.exceptions import AzureError, ResourceNotFoundError
    try:
        p = container.get_blob_client(blob_key(project_id, image)).get_blob_properties()
    except ResourceNotFoundError:
        raise ReferenceRefused("image_missing") from None
    except AzureError:
        raise ReferenceRefused("unavailable") from None
    return p.get("etag"), p.get("size")


def resolve(container, chosen, *, project_id, owner_id, quote_id, last_send, origin, key):
    """{shot number: stored reference documents} for ``chosen`` {shot number: [image SHA-256, ...]}, each with
    a new address for exactly this quote. The images must already be stored in this project. ``last_send``: the
    latest send limit this quote can get."""
    if type(origin) is not str or not ORIGIN.fullmatch(origin):
        raise ReferenceRefused("reference_images_off")
    seen, out = {}, {}
    for shot, images in chosen.items():
        docs = []
        for place, image in enumerate(images, 1):
            if type(image) is not str or not SHA.fullmatch(image):
                raise ReferenceRefused("reference_images_invalid")
            etag, size = seen.get(image) or seen.setdefault(image, _props(container, project_id, image))
            doc = {"image": image, "etag": etag, "size_bytes": size, "media_type": "image/jpeg"}
            record = _fields(project_id, owner_id, quote_id, shot, place, doc, last_send)
            docs.append({**doc, "url": origin + PATH + _make(key, record)})
        out[shot] = docs
    return out


def _fields(project_id, owner_id, quote_id, position, place, doc, last_send):
    return {"purpose": PURPOSE, "projectId": project_id, "ownerId": owner_id, "quoteId": quote_id,
            "item": f"item:{quote_id}:{position - 1:03d}", "place": place, "image": doc["image"],
            "blobKey": blob_key(project_id, doc["image"]), "blobEtag": doc["etag"], "sizeBytes": doc["size_bytes"],
            "expiresAt": (last_send + LATE).isoformat()}


def _records(quote, last_send):
    """The exact grant record of every reference image in a quote. Its address already commits to it."""
    for position, shot in enumerate(quote.shots, 1):
        for place, ref in enumerate(shot.references, 1):
            grant = ref.url.rpartition(PATH)[2]
            row = _fields(quote.project_id, quote.owner_id, quote.quote_id, position, place,
                          {"image": ref.image, "etag": ref.etag, "size_bytes": ref.size_bytes}, last_send)
            if not GRANT.fullmatch(grant) or not _commits_to(grant, row):
                raise ReferenceRefused("reference_grant_missing")
            yield {"PartitionKey": PARTITION, "RowKey": _hash(grant), **row}


def create_grants(table, quote, last_send):
    """Before the quote is stored. A record alone opens nothing: the ledger must also have authorized the shot."""
    from azure.core.exceptions import AzureError
    try:
        for row in list(_records(quote, last_send)):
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


def check_quote(table, container, quote, last_send):
    """Right before the approval: every image of the quote is still the stored version it was made with, and its
    grant says exactly that. Reads only."""
    for want in _records(quote, last_send):
        got = _record(table, want["RowKey"])
        if any(got.get(k) != v for k, v in want.items()):
            raise ReferenceRefused("reference_grant_missing")
        if _props(container, quote.project_id, want["image"]) != (want["blobEtag"], want["sizeBytes"]):
            raise ReferenceRefused("image_missing")


def _once(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("duplicate field")
    return out


def references_in(payload):
    """The reference addresses of a Fal request, read as JSON and never searched for as text (a key can be spelled
    with escapes). None: a request without any. Raises ReferenceRefused for anything but plain, single fields."""
    try:
        body = json.loads(payload, object_pairs_hook=_once)
    except (ValueError, RecursionError):
        raise ReferenceRefused("reference_grant_missing") from None
    if type(body) is not dict:
        raise ReferenceRefused("reference_grant_missing")
    if not any(k.startswith("reference_") for k in body):
        return None
    urls = body.get("reference_image_urls")
    if [k for k in body if k.startswith("reference_")] != ["reference_image_urls"] or type(urls) is not list \
            or not 1 <= len(urls) <= 4 or not all(type(u) is str for u in urls):
        raise ReferenceRefused("reference_grant_missing")
    return urls


def check_payload(table, container, item_key, payload, now, origin):
    """The sender, before it makes an attempt: each address in this shot's request is at exactly this Studio's
    public address, and is a grant for this very shot, in this order, not expired. Its record is the one the
    approved address commits to, and the image's stored version is unchanged."""
    if type(origin) is not str or not ORIGIN.fullmatch(origin):
        raise ReferenceRefused("reference_images_off")
    for place, url in enumerate(references_in(payload) or (), 1):
        at, _, grant = url.rpartition(PATH)
        if at != origin or not GRANT.fullmatch(grant):
            raise ReferenceRefused("reference_grant_missing")
        r = _record(table, _hash(grant))
        if not _commits_to(grant, r) or (r.get("purpose"), r.get("item"), r.get("place")) != (PURPOSE, item_key, place) \
                or now >= datetime.fromisoformat(r["expiresAt"]):
            raise ReferenceRefused("reference_grant_missing")
        if _props(container, r["projectId"], r["image"]) != (r["blobEtag"], r["sizeBytes"]):
            raise ReferenceRefused("image_missing")


def _take(table, key, kind, limit):
    """Use one of ``limit`` numbered places, atomically: each is a row that can be created only once. A used-up
    limit costs one read, here and in every other process, now and after any restart."""
    from azure.core.exceptions import AzureError, ResourceExistsError
    try:
        used = sum(1 for _ in table.query_entities("PartitionKey eq @p and RowKey ge @a and RowKey lt @b", select=["RowKey"], parameters={
            "p": PARTITION, "a": f"{key}:{kind}:", "b": f"{key}:{kind};"}))
    except AzureError:
        raise ReferenceRefused("unavailable") from None
    for n in range(used + 1, limit + 1):
        try:
            table.create_entity({"PartitionKey": PARTITION, "RowKey": f"{key}:{kind}:{n:02d}"})
            return
        except ResourceExistsError:
            continue
        except AzureError:
            raise ReferenceRefused("unavailable") from None
    raise ReferenceRefused("used_up")


def serve(table, container, client, grant, *, body, now, key):
    """(bytes or None, size) for one request from Fal, or ReferenceRefused. ``body`` False: headers only."""
    from azure.core import MatchConditions
    from azure.core.exceptions import AzureError
    if not signed(key, grant, now):
        raise ReferenceRefused("reference_grant_missing")
    name = _hash(grant)
    _take(table, name, "try", MAX_TRIES)                            # durable, and before the record, the ledger and the picture
    r = _record(table, name)
    if not _commits_to(grant, r) or r.get("purpose") != PURPOSE or now >= datetime.fromisoformat(r["expiresAt"]):
        raise ReferenceRefused("expired")
    item = client.read("item", {"key": r["item"]})
    if item.kind != COMMITTED or item.result.get("sent") is not True or item.result.get("state") != "admitted":
        raise ReferenceRefused("not_open")                          # not authorized yet, or already final
    _take(table, name, "request", MAX_REQUESTS)
    if not body:
        return None, r["sizeBytes"]
    _take(table, name, "body", MAX_BODIES)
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
