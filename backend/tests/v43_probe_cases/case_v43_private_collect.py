import hashlib
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest

from v43_private_collect import Connection, Layer, Response, collect_private_paths
from v43_private_paths import REQUIRED, denial_evidence
from v43_restore_gate import RestoreHeld

UTC = timezone.utc
START = datetime(2026, 12, 6, 14, 59, tzinfo=UTC)
API = "staged-api-principal"
REGISTRY_DATA = "isolatedv43.eastus.data.azurecr.io"
LAYER = b"synthetic fixture layer bytes"
LAYER_SHA = "sha256:" + hashlib.sha256(LAYER).hexdigest()
MANIFEST = json.dumps({"layers": [{"digest": LAYER_SHA, "size": len(LAYER)}]},
                      separators=(",", ":")).encode()
IMAGE = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()


def packet():
    rows = []
    for dep, workload, operation, path in sorted(REQUIRED):
        suffix = {"blob": "blob.core.windows.net", "table": "table.core.windows.net",
                  "queue": "queue.core.windows.net", "vault": "vault.azure.net",
                  "acr": "azurecr.io"}[dep]
        ip = dict(blob="10.40.4.8", table="10.40.4.5", queue="10.40.4.9",
                  vault="10.40.4.4", acr="10.40.4.7")[dep]
        wrong = API if dep == "vault" else "unprivileged"
        pid = wrong if path == "wrong-identity" else workload + "-principal"
        row = dict(dependency=dep, workload=workload, operation=operation, path=path,
                   host=f"isolatedv43.{suffix}", endpointIp=ip, principalId=pid,
                   sourceId="named-outside" if path == "outside" else "named-private",
                   fixtureId=f"r4w-fixture-{dep}")
        if path != "inside":
            row["denyCode"], row["denyReasonCode"] = denial_evidence(dep, path)
        if dep == "vault":
            row["versionId"] = "dummy-version"
        if dep == "acr":
            row["imageDigest"] = IMAGE
            if path == "inside":
                row.update(authorizationMode="rbac-abac", sampleLayerDigest=LAYER_SHA,
                           dataEndpoints={REGISTRY_DATA: "10.40.4.6"})
        rows.append(row)
    return dict(operations=rows, stagedAtUtc=START.isoformat().replace("+00:00", "Z"),
                stopForwardAtUtc=(START + timedelta(minutes=10)).isoformat().replace("+00:00", "Z"))


class Harness:
    def __init__(self, mutator=None):
        self.time = START + timedelta(seconds=1)
        self.requests = []
        self.mutator = mutator or (lambda op, result: result)

    def clock(self):
        self.time += timedelta(milliseconds=100)
        return self.time

    def observe(self, op):
        self.requests.append(op.key)
        dep, workload, action, path = op.key
        outside, good = path == "outside", path == "inside"
        ip = "8.8.8.8" if outside else op.private_ip
        code, reason = (None, None) if good else denial_evidence(dep, path)
        model = Response(op.host, op.fixture_id, op.principal_id, op.source_id,
                         Connection(ip, ip), 200 if good else 403, code, reason,
                         requested_digest=op.image_digest, requested_version=op.version_id)
        if dep == "vault" and good:
            model = replace(model, actual_version=op.version_id)
        if dep == "acr" and good:
            model = replace(model, manifest=MANIFEST,
                            layer=Layer(REGISTRY_DATA, Connection("10.40.4.6", "10.40.4.6"),
                                        self.time, self.time, LAYER))
        return self.mutator(op, model)

    def run(self, plan=None, *, digest=None):
        raw = json.dumps(plan or packet(), separators=(",", ":")).encode()
        return collect_private_paths(raw, approved_sha256=digest or hashlib.sha256(raw).hexdigest(),
                                     api_principal_id=API, observe=self.observe, clock=self.clock, read_registry_authorization=lambda _: ("rbac-abac", True))


class EvidenceTests(unittest.TestCase):
    def test_all_36_observed_once_and_accepted_by_unchanged_reducer(self):
        h = Harness()
        raw, rec = h.run()
        rows = json.loads(raw)["operations"]
        self.assertEqual(set(h.requests), REQUIRED)
        self.assertEqual(len(h.requests), 36)
        self.assertEqual(len(rows), 36)
        self.assertFalse(rec["cutoverAuthorized"])
        self.assertEqual(rec["evidenceSha256"], hashlib.sha256(raw).hexdigest())
        self.assertNotIn(LAYER, raw)
        self.assertNotIn(b'"manifest":', raw)
        y = h.requests
        self.assertLess(y.index(("blob", "worker", "write", "inside")), y.index(("blob", "api", "read", "inside")))
        self.assertLess(y.index(("queue", "api", "send", "inside")), y.index(("queue", "worker", "receive", "inside")))

    def test_401_contract_is_exact_and_reaches_final_verifier(self):
        plan = packet()
        key = ("acr", "api", "pull-pinned-image", "wrong-identity")
        def row():
            return next(r for r in plan["operations"] if tuple(r[k] for k in
                        ("dependency", "workload", "operation", "path")) == key)

        def scoped(op, result):
            if op.key != key:
                return result
            return replace(result, status=401, service_code="UNAUTHORIZED")

        with self.assertRaisesRegex(RestoreHeld, "specific service reason"):
            Harness(scoped).run(plan)
        row()["denyCode"] = "UNAUTHORIZED"
        raw, cert = Harness(scoped).run(plan)
        self.assertFalse(cert["cutoverAuthorized"])
        results = json.loads(raw)["operations"]
        self.assertEqual(sum(r["status"] == 401 and r.get("code") == "UNAUTHORIZED" for r in results), 1)
        with self.assertRaisesRegex(RestoreHeld, "specific service reason"):
            Harness().run(plan)
        with self.assertRaisesRegex(RestoreHeld, "specific service reason"):
            Harness(lambda op, r: replace(scoped(op, r), service_reason="invalid_token")
                    if op.key == key else r).run(plan)
        row()["denyReasonCode"] = "not-a-known-proof"
        h = Harness(scoped)
        with self.assertRaisesRegex(RestoreHeld, "exact expected service response"):
            h.run(plan)
        self.assertEqual(h.requests, [])

    def test_rejects_unapproved_bytes_before_any_observation(self):
        h = Harness()
        with self.assertRaisesRegex(RestoreHeld, "not pinned"):
            h.run(digest="0" * 64)
        self.assertEqual(h.requests, [])

    def test_rejects_bad_plan_before_any_observation(self):
        def row(p, key):
            return next(x for x in p["operations"] if tuple(x[k] for k in
                        ("dependency", "workload", "operation", "path")) == key)

        mutations = [
            lambda p: p["operations"].pop(),
            lambda p: p["operations"].__setitem__(0, p["operations"][1]),
            lambda p: row(p, ("blob", "api", "read", "inside")).update(host="evil.example"),
            lambda p: row(p, ("blob", "api", "read", "inside")).update(endpointIp="8.8.8.8"),
            lambda p: row(p, ("blob", "api", "read", "outside")).update(sourceId="named-private"),
            lambda p: row(p, ("blob", "api", "read", "outside")).update(principalId="wrong"),
            lambda p: row(p, ("table", "api", "read", "wrong-identity")).update(principalId="api-principal"),
            lambda p: row(p, ("vault", "probe", "get-test-secret", "wrong-identity")).update(principalId="someone-else"),
            lambda p: row(p, ("vault", "probe", "get-test-secret", "outside")).update(versionId="other"),
            lambda p: row(p, ("acr", "worker", "pull-pinned-image", "outside")).update(imageDigest="sha256:"+"1"*64),
            lambda p: row(p, ("acr", "worker", "pull-pinned-image", "inside"))["dataEndpoints"].update({"isolatedv43.westus.data.azurecr.io": "10.40.4.16"}),
            lambda p: row(p, ("queue", "worker", "receive", "wrong-identity")).update(denyReasonCode="some-403"),
        ]
        for tweak in mutations:
            with self.subTest(tweak=tweak):
                p, h = packet(), Harness()
                tweak(p)
                with self.assertRaises(RestoreHeld):
                    h.run(p)
                self.assertFalse(h.requests)

    def test_rejects_unverified_result_without_retries(self):
        cases = {
            ("blob", "worker", "write", "inside"): [
                lambda r: replace(r, principal_id="wrong"),
                lambda r: replace(r, fixture_id="another"),
                lambda r: replace(r, host="another.blob.core.windows.net"),
                lambda r: replace(r, source_id="named-outside"),
                lambda r: replace(r, connection=Connection(r.connection.resolved_ip, "8.8.8.8")),
                lambda r: replace(r, status=503),
            ],
            ("table", "worker", "read", "outside"): [
                lambda r: replace(r, status=401),
                lambda r: replace(r, service_reason="operation_permission_denied"),
                lambda r: replace(r, status=200),
                lambda r: replace(r, connection=Connection("10.40.4.5", "10.40.4.5")),
                lambda r: replace(r, connection=Connection("224.0.0.1", "224.0.0.1")),
            ],
            ("vault", "probe", "get-test-secret", "inside"): [
                lambda r: replace(r, actual_version="unapproved"),
            ],
            ("acr", "api", "pull-pinned-image", "outside"): [
                lambda r: replace(r, requested_digest=None),
            ],
            ("acr", "worker", "pull-pinned-image", "inside"): [
                lambda r: replace(r, manifest=b"wrong"),
                lambda r: replace(r, layer=None),
                lambda r: replace(r, layer=replace(r.layer, contents=b"")),
                lambda r: replace(r, layer=replace(r.layer, contents=LAYER[:-1]+b"z")),
                lambda r: replace(r, layer=replace(r.layer, host="other.eastus.data.azurecr.io")),
            ],
        }
        for key, tweaks in cases.items():
            for tweak in tweaks:
                with self.subTest(key=key, tweak=tweak):
                    h = Harness(lambda op, r: tweak(r) if op.key == key else r)
                    with self.assertRaises(RestoreHeld):
                        h.run()
                    self.assertEqual(h.requests.count(key), 1)
                    self.assertEqual(h.requests[-1], key)

    def test_redacts_transport_exception(self):
        def raise_secret(op, response):
            raise RuntimeError("DO-NOT-LOG-secret-material")
        with self.assertRaises(RestoreHeld) as ctx:
            Harness(raise_secret).run()
        self.assertNotIn("secret-material", str(ctx.exception))
        self.assertTrue(ctx.exception.__suppress_context__)

    def test_holds_at_cutoff_before_dispatch(self):
        h = Harness()
        h.time = START + timedelta(minutes=10)
        with self.assertRaisesRegex(RestoreHeld, "outside"):
            h.run()
        self.assertFalse(h.requests)

    def test_holds_when_probe_crosses_cutoff(self):
        h = Harness()
        h.mutator = lambda op, response: (setattr(h, "time", op.stop_at), response)[1]
        with self.assertRaisesRegex(RestoreHeld, "crossed cutoff"):
            h.run()
        self.assertEqual(len(h.requests), 1)

    def test_holds_if_results_too_old_even_before_cutoff(self):
        h = Harness()
        h.mutator = lambda op, response: (setattr(h, "time", h.time + timedelta(seconds=4)), response)[1]
        with self.assertRaisesRegex(RestoreHeld, "proof expired"):
            h.run()
        self.assertEqual(len(h.requests), 36)

    def test_checker_is_still_final_authority(self):
        from unittest.mock import patch
        with patch("v43_private_collect.verify_private_paths", side_effect=RestoreHeld("reducer held")):
            with self.assertRaisesRegex(RestoreHeld, "reducer held"):
                Harness().run()


if __name__ == "__main__":
    unittest.main()
