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
