import json
from dataclasses import replace
import unittest

from case_v43_private_wire import FIXTURE, bearer, operation, reply
from v43_private_wire import storage_vault_observe
from v43_private_paths import validate_table_error_evidence
from v43_private_azure_leaf import _safe_error
from v43_restore_gate import RestoreHeld


PERMISSION = "AuthorizationPermissionMismatch"
NETWORK = "AuthorizationFailure"
CT = ("content-type", "application/json;odata=nometadata")
RID = ("x-ms-request-id", "01a246d6-d42c-71e2-877a-1766a12265dc")


def payload(code):
    return json.dumps({"odata.error":{"code":code,"message":{"value":"never log me"}}}).encode()


def invoke(who, action, phase, headers, body, *, status=403, ip=None, native=bearer):
    op = operation("table", who, action, phase)
    return storage_vault_observe(op, fixture=FIXTURE, native_bearer=native,
        request=lambda *args: reply(status, headers, body,
                                     ip=ip or ("8.8.8.8" if phase == "outside" else "10.40.4.8")))


class TableDenialTests(unittest.TestCase):
    def test_body_only_regression_all_table_denial_rows(self):
        for role in ("api","worker"):
            for action in ("read","write"):
                for phase,code in (("outside",NETWORK),("wrong-identity",PERMISSION)):
                    with self.subTest(role=role,action=action,phase=phase):
                        r=invoke(role,action,phase,(CT,RID),payload(code))
                        self.assertEqual(r.service_code,code)
                        self.assertEqual(r.table_denial,dict(headerPresent=False,
                            headerCode=None,bodyCode=code,mediaType="application/json",
                            requestId=RID[1],formatIssue=None))

    def test_header_or_two_agreeing_sources(self):
        for h,b in (((("x-ms-error-code",PERMISSION),),b""),
                    ((CT,("X-MS-Error-Code",PERMISSION)),payload(PERMISSION))):
            r=invoke("api","read","wrong-identity",h,b)
            self.assertTrue(r.table_denial["headerPresent"])
            self.assertEqual(r.table_denial["headerCode"],PERMISSION)
            validate_table_error_evidence(r.table_denial,accepted_code=PERMISSION)

    def test_hold_all_ambiguous_replies(self):
        hp=("x-ms-error-code",PERMISSION)
        for hdr,body in [((),b""),((CT,hp),payload(NETWORK)),((hp,hp),b""),
          ((CT,hp),b'{"odata.error":{"code":"one","code":"two"}}'),
          ((("Content-Type","text/html"),hp),b"not json"),((CT,hp),b"!"),
          ((CT,hp),b"x"*64001),((CT,hp),b'{"odata.error":{"code":"AuthorizationPermissionMismatch"},"unused":NaN}'),
          ((CT,hp),payload("Unrecognized")),((CT,("x-ms-error-code","unknown")),payload(PERMISSION)),
          ((CT,CT,hp),payload(PERMISSION)),((CT,hp),b'{"error":{},"odata.error":{"code":"AuthorizationPermissionMismatch"}}'),
          ((CT,),payload(NETWORK))]:
            with self.subTest(headers=hdr,length=len(body)),self.assertRaises(RestoreHeld):
                invoke("api","read","wrong-identity",hdr,body)

    def test_hold_status_route_or_identity(self):
        args=("worker","read","wrong-identity",(CT,),payload(PERMISSION))
        for opts in (dict(status=401),dict(ip="8.8.8.8"),
                     dict(native=lambda *a: replace(bearer(*a),principal_id="wrong"))):
            with self.subTest(kw=tuple(opts)),self.assertRaises(RestoreHeld):
                invoke(*args,**opts)
        op=replace(operation("table","api","read","wrong-identity"),fixture_id="wrong")
        with self.assertRaisesRegex(RestoreHeld,"unexpected Table entity"):
            storage_vault_observe(op,fixture=FIXTURE,native_bearer=bearer,
                request=lambda *a: self.fail("invalid operation target dispatched"))

    def test_failure_metadata_redacts_and_preserves_each_source(self):
        headers=(CT,RID,("x-ms-error-code",PERMISSION),("Authorization","must not log"))
        result=_safe_error("table",reply(403,headers,payload(NETWORK)))["tableDenial"]
        self.assertEqual((result["headerCode"],result["bodyCode"],result["formatIssue"]),
                         (PERMISSION,NETWORK,"conflicting_codes"))
        self.assertNotIn("never log me",repr(result))
        self.assertNotIn("must not log",repr(result))
        for invalid in (dict(result,requestId="secret-value"),dict(result,extra="raw"),
                        dict(result,headerCode=[])):
            with self.assertRaises(RestoreHeld): validate_table_error_evidence(invalid)
        with self.assertRaises(RestoreHeld):
            validate_table_error_evidence(result,accepted_code=PERMISSION)

    def test_non_table_storage_still_does_not_use_odata(self):
        for service,role,action in (("blob","worker","write"),("queue","api","send"),
                                    ("queue","worker","receive")):
            op=operation(service,role,action,"outside")
            with self.subTest(service=service,role=role,action=action),self.assertRaises(RestoreHeld):
                storage_vault_observe(op, fixture=FIXTURE, native_bearer=bearer,
                    request=lambda *a: reply(403,(CT,),payload(NETWORK),ip="8.8.8.8"))
