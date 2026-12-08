"""Exercise all 34 required cases end-to-end through fake service wire replies."""
from datetime import timedelta
import hashlib
import json
import unittest

from v43_private_collect import collect_private_paths
from v43_private_paths import REQUIRED, denial_evidence
from v43_private_wire import NativeBearer, acr_observe, storage_vault_observe
from case_v43_private_wire import (
    FIXTURE, RUN, IMAGE, DIGEST, CR, DATA, SECRET, LAYER, MANIFEST, VERSION,
    DEADLINE, operation, reply,
)


class IntegrationTests(unittest.TestCase):
    def test_complete_matrix_with_service_adapters_and_release_reducer(self):
        window = DEADLINE - timedelta(minutes=2)
        instant = window + timedelta(seconds=1)
        calls = []
        names = {"blob": "10.40.4.8", "table": "10.40.4.5", "queue": "10.40.4.9",
                 "vault": "10.40.4.4", "acr": "10.40.4.7"}

        def stamp(t):
            return t.isoformat().replace("+00:00", "Z")

        def clock():
            nonlocal instant
            instant += timedelta(milliseconds=100)
            return instant

        def identity(dep, who, phase):
            if phase == "wrong-identity":
                return "staged-api" if dep == "vault" else "no-data-roles"
            return "staged-" + who

        def source(phase):
            return "outside-trust-anchor" if phase == "outside" else "inside-trust-anchor"

        def planned(key):
            dep, who, action, phase = key
            op = operation(*key)
            data = dict(dependency=dep, workload=who, operation=action, path=phase,
                        fixtureId=op.fixture_id, host=op.host, endpointIp=names[dep],
                        principalId=identity(dep, who, phase), sourceId=source(phase))
            if phase != "inside":
                data["denyCode"], data["denyReasonCode"] = denial_evidence(dep, phase)
            if dep == "vault":
                data["versionId"] = VERSION
            if dep == "acr":
                data["imageDigest"] = IMAGE
                if phase == "inside":
                    data.update(authorizationMode="rbac-abac", sampleLayerDigest=DIGEST,
                                dataEndpoints={DATA: "10.40.4.6"})
            return data

        plan = json.dumps(dict(stagedAtUtc=stamp(window), stopForwardAtUtc=stamp(DEADLINE),
                               operations=[planned(k) for k in sorted(REQUIRED)])).encode()

        def observe(op):
            dep, who, action, phase = op.key
            calls.append(op.key)
            inside = phase == "inside"
            address = "8.8.8.8" if phase == "outside" else names[dep]
            code, reason = (None, None) if inside else denial_evidence(dep, phase)

            def creds(aud, deadline):
                self.assertEqual(deadline, DEADLINE)
                return NativeBearer(identity(dep, who, phase), source(phase), "fake.native.bearer")

            def request(host, method, path, headers, body, peer, deadline):
                self.assertEqual(deadline, DEADLINE)
                if host == DATA:
                    self.assertEqual(headers, {})
                    self.assertEqual(peer, "10.40.4.6")
                    return reply(body=LAYER, ip=peer)
                self.assertEqual(host, op.host)
                self.assertEqual(peer, None if phase == "outside" else address)
                if dep == "acr":
                    self.assertEqual(host, CR)
                    if path == "/oauth2/exchange":
                        return reply(body=b'{"refresh_token":"fixture.refresh"}', ip=address)
                    if path == "/oauth2/token":
                        return reply(body=b'{"access_token":"fixture.access"}', ip=address)
                    if not inside:
                        self.assertTrue(path.endswith("/manifests/"+IMAGE))
                        message = "client with IP '1.2.3.4' is not allowed access" if phase == "outside" else "insufficient scope"
                        return reply(403, body=json.dumps({"errors": [{"code": code, "message": message}]}).encode(),
                                     ip=address)
                    if "/manifests/" in path:
                        return reply(headers=(("docker-content-digest", IMAGE),), body=MANIFEST, ip=address)
                    return reply(307, (("Location", f"https://{DATA}/pull?secret=mock"),), ip=address)
                if not inside:
                    if dep == "vault":
                        payload = json.dumps({"error": {"code": code, "innererror": {"code": reason}}}).encode()
                        return reply(403, body=payload, ip=address)
                    return reply(403, headers=(("x-ms-error-code", code),), ip=address)
                marker = "v43-private-proof-" + RUN
                if dep == "blob":
                    return reply(201 if action == "write" else 200, body=marker.encode(), ip=address)
                if dep == "table":
                    return reply(204 if action == "write" else 200,
                        body=json.dumps(dict(PartitionKey="v43-private-proof", RowKey=who, Proof=marker)).encode(), ip=address)
                if dep == "queue":
                    xml = ("<QueueMessagesList><QueueMessage><MessageId>the-id</MessageId>"
                           "<PopReceipt>the-receipt</PopReceipt><MessageText>"+marker+
                           "</MessageText></QueueMessage></QueueMessagesList>").encode()
                    return reply(201 if action == "send" else 200, body=xml, ip=address)
                payload = json.dumps({"id": f"https://{host}/secrets/{SECRET}/{VERSION}",
                                      "value": "dummy-not-in-evidence"}).encode()
                return reply(body=payload, ip=address)
            if dep == "acr":
                return acr_observe(op, run_id=RUN, tenant_id="11111111-1111-4111-8111-111111111111",
                                   native_bearer=creds, request=request, clock=clock)
            return storage_vault_observe(op, fixture=FIXTURE, native_bearer=creds, request=request)

        raw, receipt = collect_private_paths(plan, approved_sha256=hashlib.sha256(plan).hexdigest(),
                                             api_principal_id="staged-api", observe=observe, clock=clock,
                                             read_registry_authorization=lambda _: ("rbac-abac", True))
        self.assertEqual(len(calls), 34)
        self.assertEqual(set(calls), REQUIRED)
        self.assertFalse(receipt["cutoverAuthorized"])
        for secret in (b"fake.native", b"fixture.refresh", b"fixture.access", b"dummy-not-in-evidence",
                       b"secret=mock", b"the-receipt", LAYER):
            self.assertNotIn(secret, raw)


if __name__ == "__main__":
    unittest.main()
