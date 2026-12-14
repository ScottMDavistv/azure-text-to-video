"""Offline route checks against the built API. Only identity and table ports are faked."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from fastapi import HTTPException
from api_access import DevQuotePermit
from first_user_onboarding import project_id_for_enrollment
from project_access import Actor
from project_models import ProjectRole, ProjectStatus
import project_video_routes as pvr
import long_video_routes as lv
from main import app

O="http://localhost:5173"
RUN="d1211eef3970"
P="c5c3a28f-8c63-55ba-b19b-dd055e065bb4"
OWNER="10000000-0000-4000-8000-000000000001"
OTHER="10000000-0000-4000-8000-000000000002"
NO_MEMBER="10000000-0000-4000-8000-000000000003"
OTHERP="10000000-0000-4000-8000-000000000007"
TEN="773e9051-c546-4b75-9432-90f4f8242660"
Q=f"/projects/{P}/long-video"
ENV={
"ENABLE_V501_DEV_QUOTE_ONLY":"true","V501_DEV_QUOTE_RUN":RUN,
"V501_DEV_QUOTE_SCOPE":f"/subscriptions/9cc39db6-29da-4971-9b3c-4e1a4feb83dc/resourcegroups/rg-video-render-dev-v501-{RUN}",
"V501_DEV_QUOTE_OWNER_ID":OWNER,"V501_DEV_QUOTE_NOT_AFTER":(datetime.now(timezone.utc)+timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ"),
"CONTAINER_APP_NAME":f"ca-lv-api-{RUN}","AZURE_STORAGE_ACCOUNT":f"stlv{RUN}","AZURE_JOBS_TABLE":f"LvJobsS{RUN}",
"STUDIO_INTAKE_PAUSED":"true","REQUIRE_JOB_API_AUTH":"true","ALLOW_UNAUTHENTICATED_DEV":"false",
"ENABLE_AUTHENTICATED_VIDEO_JOBS":"true","ENABLE_PROJECT_ROUTES":"true",
"ENABLE_V50_LONG_VIDEO_QUOTES":"true","ENABLE_V50_LONG_VIDEO_RESERVATIONS":"true",
"V50_LONG_VIDEO_MAX_TOTAL_SECONDS":"60","V50_LONG_VIDEO_MAX_SHOTS":"6",
"V50_LONG_VIDEO_MAX_CONCURRENCY":"1","V50_LONG_VIDEO_MAX_CENTS":"600",
"PROJECT_OIDC_AUDIENCE":"a5a09b74-aead-455f-9de7-9b844c8a8465",
"PROJECT_OIDC_ISSUER":f"https://login.microsoftonline.com/{TEN}/v2.0",
"PROJECT_OIDC_JWKS_URL":f"https://login.microsoftonline.com/{TEN}/discovery/v2.0/keys",
}
os.environ.update(ENV)
sentinel=object()
writes=[]; minted={}; identities={str(uuid4()):x for x in (OWNER,OTHER,NO_MEMBER)}
def identity(dummy,table):
    assert table is sentinel
    return Actor(identities[dummy],True)
pvr.verify_project_token=identity
lv.get_jobs_table_client=lambda: sentinel
lv.get_project=lambda table,p: SimpleNamespace(project_id=p,status=ProjectStatus.ACTIVE)
lv.get_membership_role=lambda table, p, actor: None if actor==NO_MEMBER else ProjectRole.OWNER
@contextmanager
def table():
    yield sentinel
lv._reservation_table=table
def persist(db,q):
    assert db is sentinel and q.project_id==P and q.owner_id==OWNER
    writes.append("mint");minted[q.quote_id]=q
lv.persist_quote=persist
def approve(db,*,project,owner,quote_id,quote_digest,limits,reauthorize,quote_gate=None):
    assert db is sentinel and project==P and owner==OWNER
    assert minted[quote_id].quote_digest==quote_digest
    # Release 5.2 (ChatGPT review Low 5): the route passes quote_gate since 5.1;
    # require it and run it against the minted quote, as the real approve does.
    assert callable(quote_gate)
    quote_gate(minted[quote_id])
    reauthorize()
    writes.append("approve")
    return {"state":"reserved","quote_id":quote_id,"reserved_cents":600,"reserved_seconds":60,"submission_authorized":False}
lv.approve=approve
plan={"shared_brief":"Synthetic fixture only","shots":[{"prompt":f"Fixture {i}","duration_s":10} for i in range(6)]}
small={"shots":[{"prompt":"Ordinary route fixture","duration_s":5}]}
def headers(actor=OWNER,origin=O):
    d={} if origin is None else {"Origin":origin}
    if actor is not None:
        d["Authorization"]="Bearer "+next(k for k,v in identities.items() if v==actor)
    return d

total=0
def check(status,r):
    global total
    assert r.status_code==status, (status,r.status_code,r.text[:200])
    total+=1
    return r.json()

with TestClient(app) as c:
    check(200,c.get("/health"))
    out=check(200,c.post(Q+"/quote",json=plan,headers=headers()))
    assert (out["shot_count"],out["duration_s"],out["estimated_cents"],out["submission_authorized"])==(6,60,600,False)
    assert writes==[]
    for who,exp in ((None,401),(NO_MEMBER,403),(OTHER,403)):
        for op in ("/quote","/quotes"):
            check(exp,c.post(Q+op,json=plan,headers=headers(who)))
    for url in (Q+"/quote?extra=1",Q+"/%71uote",Q+"/quote/",Q+"/fake",
                Q+"/quotes/"+str(uuid4())+"/cancel",Q+"/quotes/00000000-0000-0000-0000-000000000000/approve",
                Q.replace(P,OTHERP)+"/quote",f"/projects/{P}/jobs",f"/projects/{P}/jobs/{uuid4()}/queue",
                "/dev/v501/enrollment/approve","/jobs"):
        check(503,c.post(url,json=plan,headers=headers()))
    for method in ("PUT","PATCH","DELETE"):
        check(503,c.request(method,Q+"/quote",json=plan,headers=headers()))
    for origin in (None,"http://localhost:5174","http://localhost:5173.evil.invalid"):
        check(503,c.post(Q+"/quote",json=plan,headers=headers(origin=origin)))
    h=list(headers().items())+[("Origin",O)]
    check(503,c.post(Q+"/quote",json=plan,headers=h))
    for key,bad in (("V501_DEV_QUOTE_NOT_AFTER","2026-02-30T00:00:00Z"),
                    ("V501_DEV_QUOTE_NOT_AFTER","2001-01-01T00:00:00Z"),
                    ("V501_DEV_QUOTE_NOT_AFTER","2099-01-01T00:00:00Z"),
                    ("AZURE_JOBS_TABLE","VideoJobs"),("AZURE_STORAGE_ACCOUNT","prodstorage"),
                    ("PROJECT_OIDC_AUDIENCE",str(uuid4())),("CONTAINER_APP_NAME","ca-prod"),
                    ("V501_DEV_QUOTE_SCOPE","/not-the-dev-scope"),("V501_DEV_QUOTE_OWNER_ID","bad"),
                    ("STUDIO_INTAKE_PAUSED","false"),("ENABLE_PROJECT_ROUTES","false"),
                    ("ENABLE_AUTHENTICATED_VIDEO_JOBS","false"),("ENABLE_V50_LONG_VIDEO_PAID_SUBMIT","true"),
                    ("ENABLE_V50_LONG_VIDEO_EXPORT","true"),("FAL_KEY","")):
        prior=os.environ.get(key);os.environ[key]=bad
        check(503,c.post(Q+"/quote",json=plan,headers=headers()))
        if prior is None:os.environ.pop(key)
        else:os.environ[key]=prior
    for body in (small,{"shots":plan["shots"][:-1]},dict(plan,concurrency=True),dict(plan,concurrency=2)):
        check(422,c.post(Q+"/quote",json=body,headers=headers()))
        check(422,c.post(Q+"/quotes",json=body,headers=headers()))
    assert writes==[]
    out=check(201,c.post(Q+"/quotes",json=plan,headers=headers()))
    q=out["quote_id"]; d=out["quote_digest"]
    assert writes==["mint"]
    endpoint=Q+"/quotes/"+q+"/approve"
    check(401,c.post(endpoint,json={"quote_digest":d},headers=headers(None)))
    check(403,c.post(endpoint,json={"quote_digest":d},headers=headers(OTHER)))
    check(200,c.post(endpoint,json={"quote_digest":d},headers=headers()))
    assert writes==["mint","approve"]
    assert os.environ["STUDIO_INTAKE_PAUSED"]=="true"
    check(503,c.post(Q+"/quotes/"+q+"/cancel",json={},headers=headers()))
    os.environ.pop("ENABLE_V501_DEV_QUOTE_ONLY")
    check(503,c.post(Q+"/quote",json=plan,headers=headers()))
    os.environ["STUDIO_INTAKE_PAUSED"]="false"
    standard=check(200,c.post(Q+"/quote",json=small,headers=headers(origin=None)))
    assert standard["duration_s"]==5 and standard["estimated_cents"]==50
    assert writes==["mint","approve"]

# Reauthorization cannot use an expired or mismatched Dev permit.
future=datetime.now(timezone.utc)+timedelta(minutes=1)
p=DevQuotePermit("approve",P,OWNER,q,future)
assert p.permits("approve",P,q) and not p.permits("approve",P,str(uuid4())) and not p.permits("mint",P)
assert not p.permits("approve",P,q,now=future)
print(f"PASS: {total} real API HTTP assertions plus binding/expiry checks; no sockets, identities or storage are fixtures only.")
