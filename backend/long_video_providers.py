"""Release 5.0.1 shot-provider and settlement-evidence ports for hosted roles.

Two implementations only, selected by role_config():

* Synthetic -- durable request ledger in the private source table and local
  FFmpeg media. Imports no HTTP client, reads no key and is constructed only
  after the synthetic egress fence is installed.
* Fal       -- the existing fixed Wan 2.6 one-clip REST client and allowlisted
  media download for the worker (render key only), and the existing canonical
  Platform API capture for settlement (billing and request-history keys only).

No port returns or logs a prompt, key, URL or raw provider body.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
from uuid import UUID, uuid4

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError

from long_video_hosted import SYNTHETIC_PARTITION, HostedHeld, RoleConfig


class ProviderHeld(RuntimeError):
    """Fixed reason code. A send that raised this may still have been accepted."""


def _need(ok, code):
    if not ok:
        raise ProviderHeld(code)


def compose_prompt(quote, position):
    """Exact approved brief plus blank line plus shot prompt (acceptance doc, slice 1)."""
    from fal_provider import one_clip_body
    shot = quote.shots[position - 1]
    text = shot.prompt if not quote.shared_brief else quote.shared_brief + "\n\n" + shot.prompt
    try:
        one_clip_body(text, shot.duration_s)
    except ValueError:
        raise ProviderHeld("shot_prompt_exceeds_profile") from None
    return text


def _stamp(when):
    return when.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


# --------------------------------------------------------------------------
# Synthetic
# --------------------------------------------------------------------------

_PALETTE = ("2354aa", "a53430", "11805c", "6d3690", "924617", "1d667a")
# Same per-shot contract as the LV-05 fixtures: one shot has no audio track at
# all, so assembly's silence path is exercised end to end.
_TONES = (330, 440, None, 550, 660, 770)


def synthetic_media(position, duration_s, workdir):
    """Deterministic 1280x720 24 fps H.264 (+AAC tone) clip; colour and tone by position."""
    colour = _PALETTE[(position - 1) % len(_PALETTE)]
    tone = _TONES[(position - 1) % len(_TONES)]
    out = Path(workdir) / f"synthetic-{position:03d}.mp4"
    args = ["/usr/bin/ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=0x{colour}:s=1280x720:r=24:d={duration_s}"]
    if tone is not None:
        args += ["-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration={duration_s}",
                 "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-shortest"]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-profile:v", "high",
             "-g", "48", "-movflags", "+faststart", "-fflags", "+bitexact", "-map_metadata", "-1", str(out)]
    subprocess.run(args, check=True, timeout=120, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env={"PATH": "/usr/bin:/bin", "LC_ALL": "C", "TZ": "UTC"})
    return out.read_bytes()


class SyntheticShotProvider:
    """No network. Requests are durable rows so separate processes agree."""

    kind = "synthetic"

    def __init__(self, sources, *, clock, fail_positions=(), media_dir=None):
        self.sources, self.clock = sources, clock
        self.fail_positions = frozenset(fail_positions)
        self.media_dir = media_dir
        self.sent = 0

    def _row(self, request_id):
        try:
            return self.sources.get_entity(partition_key=SYNTHETIC_PARTITION, row_key=request_id)
        except ResourceNotFoundError:
            raise ProviderHeld("synthetic_request_unknown") from None

    def submit(self, prompt, *, attempt_id, position, duration_s, model_endpoint=None):
        from long_video_plan import MODEL_ENDPOINTS
        _need(model_endpoint is None or model_endpoint in MODEL_ENDPOINTS, "synthetic_model_invalid")
        _need(type(prompt) is str and prompt, "synthetic_prompt_missing")
        request_id = str(uuid4())
        self.sent += 1
        # The ledger stores no prompt, only a count-relevant record of the send.
        self.sources.create_entity({
            "PartitionKey": SYNTHETIC_PARTITION, "RowKey": request_id, "attemptId": attempt_id,
            "position": position, "durationSeconds": duration_s,
            **({"modelEndpoint": model_endpoint, "resolution": "720p"} if model_endpoint else {}),
            "submittedAt": _stamp(self.clock()),
            "outcome": "failed" if position in self.fail_positions else "completed"}, retry_total=0)
        return request_id

    def status(self, request_id, *, position, model_endpoint=None):
        row = self._row(request_id)
        _need(row.get("position") == position and row.get("modelEndpoint") == model_endpoint
              and (model_endpoint is None or row.get("resolution") == "720p"), "synthetic_request_mismatch")
        return row["outcome"]

    def fetch(self, request_id, *, position, duration_s, model_endpoint=None):
        row = self._row(request_id)
        _need(row.get("position") == position and row.get("outcome") == "completed"
              and row.get("modelEndpoint") == model_endpoint
              and (model_endpoint is None or row.get("resolution") == "720p"),
              "synthetic_media_unavailable")
        if self.media_dir:
            return (Path(self.media_dir) / f"fixture-{position:02d}.mp4").read_bytes()
        with tempfile.TemporaryDirectory(prefix="lv-synth-") as tmp:
            return synthetic_media(position, duration_s, tmp)

    def sends(self):
        rows = self.sources.query_entities(f"PartitionKey eq '{SYNTHETIC_PARTITION}'")
        return [dict(r) for r in rows]


class SyntheticSettlementEvidence:
    """Canonical capture envelopes derived from the synthetic ledger, never from Fal."""

    def __init__(self, sources, *, clock):
        self.sources, self.clock = sources, clock

    def captures(self, *, request_id, submitted_intent_at, duration_s, outcome):
        from fal_capture_envelope import CAPTURED_BY
        from fal_provider import ONE_CLIP_MODEL
        from fal_settlement_evidence import canonical_queries, utc
        try:
            row = self.sources.get_entity(partition_key=SYNTHETIC_PARTITION, row_key=request_id)
        except ResourceNotFoundError:
            return None, None  # Missing evidence holds; it is never a zero charge.
        created = utc(submitted_intent_at)
        now = self.clock()
        from long_video_plan import MODEL_ENDPOINTS
        endpoint = row.get("modelEndpoint", ONE_CLIP_MODEL)
        if type(endpoint) is not str or endpoint not in MODEL_ENDPOINTS:
            return None, None
        request_url, billing_url = canonical_queries(request_id, created, endpoint=endpoint)
        # Synthetic timing: the request runs from its intent to this capture.
        start, end = created, max(created, now)
        ok = row.get("outcome") == "completed"
        record = {"request_id": request_id, "endpoint_id": endpoint, "started_at": _stamp(start),
                  "sent_at": _stamp(start), "ended_at": _stamp(end), "status_code": 200 if ok else 500}
        quantity = duration_s if ok else 0
        total = round(quantity * 0.10, 9)
        event = {"request_id": request_id, "endpoint_id": endpoint, "timestamp": _stamp(end),
                 "quantity": quantity, "output_units": quantity, "unit": "seconds", "unit_price": 0.10,
                 "percent_discount": None, "cost_subtotal": total, "cost_discount": 0,
                 "cost_total": total, "cost_estimate_nano_usd": int(round(total * 1e9))}

        def env(kind, url, key, items):
            return {"kind": kind, "captured_by": CAPTURED_BY, "retrieved_at": _stamp(now),
                    "pages": [{"request": url, "response": {key: items, "next_cursor": None,
                                                            "has_more": False}}]}
        return (env("fal_request_record", request_url, "items", [record]),
                env("fal_billing_events", billing_url, "billing_events", [event]))


# --------------------------------------------------------------------------
# Fal (paid path; constructed only with an exact paid permit)
# --------------------------------------------------------------------------

class FalShotProvider:
    """Fixed Wan 2.6 REST profile, render key read from its pinned Vault version."""

    kind = "fal"

    def __init__(self, *, api_key, session=None):
        from fal_provider import FalQueueClient, ONE_CLIP_MODEL
        self.client = FalQueueClient(model_id=ONE_CLIP_MODEL, api_key=api_key, session=session,
                                     timeout=30, one_clip=True)
        self.media_session = session
        self.sent = 0

    def submit(self, prompt, *, attempt_id, position, duration_s):
        from fal_provider import validate_one_clip_submission
        # The attempt ID travels as the request tag, so an accepted request whose
        # acknowledgment was lost can later be found by an operator. Never a retry key.
        self.sent += 1
        try:
            result = self.client.submit(prompt, operation_id=attempt_id, duration_s=duration_s)
            validate_one_clip_submission(result)
        except Exception:
            raise ProviderHeld("provider_submit_outcome_unknown") from None
        return result["request_id"]

    def status(self, request_id, *, position):
        from fal_provider import one_clip_urls
        try:
            status_url, _ = one_clip_urls(request_id)
            body = self.client.status(status_url)
        except Exception:
            raise ProviderHeld("provider_status_unavailable") from None
        _need(body.get("request_id") in (None, request_id), "provider_status_identity_mismatch")
        state = body.get("status")
        if state in ("IN_QUEUE", "IN_PROGRESS"):
            return "running"
        if state == "COMPLETED" and not any(body.get(k) for k in ("error", "error_type", "cancelled")):
            return "completed"
        if state == "COMPLETED":
            return "failed"
        raise ProviderHeld("provider_status_unrecognized")

    def fetch(self, request_id, *, position, duration_s):
        from fal_provider import one_clip_urls
        from one_clip_media import validate_one_clip
        from video_download import download_mp4
        try:
            _, result_url = one_clip_urls(request_id)
            result = self.client.result(result_url)
            video = result.get("video")
            _need(type(video) is dict and video.get("content_type") == "video/mp4"
                  and result.get("request_id") in (None, request_id), "provider_media_missing")
            data = download_mp4(video.get("url"), session=self.media_session, max_bytes=25 * 1024 * 1024,
                                strict_length=True)
            validate_one_clip(data, duration_s=duration_s)
        except ProviderHeld:
            raise
        except Exception:
            raise ProviderHeld("provider_media_unverified") from None
        return data


class FalSettlementEvidence:
    """Exact canonical request-record and billing-event captures, settlement keys only."""

    def __init__(self, *, billing_key, requests_key, session, clock):
        self.billing_key, self.requests_key = billing_key, requests_key
        self.session, self.clock = session, clock

    def captures(self, *, request_id, submitted_intent_at, duration_s, outcome):
        from fal_billing_capture import capture
        from fal_settlement_evidence import canonical_queries, utc
        created = utc(submitted_intent_at)
        request_url, billing_url = canonical_queries(request_id, created)
        deadline = self.clock() + timedelta(seconds=45)
        try:
            req = capture(kind="fal_request_record", base_url=request_url, items_key="items",
                          session=self.session, read_key=self.requests_key, clock=self.clock,
                          deadline=deadline)
            bill = capture(kind="fal_billing_events", base_url=billing_url, items_key="billing_events",
                           session=self.session, read_key=self.billing_key, clock=self.clock,
                           deadline=deadline)
        except Exception:
            return None, None  # Unreadable evidence holds; never a zero charge.
        return req, bill


def _no_retry_session():
    import requests
    from requests.adapters import HTTPAdapter
    session = requests.Session()
    session.trust_env = False
    adapter = HTTPAdapter(max_retries=0)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def build_worker_provider(cfg, sources, *, clock, env=None):
    if not isinstance(cfg, RoleConfig) or cfg.role != "worker":
        raise HostedHeld("worker_provider_scope")
    if cfg.provider == "synthetic":
        media = (env or os.environ).get("V50_LONG_VIDEO_SYNTHETIC_MEDIA_DIR") or None
        return SyntheticShotProvider(sources, clock=clock, media_dir=media)
    from studio_vault_credentials import read_render_key
    return FalShotProvider(api_key=read_render_key(env=env), session=_no_retry_session())


def build_settlement_evidence(cfg, sources, *, clock, env=None):
    if not isinstance(cfg, RoleConfig) or cfg.role != "settlement":
        raise HostedHeld("settlement_evidence_scope")
    if cfg.provider == "synthetic":
        return SyntheticSettlementEvidence(sources, clock=clock)
    from studio_vault_credentials import read_settlement_keys
    billing, requests_key = read_settlement_keys(env=env)
    return FalSettlementEvidence(billing_key=billing, requests_key=requests_key,
                                 session=_no_retry_session(), clock=clock)
