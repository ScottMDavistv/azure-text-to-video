"""Release 5.3 synthetic world: the whole Build Video path in one process, with nothing real behind it.

Real code: the API (main.app), the ledger writer service and client, the lane worker, settlement and adopter
entry points, media checks and ffmpeg assembly. Stand-ins: tables and Blob in memory, Fal as a small simulator,
the collector's evidence (published through the real ledger as the collector identity), and signed test tokens.

It opens no network connection and holds no credential. Used by the acceptance tests and by the R91 demo
(tools/demo); never part of any image (images copy no test code).
"""
import functools
import importlib
import io
import json
import os
import tempfile
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID

from fastapi import HTTPException
from fastapi.testclient import TestClient

import ledger_adopter_main as lam
import ledger_jobs_main as jobs
import ledger_settlement
import ledger_studio as st
import ledger_worker_main as lwm
import long_video_hosted as hosted
import long_video_routes as routes
import test_long_video_hosted as api_world
import test_r184_capacity_ledger as base
import test_r184_ledger_writer_service as ws
import test_r184_protocol_v3 as v3
from fal_capacity_ledger import (ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, ROLE_SETTLE,
                                 canonical_locators, spec_digest)
from hosted_lv_fakes import MemContainer, MemTable
from ledger_client import LedgerClient
from ledger_evidence_source import FalEvidenceSource
from ledger_payload_rows import PayloadRows
from ledger_worker_main import TablePayloadSource
from ledger_writer_service import create_app
from long_video_plan import FAL_HAPPYWAN_ENDPOINT, FAL_HAPPYWAN_REFERENCE_ENDPOINT, HAPPYWAN, QuoteLimits
from long_video_providers import synthetic_media
from project_access import Actor
from test_r184_adopter_main import _env as adopter_env
from test_r184_ledger_client import asgi_transport
from test_r184_ledger_studio import Rows
from test_r522_ledger_split import JOBS, LEDGER, _split_tables

PROJECT, OWNER, OTHER = api_world.PROJECT, api_world.OWNER, api_world.OTHER
OWNER_H, OTHER_H = api_world.OWNER_H, api_world.OTHER_H
LONG = ROLE_DISPATCH["long-video"]
ADOPT_OID = str(uuid.UUID(int=15))
FAL_KEY = "r:synthetic-not-a-key"                       # its ID "r" is the fingerprint the activation attested
ENDPOINTS = sorted([FAL_HAPPYWAN_ENDPOINT, FAL_HAPPYWAN_REFERENCE_ENDPOINT, base.ENDPOINT])
ORIGIN = "https://studio.example"
FINISHING_ENV = {"STUDIO_FINISHING_DAILY_MICRO": "3000000", "STUDIO_FINISHING_VERSION_MICRO": "1000000", "STUDIO_FINISHING_HELD_BACK_MICRO": "200000",
                 "STUDIO_FINISHING_RUN_MICRO": "100000", "STUDIO_FINISHING_PREVIEW_MICRO": "250000", "STUDIO_FINISHING_STORAGE_BYTES": str(50 * 1024**3)}
# the one approved table of the versions, as an install names it (R220, review V12a)
VERSIONS_TABLE = {"STUDIO_VERSIONS_TABLE_ACCOUNT": "synthetic", "STUDIO_VERSIONS_TABLE": "FilmVersions",
                  "STUDIO_VERSIONS_TABLE_ID": "/subscriptions/00000000-0000-4000-8000-0000000000aa/resourceGroups/rg-synthetic/providers/Microsoft.Storage/storageAccounts/synthetic/tableServices/default/tables/FilmVersions"}
REFERENCE_KEY = "5a" * 32                       # synthetic: signs only the addresses of these tests
CLOUD_SETTINGS = ("FAL_KEY", "FAL_API_KEY", "FAL_BILLING_KEY", "FAL_REQUESTS_KEY", "AZURE_CLIENT_SECRET",
                  "AZURE_FEDERATED_TOKEN_FILE", "IDENTITY_ENDPOINT", "MSI_ENDPOINT", "AZURE_STORAGE_CONNECTION_STRING",
                  "AZURE_STORAGE_KEY", "LEDGER_WRITER_URL", "R184_FINAL_RECEIPTS")


class RefusedEnvironment(RuntimeError):
    """A cloud or provider setting is present: the synthetic world does not start beside it."""


def refuse_cloud_environment(env):
    found = sorted(k for k in CLOUD_SETTINGS if env.get(k))
    if found:
        raise RefusedEnvironment("refusing to start: cloud or provider settings are present: " + ", ".join(found))


@functools.lru_cache(maxsize=64)
def _clip(position, seconds):
    with tempfile.TemporaryDirectory() as work:
        return synthetic_media(position, seconds, work)


class SyntheticFal:
    """Fal as this system sees it: a submit answer, a status, a result, the request list and the bill."""

    def __init__(self, clock, clips, *, seconds=90, price_nano=50_000_000):
        self.clock, self.clips, self.seconds, self.price = clock, clips, seconds, price_nano
        self.requests, self.posts = {}, 0
        self.lose_reply = set()          # POST numbers whose answer never arrives (the request exists)
        self.never_arrive = set()        # POST numbers lost before Fal: no record will ever exist
        self.fail = set()                # shots (1-based order of arrival) that Fal reports as failed
        self.hide_locators = False
        self.refusal_body = b'{"detail": "User is locked."}'       # as Fal documents its errors
        self.refuse = {}                 # POST number -> the HTTP status Fal refuses it with (no request exists)

    def post(self, url, headers, body, deadline):
        self.posts += 1
        n = self.posts
        if n in self.never_arrive:
            raise ConnectionResetError("synthetic: lost before Fal")
        rid, endpoint = str(uuid.uuid4()), url[len("https://queue.fal.run/"):]
        if n in self.refuse:
            return self.refuse[n], self.refusal_body, "/" + endpoint
        tag = {k.lower(): v for k, v in headers.items()}["x-fal-tags"].removeprefix("vr-op=")      # as the collector does
        self.requests[rid] = {"n": len(self.requests) + 1, "endpoint": endpoint, "body": json.loads(body),
                              "tag": tag, "at": self.clock()}
        if n in self.lose_reply:
            raise ConnectionResetError("synthetic: the answer was lost")
        s, r = canonical_locators(endpoint, rid)
        return 200, json.dumps({"request_id": rid, "status_url": s, "response_url": r}).encode(), "/" + endpoint

    def ended(self, rid):
        r = self.requests[rid]
        end = r["at"] + timedelta(seconds=self.seconds)
        return end if end <= self.clock() else None

    def ok(self, rid):
        return self.requests[rid]["n"] not in self.fail

    def cost(self, rid):
        return int(self.requests[rid]["body"]["duration"]) * self.price if self.ok(rid) else 0

    # the adopter's read-only port
    def status(self, url, rid):
        if self.ended(rid) is None:
            return "running"
        return "completed" if self.ok(rid) else "failed"

    def media(self, url, rid):
        r = self.requests[rid]                              # a later plan's shots get clips of their own
        return self.clips[r["n"] - 1] if r["n"] <= len(self.clips) else _clip(r["n"], int(r["body"]["duration"]))


class World(v3.V3World):
    """5.4: the approved key policy names every endpoint a plan here may use."""

    def scope_doc(self, **over):
        doc = super().scope_doc(**over)
        doc["approvedRender"] = {**doc["approvedRender"], "endpoints": ENDPOINTS}
        return doc


class SyntheticStudio:
    """``patch`` is a pytest MonkeyPatch: everything replaced here is put back by its undo()."""

    def __init__(self, root, patch, *, shots=12, seconds=10, balance_usd=40, real_now=None, **fal):
        refuse_cloud_environment(os.environ)
        self.patch, self.root = patch, Path(root)
        self.shots, self.seconds = shots, seconds
        clips = [_clip(i, seconds) for i in range(1, shots + 1)]
        self._ledger(balance_usd, real_now or datetime.now(timezone.utc))
        self.fal = SyntheticFal(self.clock, clips, **fal)
        self.rows, self.told, self.balance_nano = Rows(), set(), balance_usd * base.USD
        self.faults = {}                 # role -> transport wrapper, for contention and lost answers
        self.source = FalEvidenceSource(None, account=base.ACCOUNT, environment=base.ENV, shapes=self.shapes)
        self._api()
        # settlement's in-run wait for a collector tick is real time; here the next scheduled run asks again
        patch.setattr(ledger_settlement, "RELEASE_WAIT_SECONDS", 0.2)
        patch.setattr(ledger_settlement, "RELEASE_RETRY_SECONDS", 0.02)
        self.log = []

    # ---------------------------------------------------------------- the ledger and its writer
    def _ledger(self, balance, now):
        w = self.w = World(balance_usd=balance)
        self.clock = w.clock
        shapes = self.shapes = {**st.pilot_shapes(), **st.happywan_shapes(ORIGIN)}
        w.ledger.shapes = shapes
        self.price = "0.10"

        def observe(balance_usd=None, **_):
            usd = self.balance_nano if hasattr(self, "balance_nano") else int(balance * base.USD)
            prices = {n: {"unit": "second", "unitPrice": self.price, "specDigest": spec_digest(s),
                          "estimateNano": int(0.05 * s["units"] * base.USD)} for n, s in shapes.items()}
            return w.publish(w.obs_row(str(usd), json.dumps(prices)))
        w.observe = observe
        w.ledger.owner_oids = frozenset({ws.OWNER_OID, base.OWNER})
        # the world was set up on its own clock; the signed tokens are checked against the same clock
        outer = self

        class SyntheticTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return outer.clock().astimezone(tz) if tz else outer.clock().replace(tzinfo=None)
        self.time = SyntheticTime
        import jwt.api_jwt
        self.patch.setattr(jwt.api_jwt, "datetime", SyntheticTime)
        self.patch.setattr(routes, "datetime", SyntheticTime)
        jwks = MagicMock()
        jwks.get_signing_key_from_jwt.return_value = MagicMock(key=ws.KEY.public_key())
        cfg = ws.WC(tenant=ws.TENANT, audience=ws.AUDIENCE, studio_client_id=ws.STUDIO, owner_oids=[ws.OWNER_OID],
                    role_oids={ROLE_API: [ws.API_OID], ROLE_SETTLE: [ws.SETTLE_OID], ROLE_COLLECT: [ws.COLLECT_OID],
                               LONG: [ws.LONG_OID], ROLE_DISPATCH["one-clip"]: [ws.ONECLIP_OID],
                               ROLE_ADOPT_LONG: [ADOPT_OID]})
        self.writer = TestClient(create_app(w.ledger, cfg, jwks), headers=ws.ledger_hdr(w))

    def client(self, role):
        oid = ADOPT_OID if role == ROLE_ADOPT_LONG else None
        transport = asgi_transport(self.writer)
        wrap = self.faults.get(role)
        return LedgerClient("http://writer", account=self.w.ledger.account, environment=self.w.ledger.env,
                            token=lambda: ws.hdr(role, oid=oid, iat=self._iat())["Authorization"][7:],
                            transport=wrap(transport) if wrap else transport)

    def _iat(self):
        return int(self.clock().timestamp())

    def owner_token(self):
        """What the owner's Microsoft sign-in returns: single use, short-lived, for the ledger only."""
        return ws.token(None, oid=ws.OWNER_OID, scp="Ledger.Owner", iat=self._iat())

    # ---------------------------------------------------------------- the API
    def _api(self):
        p = self.patch
        for k in [k for k in os.environ if k.startswith(("ENABLE_V5", "V50_", "STUDIO_HOSTED_FAL", "FAL_"))]:
            p.delenv(k)
        for k, v in {**api_world.API_ENV, "ENABLE_V50_LONG_VIDEO_EXPORT": "true", "ENABLE_V51_LONG_VIDEO_MODEL_QUOTES": "true",
                     "AZURE_STORAGE_ACCOUNT": api_world.ACCOUNT, "V50_LONG_VIDEO_CONTAINER": api_world.CONTAINER,
                     "V50_LONG_VIDEO_EXPORT_MAX_BYTES": "419430400", "AZURE_CLIENT_ID": str(UUID(int=0x9100)),
                     "V50_LONG_VIDEO_MAX_TOTAL_SECONDS": "300", "V50_LONG_VIDEO_MAX_SHOTS": "24",
                     "V50_LONG_VIDEO_MAX_CENTS": "3000", "AZURE_JOBS_TABLE": JOBS, routes.LEDGER_TABLE_ENV: LEDGER,
                     "R184_LONG_VIDEO_MODE": "1", "R184_LEDGER_SETUP": "1", "STUDIO_PUBLIC_ORIGIN": ORIGIN, "STUDIO_REFERENCE_KEY": REFERENCE_KEY,
                     "STUDIO_REFERENCE_CONTAINER": "https://synthetic.blob.core.windows.net/references"}.items():
            p.setenv(k, v)
        import film_version_routes
        import film_versions
        self.versions = MemTable()
        for k, v in FINISHING_ENV.items():
            p.setenv(k, v)
        p.setenv("STUDIO_FINISHING_PRICES_READ", self.clock().date().isoformat())
        for k, v in VERSIONS_TABLE.items():                     # 5.5: an empty table is the proof that no content check was ever used
            p.setenv(k, v)
        # every install begins with a Stop of the voice services, which writes the project's budget row. The saved clips (R220, review
        # V12) take that row as the proof that this is the right table
        store = film_versions.Store(self.versions)
        store.stop(PROJECT)
        store.start(PROJECT)
        p.setattr(film_version_routes, "_versions_table", lambda: self.versions)
        store = api_world.World(self.root, p)
        self.container = store.container
        self.images = MemContainer("https://synthetic.blob.core.windows.net/references", self.root / "references")
        p.setattr(routes, "_reference_container", lambda: nullcontext(self.images))
        self.owners, self.quotes = _split_tables(store.jobs)
        self.people = {OWNER: ws.OWNER_OID, OTHER: str(UUID(int=0x77))}      # who they are at Microsoft
        self.bearers = {OWNER_H["Authorization"]: OWNER, OTHER_H["Authorization"]: OTHER}

        def actor(_table, authorization):
            who = self.bearers.get(authorization)
            if who is None:
                raise HTTPException(401)
            return Actor(who, True, entra_tenant_id=ws.TENANT, entra_object_id=self.people.get(who))
        p.setattr(routes, "verified_actor", actor)
        p.setattr(routes, "JOBS_TABLE", JOBS)
        p.setattr(routes, "_reservation_table",
                  lambda ledger_name=None: nullcontext(self.quotes if ledger_name == LEDGER else self.owners))
        p.setattr(routes, "get_jobs_table_client", lambda: self.owners)
        p.setattr(routes, "_r184_deps", lambda: (self.client(ROLE_API), PayloadRows(self.rows, clock=self.clock)))
        p.setattr(routes, "_setup_client", lambda: self.client(ROLE_API))
        p.setattr(hosted, "open_export_container", lambda target, env=None: nullcontext(self.container))
        import main
        self.main = importlib.reload(main)
        self.api = TestClient(self.main.app)

    def new_session(self):
        """A new browser on the same servers: it knows nothing but who the owner is."""
        return TestClient(self.main.app)

    # ---------------------------------------------------------------- the four scheduled jobs
    def _job(self, name, code, out):
        text = out.getvalue().strip().splitlines()
        report = json.loads(text[-1]) if text else {}
        self.log.append((name, code, report))
        return code, report

    def lane(self):
        env = {"LEDGER_LANE": "long-video", "STUDIO_FAL_RENDER_SECRET_VERSION": "v1",
               "LEDGER_DEPLOYMENT_IMAGE_DIGEST": v3.DEPLOY["imageDigest"],
               "LEDGER_DEPLOYMENT_REVISION": v3.DEPLOY["revision"], "AZURE_CLIENT_ID": v3.DEPLOY["clientId"]}
        out = io.StringIO()
        code = lwm.main(env=env, connect=lambda e: self.client(LONG), source=TablePayloadSource(self.rows, "long-video", lambda: nullcontext(self.images), self.clock, ORIGIN),
                        read_fal_key=lambda: FAL_KEY, post=self.fal.post, out=out)
        return self._job("lane", code, out)

    def settlement(self):
        out = io.StringIO()
        code = jobs.settlement_main(env={"LEDGER_PROTOCOL": "3"}, connect=lambda e: self.client(ROLE_SETTLE), out=out)
        return self._job("settlement", code, out)

    def adopter(self):
        limits, out = QuoteLimits.from_env(os.environ), io.StringIO()
        from one_clip_media import validate_one_clip
        deps = {"fal": self.fal, "container": self.container, "validate": validate_one_clip,
                "load": lambda qid: lam.load_quote(self.quotes, qid, limits)}
        code = lam.main([], env=adopter_env(), connect=lambda e: self.client(ROLE_ADOPT_LONG), deps=deps, out=out)
        return self._job("adopter", code, out)

    def collector(self, *, requests_read=True):
        """One collector run's evidence, from what the synthetic Fal shows now."""
        w = self.w
        w.clock.step(seconds=1)
        w.ledger.collector_claim(w.collector, expected=w.claim)
        ended = [r for r in self.fal.requests if self.fal.ended(r) is not None]
        for rid in ended:
            if (rid, "bill") not in self.told and self.fal.cost(rid):
                self.balance_nano -= self.fal.cost(rid)
        w.observe()
        for rid, r in self.fal.requests.items():
            token = r["tag"]
            rows = []
            if rid in ended and rid not in self.told:
                rows += [{"kind": "tag", "key": f"{token}:{rid}", "token": token, "request_id": rid,
                          "accountFp": base.ACCOUNT, "env": base.ENV, "endpoint_id": r["endpoint"], "readComplete": True,
                          "timestamp": r["at"].isoformat()},
                         {"kind": "reqterm", "key": f"t-{rid}", "request_id": rid, "accountFp": base.ACCOUNT,
                          "env": base.ENV, "endpoint_id": r["endpoint"], "ended_at": self.fal.ended(rid).isoformat(),
                          "status_code": 200 if self.fal.ok(rid) else 500, "readComplete": True}]
                self.told.add(rid)
                if self.fal.cost(rid):
                    rows.append({"kind": "bill", "key": f"{rid}:r1", "request_id": rid, "accountFp": base.ACCOUNT,
                                 "env": base.ENV, "endpoint_id": r["endpoint"], "cost_estimate_nano_usd": self.fal.cost(rid)})
                    self.told.add((rid, "bill"))
            if rows:
                w.publish(*rows)
        ids = sorted(self.fal.requests)
        w.recon(ids if requests_read else (), [r for r in ids if (r, "bill") in self.told],
                status="read" if requests_read else "unread")
        # the real collector's look-back: 8 hours, 30 days every 60th run, or as far as the ledger asks
        self.source.tag_floor = (w.ledger.read_tag_floor(w.collector) or {}).get("from")
        window = self.source._tag_window(w.clock(), w.gen)
        w.publish({"kind": "tick", "key": f"d-{w.epoch}-g{w.gen}", "epoch": w.epoch, "gen": w.gen, "tagsRead": True,
                   "tagWindowStart": (w.clock() - window).isoformat(), "tagWindowEnd": w.clock().isoformat(),
                   "accountFp": base.ACCOUNT, "env": base.ENV})

    def minutes(self, n, *, lane=True):
        """Real schedules: the collector every minute; the lane, settlement and adopter every five."""
        for _ in range(n):
            self.w.clock.step(seconds=59)
            self.collector()
            self.elapsed = getattr(self, "elapsed", 0) + 1
            if self.elapsed % 5 == 0:
                if lane:
                    self.lane()
                self.adopter()
                self.settlement()

    def quiet(self, hours):
        """Time passes with the collector running about every half hour (enough for the 24-hour rule)."""
        for _ in range(int(hours * 2)):
            self.w.clock.step(minutes=29, seconds=59)
            self.collector()

    def resume(self):
        """The administrator's Resume, with the attestations the jobs make."""
        act = self.w.ledger._activation(self.w.acct())
        self.w.resume(effective=json.loads(act["effective"]))

    # ---------------------------------------------------------------- the owner
    def url(self, tail):
        return f"/projects/{PROJECT}/long-video/{tail}"

    def image(self, raw, session=None, headers=None, kind="image/png"):
        return (session or self.api).post(self.url("images"), content=raw, headers={**(headers or OWNER_H), "Content-Type": kind})

    def quote(self, session=None, *, shots=None, model=HAPPYWAN, brief="synthetic brief", rows=None, **extra):
        """``rows``: the shots exactly as Studio sends them; otherwise ``shots`` equal ones."""
        body = {"model_id": model, "shared_brief": brief, "concurrency": 1, **extra,
                "shots": rows or [{"prompt": f"synthetic shot {i + 1}", "duration_s": self.seconds} for i in range(shots or self.shots)]}
        got = (session or self.api).post(self.url("quotes"), json=body, headers=OWNER_H)
        assert got.status_code == 201, got.text
        return got.json()

    def redo(self, base_id, prompts, session=None, headers=None, silent=True, **extra):
        """5.3: a quote that makes only the shots in ``prompts`` ({position: prompt}) again."""
        body = {"replacements": [{"position": p, "prompt": t} for p, t in prompts.items()], "silent": silent, **extra}
        return (session or self.api).post(self.url(f"quotes/{base_id}/redo"), json=body, headers=headers or OWNER_H)

    def preview(self, q, session=None):
        return (session or self.api).post(self.url(f"quotes/{q['quote_id']}/ledger-preview"), headers=OWNER_H)

    def build(self, q, hold, session=None, *, token=None, **over):
        """Build Video: the one authorization, sent once."""
        body = {"quote_digest": q["quote_digest"], "confirm": hold["confirm"], "cutoff": hold["cutoff"], **over}
        return (session or self.api).post(self.url(f"quotes/{q['quote_id']}/approve"), json=body,
                                          headers={**OWNER_H, "X-Ledger-Owner-Token": token or self.owner_token()})

    def status(self, quote_id, session=None, headers=None):
        return (session or self.api).get(self.url(f"quotes/{quote_id}/build"), headers=headers or OWNER_H)

    def builds(self, session=None, headers=None):
        return (session or self.api).get(self.url("builds"), headers=headers or OWNER_H)

    def play(self, quote_id, session=None, headers=None):
        return (session or self.api).get(self.url(f"quotes/{quote_id}/export"), headers=headers or OWNER_H)

    def money(self):
        a = self.w.acct()
        return int(a["postedNano"]), int(a["exposureNano"])


__all__ = ["SyntheticStudio", "SyntheticFal", "RefusedEnvironment", "refuse_cloud_environment", "PROJECT", "OWNER_H",
           "OTHER_H", "LONG"]
