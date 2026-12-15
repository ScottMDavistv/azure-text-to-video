"""Release 5.0.1 hosted long-video roles: worker, settlement and assembly.

Launch (one role per process and identity; see docs/release-5.0.1-hosted-runbook.md):

    python long_video_worker.py --role worker --check        # configuration only
    python long_video_worker.py --role worker --run          # bounded run
    python long_video_worker.py --role settlement --run
    python long_video_worker.py --role assembly --run

Default configuration refuses every role. --check never opens storage. --run
loops one bounded step at a time until the job holds, completes, or the run
budget is spent, printing a heartbeat about every minute.

Safety model (worker):
* One original shot in flight per job. The next shot cannot be claimed until
  the previous one has a recorded terminal success.
* Owner, intake, parent hold, cancellation and the paid permit are checked
  before the intent is committed and again after, immediately before the send.
* The durable intent commits before the first provider byte. Only the process
  that committed it in this call may send, and only once.
* After restart an intent without a recorded acceptance holds forever; a known
  accepted request is resumed by its exact request ID. Nothing resubmits.
"""

import argparse
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import os
import sys
import time

import job_timeline as timeline
import long_video_attempt_journal as journal
from long_video_attempt_proof import AttemptHeld
import long_video_hosted as hosted
from long_video_hosted import (
    HostedHeld, admission_check, approved_quote, archive_shot,
    fence_refusals, install_synthetic_fence, intake_open, owner_active, role_config, write_attestation,
)
from long_video_providers import ProviderHeld, compose_prompt


_WINDOW = timedelta(seconds=30)
# A paid send must START at least this long before the permit cutoff (the Fal
# client's 30 s request timeout plus margin). This bounds when a send may begin,
# not when the remote side finishes: connect/read timeouts apply separately.
_SEND_MARGIN = timedelta(seconds=45)
# Budget for the post-claim rechecks (parent hold, journal and owner reads) before dispatch.
_RECHECK = timedelta(seconds=15)
def _fixture_model(cfg, quote):
    # Legacy injectable providers retain their exact call shape; paid production
    # always uses the fixed Wan 2.6 adapter, checked by approved_quote.
    return ({"model_endpoint": quote.model_endpoint}
            if cfg.provider == "synthetic" and quote.model_id is not None else {})


_SERVICES = {"worker": "long-video-worker", "settlement": "long-video-settlement",
             "assembly": "long-video-assembly"}


def utc_now():
    return datetime.now(timezone.utc)


def _held(code, **more):
    return {"state": "held", "reason": code, "submission_authorized": False,
            "automatic_retry_allowed": False, **more}


def _scope_only(cfg):
    b = cfg.binding

    def check(project, owner, quote_id, *_):
        return (project, owner, quote_id) == (b.project_id, b.owner_id, b.quote_id)
    return check


def _position_view(jobs, cfg, position):
    b = cfg.binding
    try:
        plan, scope, parent, bits, cancelled = journal._context(
            jobs, b.project_id, b.owner_id, b.quote_id, position)
        row = journal._get(jobs, scope, parent, optional=True)
    except AttemptHeld as error:
        raise HostedHeld(str(error)) from None
    return plan, scope, parent, bits, cancelled, row


def attestation_reader(sources, cfg):
    """read_attestation port for long_video_source.stage_original (worker image only)."""
    from long_video_source import ShotSourceReceipt

    def read(binding):
        row = hosted.read_attestation_row(sources, binding.quote_id, binding.position)
        if row is None:
            return None
        b = cfg.binding
        expected = hosted.attestation_row(b, binding.position, binding.attempt_id, binding.request_id,
                                    cfg.target, row.get("etag"), row.get("sizeBytes"), row.get("sha256"))
        if ({k: row.get(k) for k in expected} != expected
                or (binding.project_id, binding.owner_id, binding.quote_id, binding.quote_digest,
                    binding.target, binding.private_key)
                != (b.project_id, b.owner_id, b.quote_id, b.quote_digest, cfg.target, expected["privateKey"])):
            return None
        return ShotSourceReceipt(binding, row["etag"], row["sizeBytes"], row["sha256"])
    return read



def _owner_port(cfg, jobs, owners, sources=None):
    """The table read for owner checks.

    5.2.1 (no separate ledger): the ledger table itself, as before. Split mode
    (cfg.owner_table set): a distinct owner client is required; a missing,
    null or aliased one (the ledger or the source table) holds instead of
    falling back to reading owners from the ledger (ChatGPT ed6f317 Low).
    """
    if cfg.owner_table is None:
        return jobs if owners is None else owners
    if owners is None or owners is jobs or (sources is not None and owners is sources):
        raise HostedHeld("owner_table_required")
    return owners


# --------------------------------------------------------------------------
# Worker
# --------------------------------------------------------------------------

def worker_step(cfg, jobs, sources, container, provider, *, clock=utc_now, env=None, owners=None):
    """Advance at most one shot by one transition. Never sends twice.

    owners: the table read for owner checks (Release 5.2.2); None means jobs.
    """
    q = approved_quote(jobs, cfg)
    for position in range(1, len(q.shots) + 1):
        _, _, _, _, cancelled, row = _position_view(jobs, cfg, position)
        if row is None:
            if cancelled.phase != "open" or cancelled.bits & (1 << (position - 1)):
                timeline.mark("job", "held", reason="refused")
                return {"state": "cancelled", "position": position, "submission_authorized": False,
                        "automatic_retry_allowed": False}
            if cfg.drain:
                timeline.mark("worker", "held", reason="refused")
                return {"state": "drained", "position": position, "submission_authorized": False,
                        "automatic_retry_allowed": False}
            return _admit(cfg, jobs, q, position, provider, clock=clock, env=env,
                          owners=_owner_port(cfg, jobs, owners, sources))
        if row["state"] == "intent":
            timeline.mark("provider", "unknown", reason="outcome_unconfirmed")
            timeline.mark("worker", "held", reason="outcome_unconfirmed")
            return _held("submit_outcome_unknown", position=position)
        if row["state"] == "accepted":
            return _poll(cfg, jobs, sources, container, provider, q, position, row, clock=clock)
        if row.get("outcome") != "completed":
            timeline.mark("worker", "held", reason="worker_failed")
            return _held("shot_failed_no_replacement", position=position)
    timeline.mark("worker", "ready")
    return {"state": "shots_complete", "shots": len(q.shots), "submission_authorized": False,
            "automatic_retry_allowed": False}


def _admit(cfg, jobs, q, position, provider, *, clock, env, owners):
    b = cfg.binding
    if cfg.drain:
        return _held("drain_cannot_submit", position=position)
    check = admission_check(owners, cfg, clock=clock, env=env)
    if not check(b.project_id, b.owner_id, b.quote_id, position):
        timeline.mark("worker", "held", reason="intake_paused" if not intake_open(env) else "unauthorized")
        return _held("admission_refused", position=position)
    try:
        prompt = compose_prompt(q, position)
        hosted.provider_binding(jobs, cfg, create=True)
    except ProviderHeld as error:
        timeline.mark("worker", "held", reason="validation")
        return _held(str(error), position=position)
    except HostedHeld as error:
        timeline.mark("worker", "held", reason="configuration")
        return _held(str(error), position=position)
    # Never claim a shot that could not be sent in time. Checked immediately before
    # the claim, and the claim's own write deadline ends before the send margin.
    deadline = clock() + _WINDOW
    if cfg.not_after is not None:
        deadline = min(deadline, cfg.not_after - _SEND_MARGIN - _RECHECK)
        if deadline - clock() < timedelta(seconds=5):
            timeline.mark("worker", "held", reason="refused")
            return _held("paid_window_closing", position=position)
    try:
        claimed = journal.claim_original(jobs, project=b.project_id, owner=b.owner_id, quote_id=b.quote_id,
                                         position=position, deadline=deadline,
                                         may_claim=check, clock=clock)
    except AttemptHeld as error:
        # A claim whose acknowledgment was lost reads back as an intent on the
        # next step and then holds; it is never a send permit.
        timeline.mark("worker", "held", reason="state_conflict")
        return _held(str(error), position=position)
    attempt = claimed["attempt_id"]
    # Recheck everything after the durable intent, immediately before the send.
    try:
        approved_quote(jobs, cfg)
        _, _, _, _, cancelled, row = _position_view(jobs, cfg, position)
        ok = (cancelled.phase == "open" and row is not None and row["state"] == "intent"
              and row["attemptId"] == attempt and check(b.project_id, b.owner_id, b.quote_id, position))
    except HostedHeld:
        ok = False
    if not ok:
        # The intent stays unknown and holds its slot; nothing was sent.
        timeline.mark("worker", "held", reason="refused")
        return _held("admission_revoked_after_intent", position=position)
    # The paid cutoff is enforced here, at dispatch, after every slower check.
    if cfg.not_after is not None and not clock() + _SEND_MARGIN <= cfg.not_after:
        timeline.mark("worker", "held", reason="refused")
        return _held("paid_window_closed_before_send", position=position)
    timeline.mark("provider", "requested")
    try:
        request_id = provider.submit(prompt, attempt_id=attempt, position=position,
                                     duration_s=q.shots[position - 1].duration_s, **_fixture_model(cfg, q))
    except Exception:
        timeline.mark("provider", "unknown", reason="outcome_unconfirmed")
        return _held("submit_outcome_unknown", position=position)
    del prompt
    observed = clock()
    obs = journal.ServerObservation(b.project_id, b.owner_id, b.quote_id, b.quote_digest, position,
                                    attempt, request_id, observed.isoformat(), "accepted")
    try:
        journal.record_observation(jobs, obs, deadline=clock() + _WINDOW, may_record=_scope_only(cfg),
                                   attest=lambda seen: seen == obs, clock=clock)
    except AttemptHeld:
        pass  # Verify from durable rows only.
    try:
        _, _, _, _, _, row = _position_view(jobs, cfg, position)
    except HostedHeld:
        row = None
    if row is None or row.get("state") != "accepted" or row.get("providerRequestId") != request_id:
        timeline.mark("provider", "unknown", reason="outcome_unconfirmed", provider_request_id=request_id)
        return _held("acceptance_unrecorded", position=position)
    timeline.mark("provider", "accepted", provider_request_id=request_id)
    return {"state": "submitted", "position": position, "submission_authorized": False,
            "automatic_retry_allowed": False}


def _poll(cfg, jobs, sources, container, provider, q, position, row, *, clock):
    b = cfg.binding
    try:
        hosted.provider_binding(jobs, cfg, create=False)
    except HostedHeld as error:
        timeline.mark("worker", "held", reason="configuration")
        return _held(str(error), position=position)
    request_id, attempt = row["providerRequestId"], row["attemptId"]
    try:
        outcome = provider.status(request_id, position=position, **_fixture_model(cfg, q))
    except ProviderHeld as error:
        timeline.mark("worker", "held", reason="worker_hold")
        return _held(str(error), position=position)
    if outcome == "running":
        return {"state": "running", "position": position, "submission_authorized": False,
                "automatic_retry_allowed": False}
    if outcome == "completed":
        try:
            data = provider.fetch(request_id, position=position, duration_s=q.shots[position - 1].duration_s,
                                  **_fixture_model(cfg, q))
            etag, size, digest = archive_shot(container, cfg, position, attempt, data)
            del data
            write_attestation(sources, cfg, position, attempt, request_id, etag, size, digest)
        except (ProviderHeld, HostedHeld) as error:
            timeline.mark("worker", "held", reason="worker_hold")
            return _held(str(error), position=position)
        except Exception:
            timeline.mark("worker", "held", reason="worker_hold")
            return _held("shot_archive_unavailable", position=position)
        timeline.mark("artifact", "verified")
    obs = journal.ServerObservation(b.project_id, b.owner_id, b.quote_id, b.quote_digest, position,
                                    attempt, request_id, clock().isoformat(), outcome)
    try:
        journal.record_observation(jobs, obs, deadline=clock() + _WINDOW, may_record=_scope_only(cfg),
                                   attest=lambda seen: seen == obs, clock=clock)
    except AttemptHeld:
        pass
    _, _, _, _, _, seen = _position_view(jobs, cfg, position)
    if seen is None or seen.get("state") not in ("terminal", "settled") or seen.get("outcome") != outcome:
        timeline.mark("worker", "held", reason="outcome_unconfirmed")
        return _held("terminal_unrecorded", position=position)
    timeline.mark("provider", "completed", provider_request_id=request_id)
    return {"state": "shot_" + outcome, "position": position, "submission_authorized": False,
            "automatic_retry_allowed": False}


# --------------------------------------------------------------------------
# Settlement
# --------------------------------------------------------------------------

def settlement_step(cfg, jobs, evidence, *, clock=utc_now):
    """Settle every terminal original once from exact request and billing evidence."""
    import long_video_settlement as settlement
    q = approved_quote(jobs, cfg)
    b = cfg.binding
    # Synthetic evidence can never settle a Fal-bound quote, nor the reverse.
    # Checked whenever any binding or attempt exists.
    if _position_view(jobs, cfg, 1)[5] is not None or hosted.provider_binding_exists(jobs, cfg):
        hosted.provider_binding(jobs, cfg, create=False)
    settled = released = 0
    blocked = False
    for position in range(1, len(q.shots) + 1):
        _, _, _, _, cancelled, row = _position_view(jobs, cfg, position)
        if row is None and cancelled.bits & (1 << (position - 1)):
            released += 1  # Proved unattempted and already released by cancellation.
            continue
        if row is None and blocked:
            break  # A failed original blocks the plan; no later shot can ever start.
        if row is None or row["state"] in ("intent", "accepted"):
            break
        if row["state"] == "terminal":
            timeline.mark("settlement", "started")
            req, bill = evidence.captures(request_id=row["providerRequestId"],
                                          submitted_intent_at=row["submittedIntentAt"],
                                          duration_s=q.shots[position - 1].duration_s,
                                          outcome=row["outcome"])
            if req is None or bill is None:
                timeline.mark("settlement", "held", reason="outcome_unconfirmed")
                return _held("settlement_evidence_unavailable", position=position, settled=settled)
            try:
                settlement.settle_original(jobs, project=b.project_id, owner=b.owner_id, quote_id=b.quote_id,
                                           position=position, request_capture=req, billing_capture=bill,
                                           deadline=clock() + _WINDOW, clock=clock)
            except settlement.SettlementHeld as error:
                timeline.mark("settlement", "held", reason="outcome_unconfirmed")
                return _held(str(error), position=position, settled=settled)
            timeline.mark("settlement", "settled", provider_request_id=row["providerRequestId"])
        try:
            settlement.read_settlement(jobs, project=b.project_id, owner=b.owner_id,
                                       quote_id=b.quote_id, position=position)
        except settlement.SettlementHeld as error:
            return _held(str(error), position=position, settled=settled)
        settled += 1
        blocked = row.get("outcome") == "failed"
    if settled == len(q.shots):
        state = "all_settled"
    elif settled + released == len(q.shots):
        state = "settled_after_cancellation"
    elif blocked:
        state = "settled_plan_blocked"
    else:
        state = "settled_so_far"
    return {"state": state, "settled": settled, "submission_authorized": False,
            "automatic_retry_allowed": False}


# --------------------------------------------------------------------------
# Assembly and guarded private publication
# --------------------------------------------------------------------------

def _max(env, name, default):
    value = (env or os.environ).get(name, str(default))
    if not value.isdigit() or not 0 < int(value) <= 8 * 1024 ** 3:
        raise HostedHeld("assembly_policy_invalid")
    return int(value)


def assembly_step(cfg, jobs, sources, container, open_guarded_blob, *, env=None, timeout_s=900, owners=None):
    """Assemble only a fully settled, uncancelled plan, and publish it exactly once.

    owners: the table read for owner checks (Release 5.2.2); None means jobs.
    """
    import long_video_cancel as cancellation
    import long_video_settlement as settlement
    from long_video_assembly import AssemblyHeld, assemble
    from long_video_publication_proof import ProofHeld, bind_assembly
    from long_video_publisher import PublicationHeld, publish_once, read_verified
    from long_video_source import SourceHeld, stage_original
    from long_video_hosted import load_candidate

    q = approved_quote(jobs, cfg)
    b = cfg.binding
    max_in = _max(env, "V50_LONG_VIDEO_ASSEMBLY_MAX_INPUT_BYTES", 512 * 1024 * 1024)
    max_out = _max(env, "V50_LONG_VIDEO_EXPORT_MAX_BYTES", 2 * 1024 ** 3)

    owner_rows = _owner_port(cfg, jobs, owners, sources)

    def active_owner(project, owner):
        return (project, owner) == (b.project_id, b.owner_id) and owner_active(owner_rows, project, owner)

    def scope(project, owner, quote_id):
        return (project, owner, quote_id) == (b.project_id, b.owner_id, b.quote_id) and active_owner(project, owner)

    if not active_owner(b.project_id, b.owner_id):
        return _held("owner_required")
    existing = load_candidate(jobs, b.project_id, b.owner_id, b.quote_id, storage_binding=cfg.storage_binding)
    if existing is not None:
        try:
            verified = read_verified(jobs, existing, target=cfg.target, active_owner=active_owner, max_bytes=max_out)
            return {"state": "published", "size_bytes": verified.size_bytes, "sha256": verified.sha256,
                    "submission_authorized": False, "automatic_retry_allowed": False}
        except PublicationHeld:
            # A claim exists without a verified receipt. Never a second final write;
            # the runbook's explicit reconcile/resume is the only way forward.
            timeline.mark("job", "held", reason="outcome_unconfirmed")
            return _held("publication_unconfirmed")
    try:
        cancel_state = cancellation.read_cancellation(jobs, project=b.project_id, owner=b.owner_id,
                                                      quote_id=b.quote_id, may_read=scope)["state"]
    except cancellation.CancellationHeld:
        return _held("cancellation_unverified")
    if cancel_state != "not_cancelled":
        timeline.mark("job", "held", reason="refused")
        return _held("plan_cancelled")
    for position in range(1, len(q.shots) + 1):
        row = _position_view(jobs, cfg, position)[5]
        if row is not None and row.get("outcome") == "failed":
            timeline.mark("job", "held", reason="worker_failed")
            return _held("plan_has_failed_shot", position=position)
    for position in range(1, len(q.shots) + 1):
        try:
            done = settlement.read_settlement(jobs, project=b.project_id, owner=b.owner_id,
                                              quote_id=b.quote_id, position=position)
        except settlement.SettlementHeld:
            return _held("awaiting_settlement", position=position)
    if not done["all_original_shots_settled"]:
        return _held("awaiting_settlement")
    attest = attestation_reader(sources, cfg)
    try:
        with ExitStack() as stack:
            staged, proofs = [], []
            for position in range(1, len(q.shots) + 1):
                _, verified, shot = stack.enter_context(stage_original(
                    jobs, container, project=b.project_id, owner=b.owner_id, quote_id=b.quote_id,
                    position=position, target=cfg.target, active_owner=active_owner,
                    read_attestation=attest, max_bytes=min(max_in, 512 * 1024 * 1024), timeout_s=300))
                staged.append(shot)
                proofs.append(verified)
            with assemble(q, tuple(staged), max_input_bytes=max_in, max_output_bytes=max_out,
                          timeout_s=timeout_s) as assembly:
                candidate = bind_assembly(q, tuple(p.attempt_id for p in proofs), tuple(proofs), assembly,
                                          max_input_bytes=max_in, max_output_bytes=max_out)
                # Durable fence on the parent ETag: a cancel that lands first wins and
                # nothing is published; one that lands later is refused explicitly.
                try:
                    cancellation.fence_publication(jobs, project=b.project_id, owner=b.owner_id,
                                                   quote_id=b.quote_id, may_publish=scope,
                                                   deadline=utc_now() + _WINDOW)
                except cancellation.CancellationHeld as error:
                    try:
                        now_state = cancellation.read_cancellation(
                            jobs, project=b.project_id, owner=b.owner_id, quote_id=b.quote_id,
                            may_read=scope)["state"]
                    except cancellation.CancellationHeld:
                        now_state = "unknown"
                    return _held("plan_cancelled" if now_state != "not_cancelled" else str(error))
                result = publish_once(jobs, container, candidate, assembly, target=cfg.target,
                                      open_guarded_blob=open_guarded_blob, active_owner=active_owner,
                                      max_bytes=max_out, timeout_seconds=600)
    except (SourceHeld, AssemblyHeld, ProofHeld, PublicationHeld, cancellation.CancellationHeld) as error:
        timeline.mark("job", "held", reason="worker_hold")
        return _held(str(error))
    timeline.mark("artifact", "verified")
    timeline.mark("job", "completed")
    return {"state": "published", "size_bytes": result.size_bytes, "sha256": result.sha256,
            "submission_authorized": False,
            "automatic_retry_allowed": False}


# --------------------------------------------------------------------------
# Process entry point
# --------------------------------------------------------------------------

def _line(payload):
    import json
    # Fixed keys and codes only; no prompt, key, URL or provider body ever reaches here.
    safe = {k: payload[k] for k in ("role", "state", "reason", "position", "shots", "settled",
                                    "size_bytes", "sha256", "elapsed_s", "fence_refusals") if k in payload}
    return json.dumps(safe, sort_keys=True)


def _say(payload):
    print(_line(payload), flush=True)


@contextmanager
def _guarded_blob_factory(credential):
    from long_video_publisher import guarded_export_blob

    @contextmanager
    def open_guarded_blob(target, key):
        with guarded_export_blob(target=target, blob_key=key, credential=credential) as blob:
            yield blob
    yield open_guarded_blob


def run(role, *, env=None, clock=utc_now, budget_s=1800, poll_s=15, ports=None, sleep=time.sleep,
        sink=None, say=_say):
    """Bounded loop for one role. `ports` lets the offline harness inject local storage.

    `sink` is the reserved timeline channel opened before output containment
    (see contained_run); `say` writes the heartbeat through the receipt descriptor.
    """
    env = os.environ if env is None else env
    cfg = role_config(role, env)
    if cfg.provider == "synthetic":
        install_synthetic_fence(cfg, env)
    started = last_beat = time.monotonic()
    with ExitStack() as stack:
        # ChatGPT 1bd1ff2 M9: every quote read in this run (admission, journal,
        # settlement, Stop view, assembly) checks the stamp against this role's
        # own fingerprint; there is no skip.
        from long_video_reservations import storage_binding_scope
        stack.enter_context(storage_binding_scope(cfg.storage_binding))
        if ports is None:
            from long_video_hosted import open_container, open_tables
            jobs, sources, credential, owners = stack.enter_context(open_tables(cfg))
            container = stack.enter_context(open_container(cfg, credential)) if role != "settlement" else None
            blob_factory = stack.enter_context(_guarded_blob_factory(credential)) if role == "assembly" else None
        else:
            # Offline harness: (ledger, sources, container, blob) or the same plus an owner table.
            jobs, sources, container, blob_factory, *rest = ports
            if len(rest) > 1 or (cfg.owner_table is not None and not rest):
                raise ValueError("ports")
            owners = rest[0] if rest else jobs
            if cfg.owner_table is not None and (owners is None or owners is jobs or owners is sources):
                raise ValueError("ports")
        if cfg.provider == "fal" and role in ("worker", "settlement"):
            approved_quote(jobs, cfg)  # Bind the model before loading any provider keys.
        if role == "worker":
            from long_video_providers import build_worker_provider
            provider = build_worker_provider(cfg, sources, clock=clock, env=env)
        elif role == "settlement":
            from long_video_providers import build_settlement_evidence
            provider = build_settlement_evidence(cfg, sources, clock=clock, env=env)
        result = {"state": "held", "reason": "not_started"}
        while time.monotonic() - started < budget_s:
            with (timeline.worker_attempt(sink, _SERVICES[role], cfg.binding.quote_id) if sink else nullcontext()):
                timeline.mark("worker", "started")
                try:
                    if role == "worker":
                        result = worker_step(cfg, jobs, sources, container, provider, clock=clock, env=env,
                                             owners=owners)
                    elif role == "settlement":
                        result = settlement_step(cfg, jobs, provider, clock=clock)
                    else:
                        result = assembly_step(cfg, jobs, sources, container, blob_factory, env=env,
                                               owners=owners)
                except HostedHeld as error:
                    result = _held(str(error))
                except Exception:
                    # Fixed code only: SDK and subprocess messages may carry paths or URLs.
                    timeline.mark("worker", "failed", reason="worker_failed")
                    result = _held("step_unavailable")
            if time.monotonic() - last_beat >= 60:
                last_beat = time.monotonic()
                say({"role": role, "state": "heartbeat", "elapsed_s": int(last_beat - started)})
            state = result["state"]
            if state in ("submitted", "shot_completed"):
                continue  # Immediate next step: poll or claim the next shot.
            if state in ("running", "settled_so_far") or (state == "held" and result.get("reason") in (
                    "settlement_evidence_unavailable", "awaiting_settlement")):
                sleep(poll_s)
                continue
            break
        return {**result, "role": role, "fence_refusals": fence_refusals()}


def contained_run(role, *, env=None, ports=None, budget_s=1800, poll_s=15, sleep=time.sleep):
    """The shipped run path: reserve the timeline channel and a receipt descriptor,
    then run inside the 4.6 workers' fail-closed console containment. Nothing else
    reaches stdout/stderr: not SDK logging, warnings, FFmpeg or tracebacks. Timeline
    events leave through the reserved stderr channel; the heartbeat and the one
    result line leave through the receipt descriptor.
    """
    from one_clip_output import ContainmentUnavailable, _emit, _quiet, _receipt_fd
    receipt = _receipt_fd()
    if receipt is None:
        result = {"role": role, **_held("output_containment_unavailable")}
        _say(result)
        return result, None

    def say(payload):
        try:
            os.write(receipt, (_line(payload) + "\n").encode("ascii"))
        except OSError:
            pass

    try:
        with timeline.worker_channel() as channel:
            with _quiet():
                result = run(role, env=env, ports=ports, budget_s=budget_s, poll_s=poll_s, sleep=sleep,
                             sink=channel, say=say)
    except ContainmentUnavailable:
        result = {"role": role, **_held("output_containment_unavailable")}
    except HostedHeld as error:
        result = {"role": role, **_held(str(error))}
    except Exception:
        result = {"role": role, **_held("role_unavailable")}
    line = _line(result)
    _emit(line, receipt)
    return result, line


def main(argv=None):
    parser = argparse.ArgumentParser(description="Release 5.0.1 long-video hosted role")
    parser.add_argument("--role", required=True, choices=("worker", "settlement", "assembly"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--run", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = role_config(args.role)
    except HostedHeld as error:
        _say({"role": args.role, "state": "refused", "reason": str(error)})
        return 2
    if not args.run:
        _say({"role": args.role, "state": "configuration_ok", "reason": cfg.provider or "no_provider"})
        return 0
    try:
        budget = int(os.environ.get("V50_LONG_VIDEO_RUN_BUDGET_S", "1800"))
    except ValueError:
        budget = 0
    if not 0 < budget <= 6 * 3600:
        _say({"role": args.role, "state": "refused", "reason": "run_budget_invalid"})
        return 2
    result, line = contained_run(args.role, budget_s=budget)
    return 0 if result["state"] in ("shots_complete", "all_settled", "settled_after_cancellation",
                                    "settled_plan_blocked", "drained", "published") else 3


if __name__ == "__main__":
    sys.exit(main())
