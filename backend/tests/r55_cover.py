"""The real collector, client, writer and ledger against a simulated Fal Platform API (used by the R246 tests).

Fal here answers only for 90 days, pages its lists, and can be told to fail, to forget or to bill late."""
import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

import ledger_evidence_source as les
import ledger_jobs_main as jobs
import test_r184_capacity_ledger as base
from fal_capacity_ledger import ROLE_COLLECT
from ledger_evidence_source import FalEvidenceSource, FalReader
from test_r184_ledger_runners import MemState

T = lambda text: datetime.fromisoformat(text.replace("Z", "+00:00"))          # noqa: E731


class Platform:
    def __init__(self, clock, balance, shapes):
        self.clock, self.balance, self.shapes = clock, balance, shapes
        self.requests, self.bills = {}, {}            # id -> doc; (id, n) -> event
        self.calls, self.broken, self.hidden = [], set(), set()
        self.a_minute, self.times, self.refused, self.latency = None, [], 0, 0.0        # Fal's own limit and speed, off unless asked for

    def request(self, at, *, endpoint=None, rid=None, minutes=2, status=200):
        rid = rid or str(uuid.uuid4())
        self.requests[rid] = dict(request_id=rid, endpoint_id=endpoint or sorted({s["endpoint"] for s in self.shapes.values()})[0], sent=at,
                                  end=at + timedelta(minutes=minutes) if minutes is not None else None, status_code=status)
        return rid

    def bill(self, rid, at, nano=500_000_000, tag=None, seen_from=None):
        self.bills[(rid, len(self.bills))] = dict(request_id=rid, endpoint_id=self.requests[rid]["endpoint_id"] if rid in self.requests else base.ENDPOINT,
                                                  at=at, nano=nano, tag=tag, seen_from=seen_from or at)

    def __call__(self, method, url, headers, body, timeout):
        u = urlsplit(url)
        path, pairs = u.path.removeprefix("/v1/"), parse_qsl(u.query)
        q, now = dict(pairs), self.clock()
        self.calls.append((path, q))
        if self.latency:
            self.clock.step(seconds=self.latency)
        if self.a_minute is not None:                 # every call counts, also a refused one
            self.times = [t for t in self.times if t > now - timedelta(seconds=60)] + [now]
            if len(self.times) > self.a_minute:
                self.refused += 1
                return 429, b"{}"
        if path == "account/billing":
            return self.ok({"username": "synthetic", "credits": {"current_balance": Decimal(self.balance()) / 10**9, "currency": "USD"}})
        if path == "models/pricing":
            return self.ok({"prices": [{"endpoint_id": q["endpoint_id"], "unit_price": Decimal("0.10"), "unit": "seconds", "currency": "USD"}], "next_cursor": None, "has_more": False})
        if path == "models/pricing/estimate":
            items = json.loads(body)["items"]
            each = [Decimal("0.1") * int(i["input"].get("duration", 15)) for i in items]
            return self.ok({"currency": "USD", "status": "complete", "confidence": "exact", "pricing": "account", "cost_total": sum(each),
                            "items": [{"index": n, "endpoint_id": i["endpoint_id"], "status": "complete", "error": None, "cost_total": c} for n, (i, c) in enumerate(zip(items, each))]})
        start, end = T(q["start"]), T(q["end"])
        if now - start > timedelta(days=90):
            return 400, b'{"error": "range"}'
        if path == "models/requests/by-endpoint":
            name, wanted = "req", {v for k, v in pairs if k == "endpoint_id"}
            rows = [dict(request_id=r["request_id"], endpoint_id=r["endpoint_id"], sent_at=les._iso(r["sent"]), started_at=les._iso(r["sent"]),
                         ended_at=les._iso(r["end"]) if r["end"] and r["end"] <= now else None, status_code=r["status_code"] if r["end"] and r["end"] <= now else None)
                    for r in self.requests.values() if start <= r["sent"] < end and r["endpoint_id"] in wanted and r["request_id"] not in self.hidden]
            key = "items"
        else:
            name, key = "bill" if q["source"] == "billed" else "tag", "billing_events"
            rows = [dict(request_id=b["request_id"], endpoint_id=b["endpoint_id"], timestamp=les._iso(b["at"]), quantity=5, unit="seconds", unit_price=Decimal("0.1"),
                         percent_discount=0, cost_estimate_nano_usd=b["nano"], tags={"vr-op": b["tag"]} if b["tag"] and name == "tag" else None)
                    for b in self.bills.values() if start <= b["at"] < end and b["seen_from"] <= now and b["request_id"] not in self.hidden]
        if name in self.broken:
            return 500, b"{}"
        size, page = int(q["limit"]), int(q.get("cursor", 0))
        more = (page + 1) * size < len(rows)
        return self.ok({key: rows[page * size:(page + 1) * size], "next_cursor": str(page + 1) if more else None, "has_more": more})

    @staticmethod
    def ok(doc):
        import re
        text = json.dumps(doc, default=lambda d: "__NUM__%s__" % d)
        return 200, re.sub(r'"__NUM__(.*?)__"', r"\1", text).encode()


class Collector:
    """One scheduled run after another of the real job. ``mode``: LEDGER_COVERAGE."""

    def __init__(self, platform, client, clock, patch, *, mode="only", real_time=False):
        patch.setattr(les, "account_fingerprint", lambda username: base.ACCOUNT)
        self.reader = FalReader(platform, lambda: ("kid:billing-secret", "kid:requests-secret"), budget_seconds=60 if real_time else 600,
                                **(dict(clock=lambda: clock().timestamp(), sleep=lambda s: clock.step(seconds=s)) if real_time else dict(sleep=lambda s: None)))
        self.source = FalEvidenceSource(self.reader, account=base.ACCOUNT, environment=base.ENV, shapes=platform.shapes, clock=clock)
        self.client, self.clock, self.mode, self.state = client, clock, mode, MemState()

    def __call__(self, *, ok=True):
        out = io.StringIO()
        code = jobs.collector_main(env={"LEDGER_PROTOCOL": "3", **({"LEDGER_COVERAGE": self.mode} if self.mode else {})}, connect=lambda e: self.client(ROLE_COLLECT),
                                   source=self.source, state=self.state, clock=lambda: self.clock().timestamp(), out=out)
        report = json.loads(out.getvalue())
        assert not ok or code == 0, report
        return report
