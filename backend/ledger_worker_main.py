"""R184 step 3h: the deployed lane worker (one-clip or long-video), one run per schedule tick.

    connect (managed identity, health + inventory pinned)
    -> acquire_lane_lock (writer-issued execution id)
    -> for each admitted shot of this lane, in order:
         recovery first   (an earlier run's leftovers; the step-3b note on a NEW execution)
         payload bytes    (exact bytes; sha256 must equal the approved shot digest - checked here
                           before the ledger is asked, and again by the ledger at mark_sending)
         Fal key          (Key Vault, pinned version, read BEFORE the shot's 20 s window opens and
                           held in memory for that one shot only)
         run_shot         (create_intent -> mark_sending -> ONE POST -> report -> read back)
    -> release_lane

Recovery under a new execution (advisory view, never a send):
- abort_stale_unsent : an UNSENT attempt left by an earlier execution whose lease ended. This run
                       aborts it (confirmed by read-back) and may then send the shot.
- settlement         : an attempt that reached sending (any execution). Never re-sent; the
                       settlement job expires it and reconciles. Skipped.
- wait / reacquire   : an attempt still held by a live lease. Skipped.
- abandon_attempt    : only possible for this run's own attempt (cannot happen at the top of a
                       fresh run); followed and confirmed if it does.

The run stops starting new shots when the lane lease is within LEASE_STOP_MARGIN_SECONDS of its
end, when the ledger reports the dispatch Stop (at create_intent or at mark_sending), or when the
Fal key cannot be read or is not a key the send path would accept. It never retries a send.

Step 3h2 (review):
- The key is checked with the send path's own rule (ledger_worker.valid_fal_key) right after it is
  read and BEFORE create_intent: a malformed key stops the whole run with no attempt created, so
  it can never burn shots. The send path keeps the same check as a backstop.
- The lease is checked again immediately before run_shot, after recovery, payload and vault work;
  the payload and vault reads are bounded by what is left of the lease budget.
- release_lane is retried (same execution) on retry/unavailable/unknown outcomes within a small
  budget. lane_inflight is reported as deferred to settlement, never as released; an unconfirmed
  release is reported separately. The report printed at the end holds outcomes and codes only - no key, no nonce, no
payload, no execution id.
"""
import hashlib
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone

from ledger_client import COMMITTED, REFUSED, RETRY, UNAVAILABLE, UNKNOWN
from ledger_worker import NOT_SENT, SEND_UNKNOWN, SENT, fal_post_transport, run_shot, valid_fal_key

LANES = ("one-clip", "long-video")
LANE_LEASE_SECONDS = 600
LEASE_STOP_MARGIN_SECONDS = 150          # no new shot unless this much of the lease remains
STOPPING_CODES = frozenset({"stopped"})           # create_intent refused
STOPPING_DECLINES = frozenset({"dispatch_stopped"})  # mark_sending declined (Stop raced the intent)
MAX_PENDING_ITEMS = 200                  # one run looks at no more than this many shots (ledger pages)
PREFLIGHT_MAX_SECONDS = 30               # one payload or vault read, at most (and never past the lease budget)
SHOT_TRIES = 3                           # 5.3: only after an attempt proven aborted unsent
RELEASE_TRIES = 4
RELEASE_BACKOFF_SECONDS = (0.5, 1.0, 2.0)


WORK_THREAD = "ledger-preflight"          # fal_key_jobs looks for it: while one is alive, a key may still be in use


class PreflightTimeout(Exception):
    pass


def _bounded(fn, seconds, cap=PREFLIGHT_MAX_SECONDS):
    """Run one preflight read on a daemon thread and wait at most ``seconds`` (and at most ``cap``;
    None = no cap). A late result is dropped (never used). Exceptions from ``fn`` propagate."""
    if seconds <= 0:
        raise PreflightTimeout()
    box = {}

    def run():
        try:
            box["value"] = fn()
        except BaseException as exc:          # noqa: BLE001 - handed to the caller
            box["error"] = exc
    t = threading.Thread(target=run, daemon=True, name=WORK_THREAD)
    t.start()
    t.join(seconds if cap is None else min(seconds, cap))
    if t.is_alive():
        raise PreflightTimeout()
    if "error" in box:
        raise box["error"]
    return box["value"]


class PayloadUnavailable(Exception):
    pass


class PayloadSource:
    """Where an admitted shot's exact request bytes come from, looked up by item key only.

    Step 3j: the work list is no longer read from here. It comes from the ledger's
    ``pending_items`` read (admitted, unsent, approval active), so stale payload rows can never
    hide a pending shot. Contract (written by the Studio approval path, read-only here):
      payload(item_key) -> (bytes, digest) with digest == sha256(bytes), the approved shot digest
    """

    def payload(self, item_key):
        raise NotImplementedError


class TablePayloadSource(PayloadSource):
    """Azure Table 'LvShotPayloads': PartitionKey = lane, RowKey = item key, payloadB64, digest.
    Read-only, point reads by key only; the table client is the worker's own managed identity
    with read rights only."""

    def __init__(self, table, lane, images=None, clock=lambda: datetime.now(timezone.utc), origin=None):
        if lane not in LANES:
            raise ValueError("lane")
        self.table, self.lane = table, lane
        self.clock, self.origin = clock, origin      # 5.4: Studio's exact public address
        self.images = images                 # 5.4: opens the private image container (read only), or None

    def check_references(self, item_key, payload):
        from reference_images import ReferenceRefused, check_payload
        if self.images is None:
            raise PayloadUnavailable("reference_images_off")
        try:
            with self.images() as container:
                check_payload(self.table, container, item_key, payload, self.clock(), self.origin)
        except ReferenceRefused as exc:
            raise PayloadUnavailable("reference_" + str(exc).removeprefix("reference_")) from None

    def payload(self, item_key):
        import base64
        try:
            row = self.table.get_entity(partition_key=self.lane, row_key=item_key)
            data = base64.b64decode(row["payloadB64"], validate=True)
            return data, row["digest"]
        except Exception as exc:
            raise PayloadUnavailable("payload") from exc


class WorkListUnavailable(Exception):
    pass


def ledger_pending(client, lane, cap=None):
    """Step 3j: the lane's work list from the ledger, page by page, at most ``cap`` keys
    (MAX_PENDING_ITEMS). Anything but a committed, well-formed page stops the list (never guessed)."""
    cap = MAX_PENDING_ITEMS if cap is None else cap
    keys, after = [], None
    while len(keys) < cap:
        body = {"lane": lane} if after is None else {"lane": lane, "after": after}
        page = client.read("pending_items", body)
        if page.kind != COMMITTED:
            raise WorkListUnavailable(page.code or page.kind)
        keys.extend(page.result["items"])
        after = page.result["next"]
        if after is None:
            break
    return keys[:cap]


def _exact_payload(source, item_key):
    data, digest = source.payload(item_key)
    if type(data) is not bytes or not data or type(digest) is not str or len(digest) != 64:
        raise PayloadUnavailable("payload shape")
    if hashlib.sha256(data).hexdigest() != digest:
        raise PayloadUnavailable("payload digest mismatch")         # never asked of the ledger
    return data


def _check_references(source, item_key, payload):
    """5.4: a shot with reference images is sent only while every one of them can be read. Skipped otherwise,
    before any attempt is made, and looked at again by the next run."""
    from reference_images import ReferenceRefused, references_in
    try:
        if references_in(payload) is None:
            return
    except ReferenceRefused:
        raise PayloadUnavailable("reference_grant_missing") from None
    source.check_references(item_key, payload)


def _prepare_shot(client, item_key, execution_id):
    """Recovery first. Returns None when the shot may be attempted now, or a skip reason."""
    item = client.read("item", {"key": item_key})
    if item.kind != COMMITTED:
        return "item_unconfirmed"
    if item.result["state"] != "admitted" or item.result["sent"] is True:
        return "not_admitted"
    view = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
    if view.kind != COMMITTED:
        return "recovery_unconfirmed"
    action, attempt = view.result["action"], view.result["activeAttempt"]
    if action == "none":
        return None
    if action == "abort_stale_unsent" and attempt:
        o = client.command("abort_stale_unsent", {"attempt_key": attempt}, execution_id=execution_id)
        again = client.read("recovery", {"item_key": item_key, "execution_id": execution_id})
        if again.kind == COMMITTED and again.result["action"] == "none" and \
                again.result["activeAttempt"] == attempt and again.result["attemptState"] == "aborted_unsent":
            return None                       # step-3h2 Low: the SAME attempt, read back as aborted_unsent
        return "stale_abort_unconfirmed:" + o.kind
    if action == "abandon_attempt" and attempt:
        o = client.command("abandon_attempt", {"attempt_key": attempt}, execution_id=execution_id)
        if o.kind == COMMITTED and o.result["state"] == "aborted_unsent":
            return None
        return "abandoned_" + (o.result["state"] if o.kind == COMMITTED else o.kind)
    return "recovery_" + action                                    # settlement / wait / reacquire_lane


def _release(client, lane, execution_id, sleep):
    """Step-3h2 Medium: one lane release, retried for the SAME execution on transient or ambiguous
    outcomes. Returns released | deferred_to_settlement | unconfirmed:<kind or code>."""
    last = "unknown"
    for attempt in range(RELEASE_TRIES):
        if attempt:
            sleep(RELEASE_BACKOFF_SECONDS[min(attempt - 1, len(RELEASE_BACKOFF_SECONDS) - 1)])
        rel = client.command("release_lane", {"lane": lane}, execution_id=execution_id)
        if rel.kind == COMMITTED or (rel.kind == REFUSED and rel.code == "lane_not_held"):
            return "released"                 # lane_not_held: no longer this execution's (protocol)
        if rel.kind == REFUSED and rel.code == "lane_inflight":
            return "deferred_to_settlement"   # a send is in flight; settlement expires it, the lease lapses
        if rel.kind == REFUSED:
            return "unconfirmed:" + (rel.code or "refused")
        last = rel.code or rel.kind           # retry / unavailable / unknown: the same release again
        if rel.kind not in (RETRY, UNAVAILABLE, UNKNOWN):
            break
    return "unconfirmed:" + last


def key_id_fp(key):
    """v3 §4.2: the Fal key ID is the part before ':' (Fal's ``<keyId>:<secret>`` format); only its
    sha256 ever leaves memory. None if the key has no ID part."""
    import hashlib
    if type(key) is not str or ":" not in key:
        return None
    kid = key.split(":", 1)[0]
    return hashlib.sha256(kid.encode()).hexdigest() if kid else None


def lane_binding(key, env):
    """v3 §10.3: what mark_sending re-binds, taken from the same key object the send will use and
    from the deployment's own pinned settings. None (refused by the ledger) if anything is missing."""
    fp = key_id_fp(key)
    version = env.get("STUDIO_FAL_RENDER_SECRET_VERSION")
    image, revision, client_id = (env.get("LEDGER_DEPLOYMENT_IMAGE_DIGEST"), env.get("LEDGER_DEPLOYMENT_REVISION"),
                                  env.get("AZURE_CLIENT_ID"))
    if not (fp and version and image and revision and client_id):
        return None
    return {"key_id_fp": fp, "vault_version": version,
            "deployment": {"imageDigest": image, "revision": revision, "clientId": client_id}}


def attest_render_main(client, lane, challenge_id, read_fal_key, env):
    """v3 §10.3 render attestation: the long-video lane identity reports the key ID fingerprint, the
    Vault version and the deployment it actually loaded, against one open writer challenge. It reads
    the key into memory only to take its ID; it never contacts Fal and never sends."""
    from ledger_client import COMMITTED
    if lane != "long-video":
        return "lane_not_attestable"
    ch = client.read("challenge", {"challenge_id": challenge_id})
    if ch.kind != COMMITTED or ch.result.get("state") != "open" or not ch.result.get("nonce"):
        return "challenge_unavailable"
    try:
        key = read_fal_key()
    except Exception:
        return "key_unavailable"
    binding = lane_binding(key, env)
    del key
    if binding is None:
        return "binding_incomplete"
    o = client.command("attest_render", {"challenge_id": challenge_id, "nonce": ch.result["nonce"], **binding})
    return "attested" if o.kind == COMMITTED else "refused:" + str(o.code or o.kind)


def attest_open_check(client, lane, read_fal_key, env):
    """5.3: the activation check an administrator opened in Studio, found in the ledger instead of being
    handed over by script. None when there is nothing to attest. It never sends, and it never stops the run:
    the ledger alone decides whether the lane may send."""
    if lane != "long-video":
        return None
    try:
        got = client.read("open_challenge")
        if got.kind != COMMITTED or got.result is None or got.result["renderAttested"]:
            return None
        return attest_render_main(client, lane, got.result["challengeId"], read_fal_key, env)
    except Exception:
        return "attest_error"


def _lease_left(clock, started):
    return LANE_LEASE_SECONDS - LEASE_STOP_MARGIN_SECONDS - (clock() - started)


def input_gate(env):
    """5.5 (R157, V10 round 7): None while ``LEDGER_INPUT_CHECK`` is not 1. Otherwise (item key, payload) -> None, or why this shot may not be
    sent now: its video was not admitted with exactly these bytes, something stricter was found since, or it is not known.
    The job only reads one table of Studio's for it."""
    if env.get("LEDGER_INPUT_CHECK", "0") == "0":
        return None
    if env["LEDGER_INPUT_CHECK"] != "1" or not env.get("STUDIO_VERSIONS_TABLE_ACCOUNT") or not env.get("STUDIO_VERSIONS_TABLE"):
        return lambda item_key, payload: "input_check_unclear"
    from azure.data.tables import TableServiceClient
    from content_safety import Store
    from ledger_identity import managed_identity_credential
    store = Store(TableServiceClient(endpoint=f"https://{env['STUDIO_VERSIONS_TABLE_ACCOUNT']}.table.core.windows.net",
                                     credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env), connection_timeout=2, read_timeout=3,
                                     retry_total=0).get_table_client(env["STUDIO_VERSIONS_TABLE"]))
    return gate_of(store)


def gate_of(store):
    from content_safety import SafetyRefused

    def gate(item_key, payload):
        try:
            store.still_admitted("film:" + item_key.split(":")[1], send=hashlib.sha256(payload).hexdigest())
        except SafetyRefused as no:
            return {"content_refused": "input_refused", "content_unchecked": "input_not_admitted"}.get(str(no), "input_check_unclear")
        except Exception:
            return "input_check_unclear"
        return None
    return gate


def run_lane(client, lane, source, *, read_fal_key, post, clock=time.monotonic, sleep=time.sleep, binding_env=None, gate=None):
    if lane not in LANES:
        raise ValueError("lane")
    started = clock()                         # before acquire: the lease cannot have started earlier
    report = {"lane": lane, "shots": [], "stopped_because": None}
    acquired = client.command("acquire_lane_lock", {"lane": lane})
    if acquired.kind != COMMITTED:
        report["stopped_because"] = "lane_" + (acquired.code or acquired.kind)
        return report
    execution_id = acquired.result["executionId"]
    try:
        try:                                  # step-3h3 Low: the scan shares the lease budget
            pending = _bounded(lambda: ledger_pending(client, lane), _lease_left(clock, started))
        except PreflightTimeout:
            report["stopped_because"] = "work_source_timeout"
            pending = []
        except Exception:
            report["stopped_because"] = "work_source_unavailable"
            pending = []
        for item_key in pending:
            if _lease_left(clock, started) <= 0:
                report["stopped_because"] = "lease_low"
                break
            skip = _prepare_shot(client, item_key, execution_id)
            if skip is not None:
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": skip})
                continue
            try:
                payload = _bounded(lambda: _exact_payload(source, item_key), _lease_left(clock, started))
                _bounded(lambda: _check_references(source, item_key, payload), _lease_left(clock, started))
            except PreflightTimeout:
                report["stopped_because"] = "lease_low"
                break
            except PayloadUnavailable as exc:
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": str(exc)})
                continue
            except Exception:
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": "payload"})
                continue
            try:
                key = _bounded(read_fal_key, _lease_left(clock, started))   # before the 20 s window opens
            except PreflightTimeout:
                report["stopped_because"] = "lease_low"
                break
            except Exception:
                report["stopped_because"] = "fal_key_unavailable"
                break
            if not valid_fal_key(key):            # step-3h2 Medium: before create_intent, never a burn
                key = None
                report["stopped_because"] = "fal_key_invalid"
                break
            if _lease_left(clock, started) <= 0:  # step-3h2 Medium: rechecked right before the shot
                key = None
                report["stopped_because"] = "lease_low"
                break
            binding = lane_binding(key, binding_env) if binding_env is not None else None
            why = None

            def look():
                if gate is None:
                    return None
                try:
                    return _bounded(lambda: gate(item_key, payload), _lease_left(clock, started))      # noqa: B023 - used in this turn only
                except PreflightTimeout:
                    return "input_check_unclear"
            try:
                for _ in range(SHOT_TRIES):
                    why = look()                             # before an attempt is made, and once more right before the ledger's word to send
                    if why is not None:
                        break
                    r = run_shot(client, item_key=item_key, execution_id=execution_id, payload=payload,
                                 fal_key=lambda: key, post=post, clock=clock, binding=binding, sleep=sleep, last=look)
                    if r.outcome == "held":
                        why = r.detail
                        break
                    # another attempt only when the ledger itself says this one is aborted and unsent
                    if not (r.outcome == "abandoned" and r.detail == "aborted_unsent") \
                            or _lease_left(clock, started) <= 0:
                        break
            finally:
                key = None
            if why is not None:                              # nothing was sent for it in this try; its money stays held until the video is stopped or its cutoff ends it
                report["shots"].append({"item": item_key, "outcome": "skipped", "detail": why})
                continue
            report["shots"].append({"item": item_key, "outcome": r.outcome, "recorded": r.recorded,
                                    "bound": r.bound, "detail": r.detail})
            if (r.outcome == "no_intent" and r.detail in STOPPING_CODES) or \
                    (r.outcome == "declined" and r.detail in STOPPING_DECLINES):
                report["stopped_because"] = "dispatch_stopped"
                break
    finally:
        report["lane_release"] = _release(client, lane, execution_id, sleep)
        report["lane_released"] = report["lane_release"] == "released"
    return report


def summary_counts(report):
    out = {SENT: 0, NOT_SENT: 0, SEND_UNKNOWN: 0}
    for s in report["shots"]:
        if s["outcome"] in out:
            out[s["outcome"]] += 1
    return out


def main(argv=None, *, env=None, connect=None, source=None, read_fal_key=None, post=None, out=sys.stdout):
    """Container entrypoint. Exit 0: the run finished (whatever it sent). Exit 3: settings refused.
    Exit 4: the writer was not the expected protocol and inventory. Nothing is sent on 3 or 4."""
    from ledger_identity import LedgerConfigError
    env = os.environ if env is None else env
    lane = env.get("LEDGER_LANE", "")
    if lane == "one-clip":    # B6: one-clip dispatch is disabled in the v3 pilot; refused before any I/O
        out.write(json.dumps({"lane": lane, "refused": "one_clip_disabled"}) + "\n")
        return 3
    try:
        if lane not in LANES:
            raise LedgerConfigError("LEDGER_LANE must be one-clip or long-video")
        if connect is None:
            from ledger_identity import connect
        client = connect(env)
    except LedgerConfigError as exc:
        out.write(json.dumps({"lane": lane, "refused": str(exc)}) + "\n")
        return 4 if "writer" in str(exc) else 3
    may_send = True
    if env.get("LEDGER_KEY_VERSIONS", "0") != "0":              # 5.5 (R210); off: as before
        import fal_key_jobs
        try:
            fal_key_jobs.switched_on(env)
            named, may_send = fal_key_jobs.lane_env(client, env)
        except fal_key_jobs.KeyVersionUnknown:
            out.write(json.dumps({"lane": lane, "refused": "key version unknown"}) + "\n")
            return 5
        if named is None:                                       # no key is activated, and none is waiting
            out.write(json.dumps({"lane": lane, "idle": "no key in use", "unclear": fal_key_jobs.after_work(client, env)}) + "\n")
            return 0
        env = named
    if read_fal_key is None:
        from studio_vault_credentials import read_render_key
        read_fal_key = lambda: read_render_key(env=env)            # noqa: E731
    uses = []
    if env.get("LEDGER_KEY_VERSIONS", "0") != "0":
        read_fal_key = fal_key_jobs.lane_key(client, env, read_fal_key, uses, attest=not may_send)
    try:
        return _lane_main(fal_key_jobs.lane_client(client, uses) if env.get("LEDGER_KEY_VERSIONS", "0") != "0" else client, lane, env, may_send, source, read_fal_key, post, out)
    finally:
        if env.get("LEDGER_KEY_VERSIONS", "0") != "0":          # also with no use yet: a read that is just ending may still add one
            fal_key_jobs.end_uses(client, uses)


def _lane_main(client, lane, env, may_send, source, read_fal_key, post, out):
    if env.get("LEDGER_ATTEST_CHALLENGE"):                      # v3 §10.3: attest only, never send
        result = attest_render_main(client, lane, env["LEDGER_ATTEST_CHALLENGE"], read_fal_key, env)
        out.write(json.dumps({"lane": lane, "attest": result}, sort_keys=True) + "\n")
        return 0 if result == "attested" else 2
    if env.get("LEDGER_KEY_VERSIONS", "0") != "0" and may_send:
        import fal_key_jobs
        try:
            fal_key_jobs.lane_loaded(client, read_fal_key)
        except Exception as no:                                    # the vault, the ledger, or another key: nothing is sent
            out.write(json.dumps({"lane": lane, "refused": "not the recorded key" if type(no) is fal_key_jobs.KeyVersionUnknown else "key not confirmed"}) + "\n")
            return 5
    if source is None and may_send:
        source = _production_source(env, lane)
    attested = attest_open_check(client, lane, read_fal_key, env)
    if not may_send:                                            # the new key is saved but not activated yet
        out.write(json.dumps({"lane": lane, "attest": attested, "idle": "key not activated"}, sort_keys=True) + "\n")
        return 0
    report = run_lane(client, lane, source, read_fal_key=read_fal_key, post=post or fal_post_transport(),
                      binding_env=env, gate=input_gate(env))
    if attested is not None:
        report["attest"] = attested
    report["counts"] = summary_counts(report)
    out.write(json.dumps(report, sort_keys=True) + "\n")
    return 0


def _production_source(env, lane):
    from azure.data.tables import TableServiceClient
    from ledger_identity import managed_identity_credential
    account = env["LEDGER_PAYLOAD_STORAGE_ACCOUNT"]
    table = TableServiceClient(endpoint=f"https://{account}.table.core.windows.net",
                               credential=managed_identity_credential(env["AZURE_CLIENT_ID"], env),
                               connection_timeout=2, read_timeout=3, retry_total=0
                               ).get_table_client(env["LEDGER_PAYLOAD_TABLE"])
    from reference_images import CONTAINER_ENV, ORIGIN_ENV, open_container
    return TablePayloadSource(table, lane, (lambda: open_container(env)) if env.get(CONTAINER_ENV) else None,
                              origin=env.get(ORIGIN_ENV))


if __name__ == "__main__":
    sys.exit(main())
