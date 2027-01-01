"""R205 to R212, R244: the API's part of the Fal keys page. Off unless ``STUDIO_FAL_KEYS`` is "1": then every address here
answers as if it did not exist.

It passes things on and decides nothing: the ledger judges, the key service writes. What ADMIN pasted never comes here in
the clear: first the SHA-256 of the key's ID, later one packet that only the key service can open. Every address is for ADMIN
alone: the project's owner AND the one account that ``STUDIO_FAL_KEYS_ADMIN`` names, because these keys belong to the whole
app and not to a project. A save, a discard and the end of an unclear save also need ADMIN's new sign-in, which the ledger
checks itself."""
import hmac
import json
import os
import re
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

import long_video_routes as lv
from ledger_client import COMMITTED, REFUSED
from ledger_key_names import KEY_REFUSALS, PURPOSES
from ledger_studio import StudioHeld

router = APIRouter(prefix="/projects", tags=["fal-keys"])
SHA, ID = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{32}")
PACKET = re.compile(r"[A-Za-z0-9+/]{512}")             # RSA-3072: always 384 bytes
SERVICE_WORDS = frozenset({"key_unreadable", "key_not_the_checked_one", "vault_refused", "not_idle", *KEY_REFUSALS})


def keys_on(env=None):
    return (os.environ if env is None else env).get("STUDIO_FAL_KEYS") == "1"


def _is_admin(seen, env=None):
    """Without the setting nobody is ADMIN here."""
    want = (os.environ if env is None else env).get("STUDIO_FAL_KEYS_ADMIN", "")
    have = str(getattr(seen[0], "entra_object_id", "")) if len(seen) == 1 else ""
    return bool(re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", want)) and hmac.compare_digest(want, have)


def _service_url(env=None):
    url = (os.environ if env is None else env).get("FAL_KEY_SERVICE_URL", "")
    if not re.fullmatch(r"https://[a-z0-9.-]{4,200}", url):
        raise StudioHeld("key_service_unavailable")
    return url


def ask_service(path, body, *, timeout=60, post=None):
    """One call to the key service over the private network. A lost answer to "save" is never repeated: the ledger and the
    job that reads the entry find out what happened."""
    import requests
    from fal_key_callers import bearer
    post = post or requests.post
    try:
        try:
            headers = {"Authorization": bearer(os.environ)}            # the API's own identity, for the key service alone
        except Exception:
            raise StudioHeld("key_service_unavailable") from None
        r = post(_service_url() + path, json=body, headers=headers, timeout=timeout, allow_redirects=False)
        doc = r.json()
    except StudioHeld:
        raise
    except Exception:
        raise StudioHeld("key_outcome_unknown" if path == "/v1/save" else "key_service_unavailable") from None
    if r.status_code == 200 and type(doc) is dict:
        return doc
    code = doc.get("code") if type(doc) is dict else None
    if r.status_code == 422 and code in SERVICE_WORDS:
        raise StudioHeld(code)
    raise StudioHeld("key_outcome_unknown" if path == "/v1/save" and r.status_code >= 500 else "key_service_unavailable")


def _wake(get=None):
    """The key service sleeps while nobody uses it. Woken when a check begins, it is up long before the permit, which lives
    five minutes and uses up ADMIN's sign-in. Nothing is sent and nothing depends on the answer."""
    import requests
    try:
        (get or requests.get)(_service_url() + "/healthz", timeout=60, allow_redirects=False)
    except Exception:                                     # asleep, away or not set: the permit step says so if it still is
        return


def _told(outcome):
    if outcome.kind == COMMITTED:
        return outcome.result
    raise StudioHeld((outcome.code or "refused") if outcome.kind == REFUSED else "ledger_unavailable")


async def _run(project, request, fn, *, keys=None, writes=True, then=None):
    if not keys_on():
        raise lv._problem(404, "not_found")
    if writes:
        lv._setup_gate()
    authorization, body = lv._authorization(request), None
    if keys is not None:
        body = await lv._read_plan(request, max_bytes=4096)
        if type(body) is not dict or not keys[0] <= set(body) <= keys[0] | keys[1]:
            raise lv._problem(422, "invalid_request")

    def run():
        seen = []
        lv._setup_owner(str(project), authorization, seen=seen)
        if not _is_admin(seen):
            raise lv._problem(403, "project_owner_required")
        return fn(lv._setup_client(), body)
    return JSONResponse(await run_in_threadpool(lv._r184_call, run), headers=lv._NO_STORE,
                        background=BackgroundTask(then) if then else None)      # only after a good answer


def _need(ok):
    if not ok:
        raise StudioHeld("invalid_request")


def _check_id(value):
    if not ID.fullmatch(value):
        raise lv._problem(404, "not_found")
    return value


@router.get("/{project_id}/fal-keys")
async def fal_keys(project_id: UUID, request: Request):
    return await _run(project_id, request, lambda client, _: _told(client.read("key_status")), writes=False)


def _first(client):
    """The four present versions with their end dates, as the install wrote them into ``STUDIO_FAL_KEYS_START``. No secret:
    a version is only a name in the vault. Without the setting, or with half of it, there is no first start."""
    try:
        versions = json.loads(os.environ.get("STUDIO_FAL_KEYS_START", ""))
    except ValueError:
        raise StudioHeld("keys_not_started") from None
    return _told(client.read("key_start_values", {"versions": versions}))


@router.post("/{project_id}/fal-keys/start/preview")
async def start_preview(project_id: UUID, request: Request):
    """R210: what ADMIN confirms once, before the page can be used: the keys that are in use today."""
    def run(client, _):
        got = _first(client)
        return {"keys": [{"purpose": p, "expiresAt": got["values"]["versions"][p]["expiresAt"]} for p in PURPOSES], "confirm": got["confirm"]}
    return await _run(project_id, request, run, keys=(set(), set()))


@router.post("/{project_id}/fal-keys/start")
async def start(project_id: UUID, request: Request):
    token = request.headers.get("x-ledger-owner-token")

    def run(client, body):
        _need(type(body["confirm"]) is str and SHA.fullmatch(body["confirm"]) and type(token) is str and 0 < len(token) <= 8192)
        return _told(client.command("key_start", {"operation_id": str(uuid4()), "versions": _first(client)["values"]["versions"]},
                                    owner_headers={"X-Ledger-Owner-Token": token, "X-Ledger-Confirm": body["confirm"]}))
    return await _run(project_id, request, run, keys=({"confirm"}, set()))


@router.post("/{project_id}/fal-keys/checks")
async def open_check(project_id: UUID, request: Request):
    """With a fingerprint: a pasted key. Without: the key in use (R244). ``endsOn``: a new billing key while the old one is over."""
    def run(client, body):
        fp, ends = body.get("fingerprint"), body.get("endsOn")
        _need(ends is None or (fp is not None and body["purpose"] == "billing" and type(ends) is str and re.fullmatch(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}", ends)))
        _need(body["purpose"] in PURPOSES and (fp is None or (type(fp) is str and SHA.fullmatch(fp))))
        return _told(client.command("key_check_open", {"purpose": body["purpose"], **({"key_id_fp": fp} if fp else {}), **({"ends_on": ends} if ends else {})}))
    return await _run(project_id, request, run, keys=({"purpose"}, {"fingerprint", "endsOn"}), then=_wake)


@router.get("/{project_id}/fal-keys/checks/{check_id}")
async def read_check(project_id: UUID, check_id: str, request: Request):
    return await _run(project_id, request, lambda client, _: _told(client.read("key_check", {"check_id": _check_id(check_id)})), writes=False)


@router.post("/{project_id}/fal-keys/checks/{check_id}/preview")
async def permit_preview(project_id: UUID, check_id: str, request: Request):
    """What ADMIN is about to confirm. The fingerprint stays here; the confirmation covers it."""
    def run(client, _):
        got = _told(client.read("key_permit_values", {"check_id": _check_id(check_id)}))
        return {"purpose": got["values"]["purpose"], "expiresAt": got["values"]["expiresAt"], "confirm": got["confirm"]}
    return await _run(project_id, request, run, keys=(set(), set()))


@router.post("/{project_id}/fal-keys/checks/{check_id}/permit")
async def permit(project_id: UUID, check_id: str, request: Request):
    """ADMIN's new sign-in and confirmation: one permit, and the key service's public key for exactly this permit."""
    token = request.headers.get("x-ledger-owner-token")

    def run(client, body):
        _need(type(body["confirm"]) is str and SHA.fullmatch(body["confirm"]) and type(token) is str and 0 < len(token) <= 8192)
        got = _told(client.command("key_permit_issue", {"check_id": _check_id(check_id)},
                                   owner_headers={"X-Ledger-Owner-Token": token, "X-Ledger-Confirm": body["confirm"]}))
        key = ask_service("/v1/open", {"permit": got["permit"]}).get("key")
        _need(type(key) is str and 500 <= len(key) <= 700 and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", key))
        return {"permit": got["permit"], "expiresAt": got["expiresAt"], "key": key}
    return await _run(project_id, request, run, keys=({"confirm"}, set()))


@router.post("/{project_id}/fal-keys/save")
async def save(project_id: UUID, request: Request):
    def run(_client, body):
        _need(all(type(v) is str for v in body.values()) and SHA.fullmatch(body["permit"]) and PACKET.fullmatch(body["packet"]))
        state = ask_service("/v1/save", body).get("state")
        if state not in ("saved", "unclear"):
            raise StudioHeld("key_outcome_unknown")
        return {"state": state}
    return await _run(project_id, request, run, keys=({"permit", "packet"}, set()))


def _confirmed(body, token):
    _need(type(body["confirm"]) is str and SHA.fullmatch(body["confirm"]) and type(token) is str and 0 < len(token) <= 8192)
    return {"X-Ledger-Owner-Token": token, "X-Ledger-Confirm": body["confirm"]}


def _saved_one(body):
    _need(body["purpose"] in PURPOSES and type(body["version"]) is str and ID.fullmatch(body["version"]))
    return {"purpose": body["purpose"], "version": body["version"]}


@router.post("/{project_id}/fal-keys/discard/preview")
async def discard_preview(project_id: UUID, request: Request):
    return await _run(project_id, request, lambda client, body: {"confirm": _told(client.read("key_discard_values", _saved_one(body)))["confirm"]},
                      keys=({"purpose", "version"}, set()))


@router.post("/{project_id}/fal-keys/discard")
async def discard(project_id: UUID, request: Request):
    """A saved key that is not in use, with ADMIN's new sign-in. The present one stays. "discarded" says only that it will not be
    used; that it is switched off in the vault is said by the list, once the key service has the vault's own word for it."""
    token = request.headers.get("x-ledger-owner-token")

    def run(client, body):
        got = _told(client.command("key_discard", _saved_one(body), owner_headers=_confirmed(body, token)))
        try:
            ask_service("/v1/tidy", {})
        except StudioHeld:
            pass                                          # the balance reader asks again
        return got
    return await _run(project_id, request, run, keys=({"purpose", "version", "confirm"}, set()))


_RECORD = {"id": 400, "name": 60, "status": 20, "startTime": 40, "endTime": 40}


def _record(body):
    """Azure's own words about one run, as ADMIN copied them: five short texts. What they mean is judged by the ledger alone."""
    r = body["record"]
    _need(type(r) is dict and set(r) == set(_RECORD) and all(type(v) is str and 0 < len(v) <= _RECORD[k] for k, v in r.items()))
    return {"record": r}


def _receipt(body):
    _need(type(body["receipt"]) is str and SHA.fullmatch(body["receipt"]))
    return {"receipt": body["receipt"]}


@router.post("/{project_id}/fal-keys/runs/preview")
async def run_end_preview(project_id: UUID, request: Request):
    """R211: a run that died without a word keeps an old key on. What ADMIN confirms after looking at exactly that run in Azure."""
    def run(client, body):
        got = _told(client.read("key_run_end_values", _record(body)))
        return {"execution": got["values"]["record"]["name"], "status": got["values"]["record"]["status"], "endedAt": got["values"]["record"]["endTime"], "confirm": got["confirm"]}
    return await _run(project_id, request, run, keys=({"record"}, set()))


@router.post("/{project_id}/fal-keys/runs/close")
async def run_end(project_id: UUID, request: Request):
    token = request.headers.get("x-ledger-owner-token")
    return await _run(project_id, request, lambda client, body: _told(client.command("key_run_end", _record(body), owner_headers=_confirmed(body, token))),
                      keys=({"record", "confirm"}, set()))


@router.post("/{project_id}/fal-keys/handover/preview")
async def handover_preview(project_id: UUID, request: Request):
    """R211: the last step of the set-up, once: the install's receipt, which shows that every older run of the jobs had ended."""
    return await _run(project_id, request, lambda client, body: {"confirm": _told(client.read("key_handover_values", _receipt(body)))["confirm"]},
                      keys=({"receipt"}, set()))


@router.post("/{project_id}/fal-keys/handover")
async def handover(project_id: UUID, request: Request):
    token = request.headers.get("x-ledger-owner-token")
    return await _run(project_id, request, lambda client, body: _told(client.command("key_handover", _receipt(body), owner_headers=_confirmed(body, token))),
                      keys=({"receipt", "confirm"}, set()))


@router.post("/{project_id}/fal-keys/unclear/preview")
async def close_preview(project_id: UUID, request: Request):
    """A save whose answer was lost and that no job has found: what ADMIN confirms after looking in Azure."""
    def run(client, _):
        got = _told(client.read("key_close_values"))
        return {"purpose": got["values"]["purpose"], "since": got["values"]["usedAt"], "confirm": got["confirm"]}
    return await _run(project_id, request, run, keys=(set(), set()))


@router.post("/{project_id}/fal-keys/unclear/close")
async def close_unclear(project_id: UUID, request: Request):
    token = request.headers.get("x-ledger-owner-token")
    return await _run(project_id, request, lambda client, body: _told(client.command("key_close", {}, owner_headers=_confirmed(body, token))),
                      keys=({"confirm"}, set()))
