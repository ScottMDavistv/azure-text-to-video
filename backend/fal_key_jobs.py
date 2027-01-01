"""R209, R210, R211: what the balance reader, the clip-saving job and the rendering job do about key versions.

With the switch off (``LEDGER_KEY_VERSIONS`` not "1") nothing here is called and every job reads its key as in 5.4.4.
With it on, the ledger alone names the entry and the version. The jobs' own reading of the vault stays as it is: it gets
a copy of the settings in which name and version come from the ledger. Anything missing stops the job; no setting of the
job, and no old name in the code, ever takes its place."""
from ledger_client import COMMITTED, REFUSED
from ledger_key_names import ENTRIES, VERSION_RE

SWITCH = "LEDGER_KEY_VERSIONS"
_SETTINGS = {
    "render": ("STUDIO_FAL_RENDER_SECRET_NAME", "STUDIO_FAL_RENDER_SECRET_VERSION"),
    "billing": ("STUDIO_FAL_COLLECTOR_BILLING_SECRET_NAME", "STUDIO_FAL_COLLECTOR_BILLING_SECRET_VERSION"),
    "requests": ("STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_NAME", "STUDIO_FAL_COLLECTOR_REQUESTS_SECRET_VERSION"),
    "clip": (None, "STUDIO_FAL_ADOPTER_SECRET_VERSION"),             # its name is fixed in the code, and is the right one
}


class KeyVersionUnknown(RuntimeError):
    """The ledger did not name a version. The job must do nothing."""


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


def to_prove(client, purposes):
    """The purpose that has a new version waiting for its proof, or None."""
    return next((p for p in purposes if _version(client, p, "proof") is not None), None)


def tell_proof(client, purpose, env, worked):
    """After the named proof run. "not_idle" and a lost answer are no failure: the next run says it again."""
    o = client.command("record_key_proof", {"purpose": purpose, "version": env[_SETTINGS[purpose][1]], "worked": worked is True})
    return o.result["state"] if o.kind == COMMITTED else "later:" + str(o.code or o.kind)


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
            got = key_policy_attestation(reader, account=account, key_id_fp=asked.result["keyIdFp"])
        finally:
            reader.end()
    except ReadFailed:
        return "key_list_unread"                                     # asked again at the next run
    o = client.command("record_key_check", {"check_id": asked.result["checkId"], **{
        k: got[k] for k in ("found", "key_list_digest", "team_fp", "key_id_fp", "effective") if got[k] is not None}})
    return o.result["state"] if o.kind == COMMITTED else "refused:" + str(o.code or o.kind)


def settle_unclear(client, list_versions):
    """An unclear write of the key service: look for its mark among the versions of the one entry this job reads.
    ``list_versions(entry)`` gives (version, tags) without any value. Nothing is ever written to the vault here."""
    asked = client.read("key_unclear")
    if asked.kind != COMMITTED or asked.result is None:
        return None
    mark = asked.result["mark"]
    try:
        found = sorted(v for v, tags in list_versions(asked.result["entry"]) if (tags or {}).get("permit-mark") == mark)
    except Exception:
        return "vault_unread"
    o = client.command("settle_key_save", {"mark": mark, "versions": found[:20]})
    return o.result["state"] if o.kind == COMMITTED else "refused:" + str(o.code or o.kind)


def vault_versions(secret_client):
    """``list_versions`` over the vault's own client: version data only. The jobs' present right to their entry covers it."""
    def listing(entry):
        return [(p.version, p.tags) for p in secret_client.list_properties_of_secret_versions(entry)]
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
    if post is None:
        import requests
        post = lambda u: requests.post(u, json={}, timeout=60, allow_redirects=False).status_code          # noqa: E731
    try:
        return "asked" if post(url + "/v1/tidy") == 200 else "not_done"
    except Exception:
        return "not_done"


def _watch(source):
    """Notes what the run's own rows say about its reads: the balance (billing key) and the request list (requests key)."""
    seen = {"billing": False, "requests": False}
    plain = source.rows

    def rows(*args, **kw):
        for row in plain(*args, **kw):
            if row.get("kind") == "obs":
                seen["billing"] = row.get("ok") is True
            if row.get("kind") == "recon":
                seen["requests"] = row.get("readStatus") == "read"
            yield row
    source.rows = rows
    return seen


def balance_reader_main(env, *, connect, production, run, out, post=None, listing=None):
    """One run of the balance reader with the versions that the ledger names. With a new billing or requests key this is its
    proof run: one complete run, with both reads good, and the ledger makes it the one in use. ``run`` is the unchanged job."""
    import io
    import json
    try:
        client = connect(env)
        proof = to_prove(client, ("billing", "requests"))
        env = key_env(client, env, ("billing", "requests"), proof=proof)
    except KeyVersionUnknown:
        _report(out, "collector", refused="key version unknown")
        return 5
    prod = production(env)
    seen = _watch(prod["source"]) if prod["source"] is not None else {}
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
    if proof is not None and read_failed:                       # a run that was skipped or stopped by something else says nothing
        fields["proof"] = tell_proof(client, proof, env, complete and seen.get("billing") is True and seen.get("requests") is True)
    source = prod["source"]
    if complete:
        fields["check"] = answer_check(client, source.reader, source.account)
        fields["unclear"] = after_work(client, env, listing)
        fields["tidy"] = _ask_to_tidy(client, env, post)
    fields = {k: v for k, v in fields.items() if v is not None}
    if fields:
        _report(out, "fal-keys", **fields)
    return code


def clip_env(client, env):
    """The clip-saving job: (its settings, the new version it is trying or None). A new version that has already worked is
    reported again, so that it is taken in as soon as nothing is being built, and the run goes on with the one in use."""
    got = client.read("key_version", {"purpose": "clip", "use": "proof"})
    if got.kind == COMMITTED and got.result["proven"]:
        client.command("record_key_proof", {"purpose": "clip", "version": got.result["version"], "worked": True})
        return key_env(client, env, ("clip",)), None
    proof = to_prove(client, ("clip",))
    env = key_env(client, env, ("clip",), proof=proof)
    return env, proof


def clip_after(client, env, proof, report, listing=None):
    """The first clip that this run saved proves the new clip key; a clip that could not be read counts against it. A run
    without a clip says nothing. Then: has a finished paid shot proven the render key?"""
    fields, details = {}, [(s.get("state"), s.get("detail")) for s in report.get("shots", ())]
    if proof is not None:
        if any(d in ("recorded", "confirmed") for _, d in details):
            fields["proof"] = tell_proof(client, "clip", env, True)
        elif any(d == "adopter_unverified" for _, d in details):
            fields["proof"] = tell_proof(client, "clip", env, False)
    o = client.command("prove_render_key", {})
    if o.kind == COMMITTED and o.result["state"] == "active":
        fields["render"] = "proven"
    fields["unclear"] = after_work(client, env, listing)
    return {k: v for k, v in fields.items() if v is not None}
