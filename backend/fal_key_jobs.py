"""R209, R210, R211: what the balance reader, the clip-saving job and the rendering job do about key versions.

With the switch off (``LEDGER_KEY_VERSIONS`` not "1") nothing here is called and every job reads its key as in 5.4.4.
With it on, the ledger alone names the entry and the version. The jobs' own reading of the vault stays as it is: it gets
a copy of the settings in which name and version come from the ledger. Anything missing stops the job; no setting of the
job, and no old name in the code, ever takes its place.

Before a loaded key is used, the job tells the ledger which key it really holds (``begin_use``). Another one than the
ledger's record stops the job. For a new key that opens its one proof run."""
import functools
import threading
import time
from datetime import datetime
from hashlib import sha256

from ledger_client import COMMITTED, REFUSED
from ledger_key_names import ENTRIES, VERSION_RE, notice_line

SWITCH = "LEDGER_KEY_VERSIONS"
_SETTINGS = {
    "render": ("STUDIO_FAL_RENDER_SECRET_NAME", "STUDIO_FAL_RENDER_SECRET_VERSION"),
    "billing": ("STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"),
    "requests": ("STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION"),
    "clip": (None, "STUDIO_FAL_ADOPTER_SECRET_VERSION"),             # its name is fixed in the code, and is the right one
}


class KeyVersionUnknown(RuntimeError):
    """The ledger did not name a version. The job must do nothing."""


class KeyNotTold(KeyVersionUnknown):
    """The ledger gave no clear answer about a loaded key. The job stops as well, but this says nothing about the key."""


def switched_on(env):
    """Half set is not off: any other value than the two known ones stops the job."""
    value = env.get(SWITCH, "0")
    if value not in ("0", "1"):
        raise KeyVersionUnknown("the switch for key versions is neither on nor off")
    return value == "1"


def _version(client, purpose, use):
    got = client.read("key_version", {"purpose": purpose, "use": use})
    if got.kind == REFUSED and got.code == "key_version_missing" and use == "proof":
        return None
    r = got.result if got.kind == COMMITTED else None
    if type(r) is not dict or r.get("entry") != ENTRIES[purpose] or type(r.get("version")) is not str \
            or not VERSION_RE.fullmatch(r["version"]):
        raise KeyVersionUnknown(purpose)
    return r["version"]


def key_env(client, env, purposes, *, proof=None):
    """A copy of ``env`` for these keys. ``proof``: the one purpose whose NEW version this run is to try."""
    out = dict(env)
    for purpose in purposes:
        version = _version(client, purpose, "proof" if purpose == proof else "work")
        if version is None:
            raise KeyVersionUnknown(purpose)
        name_var, version_var = _SETTINGS[purpose]
        if name_var:
            out[name_var] = ENTRIES[purpose]
        out[version_var] = version
    return out


def _loaded_with(purpose, version):
    """What else is known of this loading: the vault's own end date, and the name of this run in Azure."""
    import os
    from studio_vault_credentials import ENDS
    end = ENDS.get((ENTRIES[purpose], version))
    return {"execution": os.environ.get("CONTAINER_APP_JOB_EXECUTION_NAME", ""), **({"vault_end": end} if end else {})}


def begin_use(client, purpose, version, key, *, proof, claim=None):
    """This version was read from the vault, and this is the key in it: its ID's fingerprint goes to the ledger, never the key.
    The number of this use; ``end_uses`` says that it is over. Anything but a clear "right key" stops the job. ``claim``: the
    balance reader's own, as the writer issued it to this run; without it the use holds the version and can never be evidence."""
    fp, more = sha256(key.partition(":")[0].encode()).hexdigest(), _loaded_with(purpose, version)
    if not more["execution"]:                                        # Azure always names a run; without the name nothing it does could count
        raise KeyNotTold(purpose)
    o = client.command("key_use_begin", {"purpose": purpose, "version": version, "key_id_fp": fp, "proof": proof,
                                        **({} if claim is None else {"claim": claim}), **more})
    if o.kind != COMMITTED:                                          # two writers at once, or the ledger is away
        raise KeyNotTold(purpose)
    if o.result["state"] != "right_key" or not o.result["useId"]:
        raise KeyVersionUnknown(purpose)
    return o.result["useId"]


WORK_THREAD, WAIT_FOR_WORK = "ledger-preflight", 5.0                 # the name is ledger_worker_main's; a test holds them equal


def still_at_work(seconds=None):
    """A read that ran out of time goes on in the background, with the key. It gets a few seconds to come to its end."""
    until = time.monotonic() + (WAIT_FOR_WORK if seconds is None else seconds)
    while True:                                                      # looked at again after each end: that work may have begun another
        left = [t for t in threading.enumerate() if t.name == WORK_THREAD and t is not threading.current_thread()]
        if not left:
            return False
        left[0].join(max(0.0, until - time.monotonic()))
        if left[0].is_alive():
            return True


def end_uses(client, uses):
    """The run holds no key any more: said only when all of its work has really ended. Otherwise, and without a clear answer, the
    uses stay open, and with them an old version stays on, until ADMIN gives Azure's record of this run."""
    if still_at_work():
        return
    ids = [u for u in uses if u]                                     # looked at only now: a late read may have added one
    for _ in range(3):
        if not ids or client.command("key_use_end", {"use_ids": ids}).kind == COMMITTED:
            return


def to_prove(client, purposes):
    """The purpose that has a new version waiting for its proof, or None."""
    return next((p for p in purposes if _version(client, p, "proof") is not None), None)


def tell_proof(client, use_id, worked, item=None):
    """After the one named proof run. The ledger looks for its own rows of that run. A lost answer is no failure: the run then
    counts for nothing, and the next one opens a new proof."""
    o = client.command("record_key_proof", {"use_id": use_id, "worked": worked is True, **({"item": item} if item else {})})
    return o.result["state"] if o.kind == COMMITTED else "later:" + str(o.code or o.kind)


class _WholeList:
    """The reader as it is, but a key list that names a key twice is not read at all."""

    def __init__(self, reader):
        self._reader = reader

    def __getattr__(self, name):
        return getattr(self._reader, name)

    def pages(self, path, *args, **kw):
        from ledger_evidence_source import ReadFailed
        rows = self._reader.pages(path, *args, **kw)
        ids = [r.get("key_id") if type(r) is dict else None for r in rows]
        if path == "keys" and len(set(map(str, ids))) != len(ids):
            raise ReadFailed("key shape")
        return rows


def answer_check(client, reader, account):
    """The balance reader: what Fal's own key list says about the key ADMIN has just pasted. None: nothing asked.
    It reads with the billing key as always, and the ledger judges the answer."""
    from ledger_evidence_source import ReadFailed, key_policy_attestation
    asked = client.read("key_open_check")
    if asked.kind != COMMITTED or asked.result is None:
        return None
    try:
        reader.begin()
        try:
            got = key_policy_attestation(_WholeList(reader), account=account, key_id_fp=asked.result["keyIdFp"])
        finally:
            reader.end()
    except ReadFailed:
        return "key_list_unread"                                     # asked again at the next run
    o = client.command("record_key_check", {"check_id": asked.result["checkId"], **{
        k: got[k] for k in ("found", "key_list_digest", "team_fp", "key_id_fp", "effective") if got[k] is not None}})
    return o.result["state"] if o.kind == COMMITTED else "refused:" + str(o.code or o.kind)


def check_itself(client, reader, account, seen):
    """A new billing key while the old one is over: before this run reads anything else, Fal's list, read with the key itself,
    has to show that it is the app's, with the approved rights and the date that ADMIN gave. The ledger judges. None: the run may
    go on. Otherwise it ends here, and nothing of it reaches the ledger's money."""
    from ledger_evidence_source import ReadFailed, key_policy_attestation
    got = client.read("key_version", {"purpose": "billing", "use": "proof"})
    if got.kind != COMMITTED:
        return "later"
    if got.result["checksItself"] is not True:
        return None
    try:
        reader.begin()
        try:
            said = key_policy_attestation(_WholeList(reader), account=account, key_id_fp=got.result["keyIdFp"])
        finally:
            reader.end()
    except ReadFailed:
        if "billing" in seen["refused"] and seen["use"]:             # Fal's own no to this key
            return tell_proof(client, seen["use"], False)
        return seen["wrong"] or "key_list_unread"
    o = client.command("record_key_self", {"use_id": seen["use"], **{
        k: said[k] for k in ("found", "key_list_digest", "team_fp", "key_id_fp", "effective") if said[k] is not None}})
    return None if o.kind == COMMITTED and o.result["state"] == "passed" else o.result["state"] if o.kind == COMMITTED else "later"


def settle_unclear(client, list_versions):
    """An unclear write of the key service: look for its mark among the versions of the one entry this job reads.
    ``list_versions(entry)`` gives (version, tags, enabled, end date) without any value. Only a whole version counts: with the
    mark, switched on, and with exactly the end date of the permit. Not finding it is told too, and settles nothing. Nothing is
    ever written to the vault here."""
    asked = client.read("key_unclear")
    if asked.kind != COMMITTED or asked.result is None:
        return None
    mark = asked.result["mark"]
    try:
        end = datetime.fromisoformat(asked.result["vaultExpiresAt"]).replace(microsecond=0)       # the vault keeps whole seconds
        marked = [row for row in list_versions(asked.result["entry"]) if (row[1] or {}).get("permit-mark") == mark]
        found = sorted(v for v, _, enabled, ends in marked if enabled is True and ends is not None and ends.replace(microsecond=0) == end)
    except Exception:
        return "vault_unread"
    # something carries the mark and is not what was written, or ADMIN has already switched it off in Azure: it is never taken, but
    # the look counts, so that ADMIN can end the change
    odd = len(marked) > 1 or len(found) != len(marked)
    o = client.command("settle_key_save", {"mark": mark, "versions": [] if odd else found})
    return ("vault_unexpected" if odd else o.result["state"]) if o.kind == COMMITTED else "refused:" + str(o.code or o.kind)


def vault_versions(secret_client):
    """``list_versions`` over the vault's own client: version data only. The jobs' present right to their entry covers it."""
    def listing(entry):
        return [(p.version, p.tags, p.enabled, p.expires_on) for p in secret_client.list_properties_of_secret_versions(entry)]
    return listing


# ---------------------------------------------------------------------- the three jobs, with the switch on
def _report(out, job, **fields):
    import json
    out.write(json.dumps({"job": job, **fields}, sort_keys=True) + "\n")


def _listing(env, client_id):
    """``list_versions`` with this job's own identity, for the one entry it may read. Opened only when it is needed."""
    def listing(entry):
        from studio_vault_credentials import _managed_client
        with _managed_client(f"https://{env['STUDIO_FAL_VAULT_NAME']}.vault.azure.net", client_id) as vault:
            return vault_versions(vault)(entry)
    return listing


def after_work(client, env, listing=None):
    """What every job does once its own work is over: look for an unclear write of its own entry."""
    return settle_unclear(client, listing or _listing(env, env["AZURE_CLIENT_ID"]))


def lane_env(client, env):
    """The rendering job: (its settings, whether it may send). Before the new activation exists there is nothing to send
    with; then the new version is loaded only so that it can be attested."""
    got = client.read("key_version", {"purpose": "render", "use": "work"})
    if got.kind == REFUSED and got.code == "activation_missing":
        return (key_env(client, env, ("render",), proof="render"), False) if to_prove(client, ("render",)) else (None, False)
    return key_env(client, env, ("render",)), True


def _ask_to_tidy(client, env, post=None):
    """Something is to be switched off: ask the key service once. It decides nothing from this call, and it may be asked
    again at every run until the ledger says that it is done."""
    got = client.read("key_switch_off")
    if got.kind != COMMITTED or not got.result["versions"]:
        return None
    url = env.get("FAL_KEY_SERVICE_URL", "")
    if not url.startswith("https://") or url.count("/") != 2:
        return "service_address"
    try:
        if post is None:
            import requests
            from fal_key_callers import bearer
            headers = {"Authorization": bearer(env)}
            post = lambda u: requests.post(u, json={}, headers=headers, timeout=60, allow_redirects=False).status_code          # noqa: E731
        return "asked" if post(url + "/v1/tidy") == 200 else "not_done"
    except Exception:
        return "not_done"


def say_notices(client, out):
    """R212: the line that the email looks for, once for each saved version, also when the key service could not say it."""
    got = client.read("key_notices")
    for n in got.result["notices"] if got.kind == COMMITTED else ():
        out.write(notice_line(n) + "\n")
        client.command("record_key_notice", {"notice": n["notice"]})


def _list_read(source):
    """Did this run read the newest request list for the lasting record (R246)? That record replaces the run's own list."""
    now = getattr(source, "_tick_now", None)
    return now is not None and any(r[0] == "req" and r[1] == "recent" and r[3] == now for r in getattr(source, "coverage_reads", ()))


def _watch(source, client, env, proof):
    """Notes what the run's own rows say about its reads: the balance (billing key) and the request list (requests key), and
    tells the ledger which keys were loaded, before the first of them is used."""
    seen = {"billing": False, "requests": False, "use": None, "uses": [], "wrong": None, "refused": set()}
    source.run_claim = None                                          # the run itself sets it when the writer has issued it
    plain, load, ask = source.rows, source.reader.read_keys, getattr(source.reader, "_request_once", None)

    def asked(method, url, body=None, key="billing"):
        from ledger_evidence_source import ReadFailed
        try:
            return ask(method, url, body, key)
        except ReadFailed as no:
            if str(no) in ("http 401", "http 403"):                  # Fal's own no to this key. A slow or broken Fal is none
                seen["refused"].add(key)
            raise
    if ask is not None:
        source.reader._request_once = asked

    @functools.wraps(load)                                           # the reader looks at its arguments
    def loaded(*args, **kw):
        keys = load(*args, **kw)
        if not seen.get("told"):
            for purpose, key in zip(("billing", "requests"), keys, strict=True):
                try:
                    seen["uses"].append(begin_use(client, purpose, env[_SETTINGS[purpose][1]], key, proof=purpose == proof,
                                                  claim=source.run_claim))
                    if purpose == proof:
                        seen["use"] = seen["uses"][-1]
                except KeyVersionUnknown as no:
                    seen["wrong"] = "not_confirmed" if isinstance(no, KeyNotTold) else "not_the_recorded_one"
                    raise
            seen["told"] = True
        return keys
    source.reader.read_keys = loaded

    @functools.wraps(plain)                                          # the job looks whether it takes a deadline
    def rows(*args, **kw):
        listed = False
        for row in plain(*args, **kw):
            if row.get("kind") == "obs":
                seen["billing"] = row.get("ok") is True
            if row.get("kind") == "recon":
                listed = row.get("readStatus") == "read"
            seen["requests"] = listed or _list_read(source)
            yield row
        seen["requests"] = listed or _list_read(source)
    source.rows = rows
    return seen


def _afterwards(client, env, post, listing, out):
    """Also after a run in which Fal refused the key: otherwise a change that is to help could never be finished."""
    fields = {"unclear": after_work(client, env, listing), "tidy": _ask_to_tidy(client, env, post)}
    say_notices(client, out)
    return {k: v for k, v in fields.items() if v is not None}


def balance_reader_main(env, *, connect, production, run, out, post=None, listing=None):
    """One run of the balance reader with the versions that the ledger names. With a new billing or requests key this is its
    proof run: one complete run, with both reads good, and the ledger makes it the one in use. ``run`` is the unchanged job."""
    try:
        client = connect(env)
        proof = to_prove(client, ("billing", "requests"))
        env = key_env(client, env, ("billing", "requests"), proof=proof)
    except KeyVersionUnknown:
        _report(out, "collector", refused="key version unknown")
        return 5
    prod = production(env)
    seen = _watch(prod["source"], client, env, proof) if prod["source"] is not None else {}
    try:
        return _reader_run(client, env, prod, seen, proof, run=run, out=out, post=post, listing=listing)
    finally:
        end_uses(client, seen.get("uses", ()))


def _reader_run(client, env, prod, seen, proof, *, run, out, post, listing):
    import io
    import json
    if proof == "billing" and seen:
        no = check_itself(client, prod["source"].reader, prod["source"].account, seen)
        if no is not None:
            _report(out, "fal-keys", itself=no, **_afterwards(client, env, post, listing, out))
            return 2
        seen.pop("told", None)                                       # the run itself opens its own proof, under its own claim
    text = io.StringIO()
    code = run(env=env, connect=lambda _env: client, out=text, **prod)
    out.write(text.getvalue())
    try:
        said = json.loads(text.getvalue().splitlines()[-1])
    except (ValueError, IndexError):
        said = {"halted": "no report"}
    fields = {}
    complete = code == 0 and not {"skipped", "halted", "refused"} & set(said)
    read_failed = complete or str(said.get("halted", "")).startswith("evidence source")
    good = complete and seen.get("billing") is True and seen.get("requests") is True
    # a run that was skipped, or that Fal did not answer, says nothing: only a good one, or Fal's own no to exactly the new key
    if seen.get("use") and (good or (read_failed and proof in seen["refused"])):
        fields["proof"] = tell_proof(client, seen["use"], good)
    if seen.get("wrong"):
        fields["key"] = seen["wrong"]
    source = prod["source"]
    if proof != "billing" and "billing" in seen.get("refused", ()):   # from now on only a new billing key can help (ADMIN, Jan 1)
        if seen["uses"]:                                             # the billing key is the first that a run writes down
            client.command("record_key_refused", {"version": env[_SETTINGS["billing"][1]], "use_id": seen["uses"][0]})
    if complete:
        fields["check"] = answer_check(client, source.reader, source.account)
        if fields["check"] is None and client.command("key_check_first", {}).result not in (None, {"checkId": None}):
            fields["check"] = "first:" + str(answer_check(client, source.reader, source.account))
    if complete or read_failed:                                      # none of this needs Fal
        fields |= _afterwards(client, env, post, listing, out)
    fields = {k: v for k, v in fields.items() if v is not None}
    if fields:
        _report(out, "fal-keys", **fields)
    return code


def clip_env(client, env):
    """The clip-saving job: (its settings, whether this run is to prove a new version)."""
    proof = to_prove(client, ("clip",))
    return key_env(client, env, ("clip",), proof=proof), proof


def clip_seen(client, env, proof, fal):
    """Right after the key was loaded and before it is used: this use's number. ``clip_client`` puts it on each saved clip."""
    version, key = env[_SETTINGS["clip"][1]], fal.client.api_key
    fal.key_refused = False
    for name in ("status", "result"):                                # only Fal's own 401 or 403 is a word against the key
        if (ask := getattr(fal.client, name, None)) is not None:
            setattr(fal.client, name, _noting(fal, ask))
    return begin_use(client, "clip", version, key, proof=proof is not None)


def clip_client(client, use_id):
    """The job's client, with one command changed: a saved clip is recorded together with the key use that fetched it."""
    class Named:
        def __getattr__(self, name):
            return getattr(client, name)

        def command(self, name, args=None, **kw):
            return client.command("key_record_archive", {**args, "use_id": use_id}) if name == "record_archive" else client.command(name, args, **kw)
    return Named()


def _noting(fal, ask):
    def asked(*args, **kw):
        try:
            return ask(*args, **kw)
        except Exception as no:
            fal.key_refused = fal.key_refused or getattr(no, "error_code", "") == "provider_authentication"
            raise
    return asked


def lane_key(client, env, read_key, uses, *, attest=False):
    """The rendering job: each run that loads its key is written down first, also one that only attests a new key. Each send is bound to
    that key by the ledger as well. Another key, or no clear answer: no key for the run, so nothing is sent."""
    def read():
        key = read_key()
        if not uses:
            uses.append(begin_use(client, "render", env[_SETTINGS["render"][1]], key, proof=attest))
        return key
    return read


def lane_client(client, uses):
    """The job's client, with one addition: before a run's first attempt, the ledger is told which loaded key this holder of the lane
    sends with. Without its clear yes no attempt is made."""
    told = set()

    class Named:
        def __getattr__(self, name):
            return getattr(client, name)

        def command(self, name, args=None, *, execution_id=None, **kw):
            if name == "create_intent" and execution_id not in told:
                o = client.command("key_use_lane", {"use_id": uses[0]}, execution_id=execution_id)
                if o.kind != COMMITTED:
                    return o
                told.add(execution_id)
            return client.command(name, args, **({"execution_id": execution_id} if execution_id is not None else {}), **kw)
    return Named()


def lane_loaded(client, read_named):
    """Once a day the rendering job loads its key also without a video, so that the ledger knows which version it really uses."""
    got = client.read("key_version", {"purpose": "render", "use": "work"})
    if got.kind != COMMITTED:
        raise KeyNotTold("render")
    if got.result["seen"] is not True:
        read_named()


def clip_after(client, env, use_id, report, fal, proof, listing=None):
    """The first clip that this run saved proves the new clip key; only Fal's own refusal of the key counts against it. A run
    without a clip says nothing. Then: has a finished paid shot proven the render key?"""
    fields, details = {}, [(f"item:{report.get('approval')}:{s.get('position', 0) - 1:03d}", s.get("detail")) for s in report.get("shots", ())]
    if proof is not None:
        saved = next((item for item, d in details if d == "recorded"), None)
        if saved is not None:
            fields["proof"] = tell_proof(client, use_id, True, saved)
        elif fal.key_refused:
            fields["proof"] = tell_proof(client, use_id, False)
    o = client.command("prove_render_key", {})
    if o.kind == COMMITTED and o.result["state"] == "active":
        fields["render"] = "proven"
    fields["unclear"] = after_work(client, env, listing)
    return {k: v for k, v in fields.items() if v is not None}
