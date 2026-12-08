from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest

from v43_private_collect import Connection, Operation
from v43_private_https import direct_https
from v43_private_wire import Fixture, NativeBearer, WireReply, acr_observe, storage_vault_observe, _xml
from v43_restore_gate import RestoreHeld

RUN = "7adb5497afca"
ST = "stv43" + RUN
VAULT = "kv-v43-" + RUN
SECRET = "v43-canary-" + RUN
VERSION = "a" * 32
CR = "acrv43" + RUN + ".azurecr.io"
DATA = CR.removesuffix(".azurecr.io") + ".eastus.data.azurecr.io"
LAYER = b"offline layer"
DIGEST = "sha256:" + hashlib.sha256(LAYER).hexdigest()
MANIFEST = json.dumps({"layers": [{"size": len(LAYER), "digest": DIGEST}]}).encode()
IMAGE = "sha256:" + hashlib.sha256(MANIFEST).hexdigest()
FIXTURE = Fixture(RUN, ST, VAULT, SECRET)
DEADLINE = datetime(2026, 12, 6, 22, tzinfo=timezone.utc)
CLOCK = DEADLINE - timedelta(minutes=1)


def operation(service, who, action, phase="inside"):
    fixtures = {"blob": "r4w-"+RUN+"/fixture-proof.bin",
                "table": "R4w"+RUN+"/v43-private-proof/"+who,
                "queue": "r4w-"+RUN+"/v43-private-proof-"+RUN,
                "vault": SECRET, "acr": "v43/"+RUN+"/"+who}
    host = VAULT+".vault.azure.net" if service == "vault" else CR if service == "acr" else ST+"."+service+".core.windows.net"
    return Operation((service, who, action, phase), host, fixtures[service], "pid", "source",
                     "10.40.4.8", IMAGE if service == "acr" else None, VERSION if service == "vault" else None,
                     ((DATA, "10.40.4.6"),) if service == "acr" else (),
                     DIGEST if service == "acr" else None, DEADLINE)


def bearer(aud, stop):
    return NativeBearer("pid", "source", "simulated.credential")


def reply(status=200, headers=(), body=b"", ip="10.40.4.8"):
    return WireReply(Connection(ip, ip), status, tuple(headers), body)


class StorageTests(unittest.TestCase):
    def test_queue_xml_allows_normal_body_but_rejects_document_types(self):
        xml = "<QueueMessagesList><QueueMessage /></QueueMessagesList>"
        self.assertEqual(_xml(xml.encode("utf-8")).tag, "QueueMessagesList")
        for encoding in ("utf-8","utf-16"):
            with self.subTest(encoding=encoding), self.assertRaisesRegex(RestoreHeld,"invalid (service|bounded) XML"):
                _xml(("<!DOCTYPE QueueMessagesList>" + xml).encode(encoding))
        with self.assertRaisesRegex(RestoreHeld,"invalid bounded XML"):
            _xml(b" " * 64001)

    def capture(self, op, wire):
        calls = []
        def request(*args):
            calls.append(args)
            return wire
        result = storage_vault_observe(op, fixture=FIXTURE, native_bearer=bearer, request=request)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][3]["Authorization"], "Bearer simulated.credential")
        self.assertEqual(calls[0][6], DEADLINE)
        return result, calls[0]

    def test_blob_uses_create_only_and_verifies_bytes(self):
        _, args = self.capture(operation("blob", "worker", "write"), reply(201))
        self.assertEqual(args[1], "PUT")
        self.assertEqual(args[3]["If-None-Match"], "*")
        _, args = self.capture(operation("blob", "api", "read"), reply(body=args[4]))
        self.assertEqual(args[1], "GET")
        with self.assertRaisesRegex(RestoreHeld, "Blob"):
            self.capture(operation("blob", "api", "read"), reply(body=b"tampered"))

    def test_table_uses_create_only_and_reads_exact_entity(self):
        _, args = self.capture(operation("table", "api", "write"), reply(204))
        self.assertEqual(args[1], "POST")
        self.assertEqual(args[3]["Content-Type"], "application/json")
        _, read = self.capture(operation("table", "api", "read"), reply(body=args[4]))
        self.assertIn("RowKey='api'", read[2])
        with self.assertRaisesRegex(RestoreHeld, "Table"):
            self.capture(operation("table", "worker", "read"), reply(body=args[4]))

    def test_queue_checks_send_receipt_and_exact_receive(self):
        _, send = self.capture(operation("queue", "api", "send"), reply(201,
            body=b"<QueueMessagesList><QueueMessage><MessageId>fixture</MessageId></QueueMessage></QueueMessagesList>"))
        self.assertIn("messagettl=600", send[2])
        inside = ("<QueueMessagesList><QueueMessage><MessageId>x</MessageId>"
                  "<PopReceipt>private-receipt</PopReceipt><MessageText>v43-private-proof-"+RUN+
                  "</MessageText></QueueMessage></QueueMessagesList>").encode()
        result, args = self.capture(operation("queue", "worker", "receive"), reply(body=inside))
        self.assertIn("visibilitytimeout=30", args[2])
        self.assertNotIn("private-receipt", repr(result))
        with self.assertRaisesRegex(RestoreHeld, "isolated message"):
            self.capture(operation("queue", "worker", "receive"), reply(body=b"<QueueMessagesList/>"))

    def test_vault_only_reads_pinned_version_and_drops_value(self):
        op = operation("vault", "probe", "get-test-secret")
        record = {"value": "private-dummy-value", "id": f"https://{op.host}/secrets/{SECRET}/{VERSION}"}
        result, args = self.capture(op, reply(body=json.dumps(record).encode()))
        self.assertIn(SECRET+"/"+VERSION, args[2])
        self.assertEqual(result.actual_version, VERSION)
        self.assertNotIn("private-dummy-value", repr(result))
        record["id"] += "bad"
        with self.assertRaisesRegex(RestoreHeld, "exact canary"):
            self.capture(op, reply(body=json.dumps(record).encode()))

    def test_exact_denials_only(self):
        op = operation("blob", "api", "read", "outside")
        result, args = self.capture(op, reply(403, (("x-ms-error-code", "AuthorizationFailure"),), ip="8.8.8.8"))
        self.assertIsNone(args[5])
        self.assertEqual(result.service_reason, "public_network_denied")
        for bad in (reply(401, ip="8.8.8.8"), reply(403, ip="8.8.8.8"),
                    reply(403, (("x-ms-error-code","AuthorizationFailure"),("x-ms-error-code","Other")), ip="8.8.8.8")):
            with self.subTest(bad=bad.status), self.assertRaises(RestoreHeld):
                self.capture(op, bad)
        vault = operation("vault", "probe", "get-test-secret", "wrong-identity")
        result, _ = self.capture(vault, reply(403, body=b'{"error":{"code":"Forbidden","innererror":{"code":"ForbiddenByRbac"}}}'))
        self.assertEqual(result.service_reason, "ForbiddenByRbac")

    def test_unapproved_fixture_or_bearer_never_dispatches(self):
        op = operation("blob", "api", "read")
        unexpected = lambda *a: self.fail("must not dispatch")
        with self.assertRaises(RestoreHeld):
            storage_vault_observe(replace(op, fixture_id="videos/real.mp4"), fixture=FIXTURE,
                                  native_bearer=unexpected, request=unexpected)
        with self.assertRaises(RestoreHeld):
            storage_vault_observe(op, fixture=FIXTURE, native_bearer=lambda *a: NativeBearer("wrong", "source", "x"),
                                  request=unexpected)


class AcrTests(unittest.TestCase):
    def execute(self, op, responses, calls):
        values = iter(responses)
        def request(*args):
            calls.append(args)
            return next(values)
        return acr_observe(op, run_id=RUN, tenant_id="11111111-1111-4111-8111-111111111111",
                           native_bearer=bearer, request=request, clock=lambda: CLOCK)

    def tokens(self, ip="10.40.4.8"):
        return [reply(body=b'{"refresh_token":"mock.refresh"}',ip=ip),
                reply(body=b'{"access_token":"mock.access"}',ip=ip)]

    def flow(self, location=None, data=LAYER):
        return self.tokens() + [
            reply(headers=(("Docker-Content-Digest", IMAGE),), body=MANIFEST),
            reply(307, (("Location", location or f"https://{DATA}/signed-path?mock=private"),)),
            reply(body=data, ip="10.40.4.6"),
        ]

    def test_manifest_and_actual_bytes_from_separate_host(self):
        calls = []
        result = self.execute(operation("acr", "api", "pull-pinned-image"), self.flow(), calls)
        self.assertEqual(len(calls), 5)
        self.assertEqual(result.layer.contents, LAYER)
        self.assertEqual(calls[-1][0], DATA)
        self.assertEqual(calls[-1][3], {})  # no registry bearer forwarded
        self.assertEqual(calls[-1][5], "10.40.4.6")
        self.assertIn("/manifests/"+IMAGE, calls[2][2])

    def test_empty_registry_redirect_path_uses_root_with_signed_query_unchanged(self):
        calls = []
        signed_query = "signature=a%2Bb%2Fz&part=1&part=2"
        result = self.execute(
            operation("acr", "api", "pull-pinned-image"),
            self.flow(f"https://{DATA}?{signed_query}"),
            calls,
        )
        self.assertEqual(len(calls), 5)
        self.assertEqual(calls[-1][0], DATA)
        self.assertEqual(calls[-1][2], f"/?{signed_query}")
        self.assertEqual(calls[-1][3], {})
        self.assertEqual(calls[-1][5], "10.40.4.6")
        self.assertEqual(result.layer.contents, LAYER)

    def test_layer_redirect_is_strict_and_bytes_must_match(self):
        for location in ("https://other.example/path?signature=x",
                         f"http://{DATA}/path?signature=x",
                         f"https://user@{DATA}/path?signature=x",
                         f"https://{DATA}:443/path?signature=x",
                         f"https://{DATA}/path?signature=x#fragment",
                         f"https://{DATA}/path"):
            with self.subTest(location=location):
                calls = []
                with self.assertRaisesRegex(RestoreHeld, "redirect"):
                    self.execute(operation("acr","api","pull-pinned-image"), self.flow(location), calls)
                self.assertEqual(len(calls), 4)
        with self.assertRaisesRegex(RestoreHeld, "actual registry"):
            self.execute(operation("acr","api","pull-pinned-image"), self.flow(data=b"bad"), [])

    def test_exact_scope_denial_under_explicit_401_contract(self):
        for workload in ("api", "worker"):
            op = operation("acr", workload, "pull-pinned-image", "wrong-identity")
            challenge = (
                f'Bearer service="{CR}", realm="https://{CR}/oauth2/token", '
                f'scope="repository:{op.fixture_id}:pull", error="insufficient_scope", '
                'error_description="details, not published"'
            )
            response = reply(401, (("WWW-Authenticate", challenge),),
                             b'{"errors":[{"code":"UNAUTHORIZED","message":"authentication required"}]}')
            pinned = replace(op, expected_denial=(401, "UNAUTHORIZED", "insufficient_repository_scope"))
            calls = []
            result = self.execute(pinned, self.tokens() + [response], calls)
            self.assertEqual(len(calls), 3)
            self.assertEqual(calls[-1][2], f"/v2/{op.fixture_id}/manifests/{IMAGE}")
            self.assertEqual((result.status, result.service_code, result.service_reason),
                             pinned.expected_denial)
            self.assertNotIn("details, not published", repr(result))
            with self.assertRaisesRegex(RestoreHeld, "verified denial"):
                self.execute(op, self.tokens() + [response], [])

    def test_unsafe_or_ambiguous_acr_401_still_holds(self):
        op = replace(operation("acr", "api", "pull-pinned-image", "wrong-identity"),
                     expected_denial=(401, "UNAUTHORIZED", "insufficient_repository_scope"))
        hdr = "WWW-Authenticate"
        exact = (f'Bearer realm="https://{CR}/oauth2/token", service="{CR}", '
                 f'scope="repository:{op.fixture_id}:pull", error="insufficient_scope"')
        unauth = b'{"errors":[{"code":"UNAUTHORIZED","message":"authentication required"}]}'
        variants = [(), ((hdr, exact.replace('insufficient_scope', 'invalid_token')),),
                    ((hdr, exact.rsplit(",", 1)[0]),), ((hdr, exact.replace(":pull", ":push")),),
                    ((hdr, exact.replace('service="' + CR, 'service="other.azurecr.io')),),
                    ((hdr, exact.replace('/oauth2/token', '/elsewhere')),),
                    ((hdr, exact + ', error="invalid_token"'),),
                    ((hdr, exact + ', Basic realm="other"'),), ((hdr, exact + ','),),
                    ((hdr, exact), (hdr.lower(), exact)), ((hdr, exact.replace('Bearer ', 'Basic ')),),
                    ((hdr, exact + ', error_description="' + "x" * 2048 + '"'),)]
        for headers in variants:
            with self.subTest(headers=len(headers)), self.assertRaises(RestoreHeld):
                self.execute(op, self.tokens() + [reply(401, headers, unauth)], [])
        outside = replace(op, key=(*op.key[:3], "outside"))
        with self.assertRaises(RestoreHeld):
            self.execute(outside, self.tokens("8.8.8.8") + [reply(401, ((hdr, exact),), unauth, ip="8.8.8.8")], [])
        calls = []
        with self.assertRaisesRegex(RestoreHeld, "before the pinned manifest"):
            self.execute(op, [reply(401, ((hdr, exact),), unauth)], calls)
        self.assertEqual(len(calls), 1)
        with self.assertRaises(RestoreHeld):
            self.execute(op, self.tokens() + [reply(401, ((hdr, exact),),
                         b'{"errors":[{"code":"DENIED","message":"insufficient scope"}]}')], [])

    def test_outside_early_403_is_not_manifest_denial(self):
        op = operation("acr", "worker", "pull-pinned-image", "outside")
        rejected = reply(403, body=b'''{"errors":[{"code":"DENIED","message":"client with IP '1.2.3.4' is not allowed access"}]}''', ip="8.8.8.8")
        calls = []
        with self.assertRaisesRegex(RestoreHeld, "before the pinned manifest"):
            self.execute(op, [rejected], calls)
        self.assertEqual(len(calls), 1)
        result = self.execute(op, self.tokens("8.8.8.8")+[rejected], [])
        self.assertEqual(result.requested_digest, IMAGE)
        self.assertEqual(result.service_reason, "client_ip_not_allowed")


class HttpsTests(unittest.TestCase):
    def test_unapproved_route_never_resolves(self):
        from unittest.mock import patch
        stop = datetime.now(timezone.utc) + timedelta(minutes=1)
        request = direct_https(stop, allow_hosts=[CR, DATA])
        with patch("v43_private_https.socket.getaddrinfo") as dns:
            for host, path in (("other.example", "/"), (CR, "//other.example"), (CR, "/path#fragment")):
                with self.assertRaises(RestoreHeld):
                    request(host, "GET", path, {}, None, "10.40.4.8", stop)
            dns.assert_not_called()

    def test_direct_connection_checks_sni_and_records_socket_peer(self):
        from unittest.mock import MagicMock, patch
        stop = datetime.now(timezone.utc) + timedelta(minutes=1)
        tls = MagicMock()
        tls.__enter__.return_value = tls
        tls.getpeername.return_value = ("10.40.4.8", 443)
        conn = MagicMock()
        http = conn.getresponse.return_value.__enter__.return_value
        http.status, http.length = 307, 0
        http.isclosed.return_value = True
        http.getheaders.return_value = [("Location", "https://example.invalid/private")]
        with patch("v43_private_https.socket.getaddrinfo", return_value=[
            (None, None, None, None, ("10.40.4.8", 443))
        ]), patch("v43_private_https.socket.socket") as raw, \
             patch("v43_private_https.ssl.create_default_context") as ssl_context, \
             patch("v43_private_https.http.client.HTTPConnection", return_value=conn):
            ssl_context.return_value.wrap_socket.return_value = tls
            transport = direct_https(stop, allow_hosts=[CR])
            observed = transport(CR, "GET", "/", {}, None, "10.40.4.8", stop)
            raw.return_value.connect.assert_called_once_with(("10.40.4.8", 443))
            ssl_context.return_value.wrap_socket.assert_called_once_with(raw.return_value, server_hostname=CR)
            conn.request.assert_called_once()
            self.assertEqual(observed.status, 307)
            self.assertEqual(observed.connection, Connection("10.40.4.8", "10.40.4.8"))
            self.assertNotIn("https://example.invalid/private", repr(observed))

    def test_wrong_ambiguous_or_public_ip_never_dispatches_inside(self):
        from unittest.mock import patch
        stop = datetime.now(timezone.utc) + timedelta(minutes=1)
        request = direct_https(stop, allow_hosts=[CR])
        for hosts in (["10.40.4.9"], ["8.8.8.8"], ["10.40.4.8","10.40.4.9"]):
            with patch("v43_private_https.socket.getaddrinfo",
                       return_value=[(None,None,None,None,(h,443)) for h in hosts]),                  patch("v43_private_https.socket.socket") as connector:
                with self.assertRaises(RestoreHeld):
                    request(CR, "GET", "/", {}, None, "10.40.4.8", stop)
                connector.assert_not_called()


if __name__ == "__main__":
    unittest.main()
