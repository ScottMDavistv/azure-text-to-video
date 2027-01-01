"""R205 to R212, R244: the Fal keys page in a real browser. Studio's page and request layer, the gateway's shapes, the API's
routes, the ledger writer, its client, the key service and the jobs' functions are the real ones; Microsoft, Fal and the
vault are stand-ins, and every key is made up.

  PYTHONPATH=backend:gateway:backend/tests python frontend/e2e/fal-keys.browser.py <folder for pictures>
"""
import glob
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PICTURES = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/fal-keys")
PICTURES.mkdir(parents=True, exist_ok=True)
patch = pytest.MonkeyPatch()
for k, v in {"STUDIO_FAL_KEYS": "1", "FAL_KEY_SERVICE_URL": "https://keys.internal.example", "ENABLE_PROJECT_ROUTES": "false"}.items():
    patch.setenv(k, v)

import fal_key_jobs as jobs                                                      # noqa: E402
import fal_key_routes as routes                                                  # noqa: E402
import ledger_evidence_source as evidence                                        # noqa: E402
import ledger_worker_main                                                        # noqa: E402
import long_video_routes as lv                                                   # noqa: E402
from fal_capacity_ledger import ROLE_ADOPT_LONG, ROLE_API, ROLE_COLLECT, ROLE_DISPATCH, SHA256_RE  # noqa: E402,F401
from fal_key_service.service import Refused                                      # noqa: E402
from ledger_key_names import ENTRIES                                             # noqa: E402
from studio_durable_gateway import app as gateway, fal_keys                      # noqa: E402
from test_r184_capacity_ledger import ACCOUNT                                    # noqa: E402
from test_r184_protocol_v3 import DEPLOY, H                                      # noqa: E402
from test_v55_key_jobs import Fal                                                # noqa: E402
from test_v55_key_path import Path as World                                      # noqa: E402
from test_v55_key_versions import OWNER                                          # noqa: E402


class Live:
    """The ledger's clock, running."""
    held = None                                                                   # one reading of the balance has one moment

    t = property(lambda self: self.held or datetime.now(timezone.utc), lambda self, value: None)

    def __call__(self):
        return self.t

    def step(self, **kw):
        pass


p = World(patch)
w = p.w
w.clock = w.ledger.clock = Live()
for purpose, v in (first := w.versions()).items():                                  # before the page is set up
    del w.table.rows[(w.ledger.pk, "keyslot:" + purpose)]
patch.setenv("STUDIO_FAL_KEYS_START", json.dumps({x: {"version": v["version"], "expiresAt": v["expiresAt"]} for x, v in first.items()}))
lock = threading.RLock()
fal_list = []                                                                     # what Fal's own list shows
patch.setattr(evidence, "account_fingerprint", lambda name: ACCOUNT)
patch.setattr(lv, "_setup_gate", lambda: None)
patch.setattr(lv, "_setup_enabled", lambda: True)
patch.setattr(lv, "_setup_client", lambda: p.client(ROLE_API))


def owner(project, authorization, seen=None):
    if authorization != "Bearer owner":
        raise lv._problem(403, "project_owner_required")


patch.setattr(lv, "_setup_owner", owner)


def post(url, *, json, timeout, allow_redirects):
    class A:
        pass
    a = A()
    try:
        a.status_code, doc = 200, getattr(p.service, url.rsplit("/", 1)[1])(json)
    except Refused as refused:
        a.status_code, doc = 422, {"code": refused.code}
    a.json = lambda: doc
    return a


patch.setattr("requests.post", post)
patch.setattr("requests.get", lambda *a, **k: None)                               # the key service is awake
app = FastAPI()
app.include_router(routes.router)
app.include_router(lv.router)
http = TestClient(app)
seen = []                                                                         # everything the browser sent


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def _go(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.path == "/projects/test-sign-in":
            claims = {} if factor["on"] else {"amr": ["pwd"]}
            text = p.owner("x", [], {}, **claims)["X-Ledger-Owner-Token"]
            return self._say(200, {"token": text})
        seen.append(body.decode())
        keep = {k: v for k, v in self.headers.items() if k.lower() in ("authorization", "content-type", "x-ledger-owner-token")}
        with lock:
            r = http.request(self.command, self.path, content=body or None, headers=keep)
        doc = r.json()
        if r.status_code == 200:                                                  # through the gateway's own rules
            if self.command == "GET":
                route = next((x for x in fal_keys.READS if x.pattern.fullmatch(self.path)), None)
                doc = fal_keys.read(route.name, doc) if route else gateway._setup_status(doc)
            else:
                spec = gateway._mutation("POST", self.path, long_video=True, ledger=True, setup=True, keys=True)
                sent = json.loads(body) if body else {}
                assert not body or gateway._payload_ok(spec.name, sent, hosted=True, ledger=True)
                doc = gateway._long_video_receipt(spec, doc, sent, ledger=True)
        elif r.status_code == 422:
            code = doc["detail"]["code"]
            doc = {"detail": gateway.REFUSED, **({"code": code} if code in gateway.LV_REASON_CODES else {})}
        return self._say(r.status_code, doc)

    def _say(self, status, doc):
        data = json.dumps(doc).encode()
        self.send_response(status)
        for k, v in (("content-type", "application/json"), ("cache-control", "no-store"), ("content-length", str(len(data)))):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)
    do_GET = do_POST = _go


factor = {"on": True}


def jobs_run():
    """One turn of the balance reader and the rendering job."""
    with lock:
        jobs.answer_check(p.client(ROLE_COLLECT), Fal(fal_list), ACCOUNT)
        lane = p.client(ROLE_DISPATCH["long-video"])
        env, _ = jobs.lane_env(lane, {"LEDGER_DEPLOYMENT_IMAGE_DIGEST": DEPLOY["imageDigest"], "LEDGER_DEPLOYMENT_REVISION": DEPLOY["revision"],
                                      "AZURE_CLIENT_ID": DEPLOY["clientId"]})
        if env:
            ledger_worker_main.attest_open_check(lane, "long-video", lambda: vault_now(), env)
        ch = w.acct().get("challengeId")
        if ch and w.ledger._get(f"att:{ch}:render") and not w.ledger._get(f"att:{ch}:policy"):
            row = w.ledger._get("challenge:" + ch)
            fp = json.loads(w.ledger._get(f"att:{ch}:render")["payload"])["keyIdFp"]
            w.clock.held = w.clock.t
            w.observe(w.current_balance())
            w.recon_for_current()
            w.ledger.attest_key_policy(w.collector, challenge_id=ch, nonce=row["nonce"], found=True, key_list_digest=H("l"), obs_gen=w.gen,
                                       team_fp=ACCOUNT, key_id_fp=fp, effective=next(
                                           {"mode": k["mode"], "permissions": k["permissions"], "expiresAt": k["expires_at"]} for k in fal_list
                                           if sha256(k["key_id"].encode()).hexdigest() == fp))
            w.clock.held = None


def vault_now():
    return next(r["value"] for (name, _), r in reversed(p.secrets.held.items()) if name == ENTRIES["render"] and "value" in r)


def make(purpose, **over):
    kid = str(uuid.uuid4())
    fal_list.append({"key_id": kid, "mode": "custom", "permissions": w.rights(purpose), "expires_at": (w.clock() + timedelta(days=28)).isoformat(), **over})
    return f"{kid}:made-up-secret-{uuid.uuid4().hex}"


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
VITE = """
import { createServer } from 'vite'; import react from '@vitejs/plugin-react'
const s = await createServer({ configFile: false, root: process.cwd(), plugins: [react()], logLevel: 'error', cacheDir: process.env.CACHE,
  server: { host: '127.0.0.1', port: 0, hmr: false, proxy: { '/projects': { target: 'http://127.0.0.1:' + process.env.API } } } })
await s.listen(); console.log(s.httpServer.address().port)
"""
vite = subprocess.Popen(["node", "--input-type=module", "-e", VITE], cwd=ROOT / "frontend", stdout=subprocess.PIPE, text=True,
                        env={**os.environ, "API": str(server.server_address[1]), "CACHE": "/tmp/fal-keys-vite"})
port = vite.stdout.readline().strip()
try:
    with sync_playwright() as play:
        browser = play.chromium.launch(executable_path=sorted(glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome"))[0] if Path("/opt/pw-browsers").exists() else None)
        page = browser.new_page(viewport={"width": 1180, "height": 980})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" and "422" not in m.text else None)

        def shot(name):
            page.screenshot(path=str(PICTURES / f"{name}.png"), full_page=True)

        def until(text, turns=40):
            for _ in range(turns):
                jobs_run()
                if page.get_by_text(text).first.is_visible():
                    return
                page.wait_for_timeout(700)
            shot("stuck")
            raise AssertionError(f"never said: {text}\n" + page.inner_text("main"))

        def enter(purpose, key):
            page.get_by_label("Which key").select_option(purpose)
            page.get_by_label("New key from Fal").fill(key)
            page.get_by_role("button", name="Check the key").click()

        page.goto(f"http://127.0.0.1:{port}/e2e/fal-keys.html")
        page.get_by_role("button", name="Show the keys in use").click(timeout=60_000)
        page.get_by_role("button", name="Sign in and confirm").wait_for()
        shot("0-set-up")
        page.get_by_role("button", name="Sign in and confirm").click()
        page.get_by_text("The Fal keys page is set up").wait_for()
        page.get_by_role("heading", name="The keys today").wait_for(timeout=60_000)
        assert page.get_by_role("row").count() == 5
        shot("1-the-keys")

        # mistakes, each before anything is saved
        sent = len(seen)
        enter("billing", "https://fal.ai/dashboard/keys")
        page.get_by_text("This is a web address, not a key").wait_for()
        assert not any("fingerprint" in x for x in seen[sent:])
        enter("billing", str(uuid.uuid4()) + ":not-in-fal")
        until("not from the app’s Fal account")
        enter("billing", make("billing", permissions=["models:requests:submit"]))
        until("other rights than the ones approved")
        shot("2-wrong-rights")
        assert not p.secrets.held

        # the billing key, first without a second factor
        billing = make("billing")
        enter("billing", billing)
        assert page.get_by_label("New key from Fal").input_value() == ""
        until("This key is right")
        shot("3-ready")
        factor["on"] = False
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("This change needs your second factor").wait_for()
        assert not p.secrets.held
        factor["on"] = True
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("The new billing key is saved").wait_for()
        page.get_by_text("Waiting for its first good run").wait_for()
        shot("4-billing-saved")
        new = next(v for (n, v) in p.secrets.held if n == ENTRIES["billing"])
        with lock:
            p.client(ROLE_COLLECT).command("record_key_proof", {"purpose": "billing", "version": new, "worked": True})
            p.service.tidy({})
        page.get_by_text("End it in Fal too,").wait_for(timeout=40_000)

        # the render key: one click, and it is on
        render = make("render")
        enter("render", render)
        until("This key is right")
        page.get_by_role("button", name="Save and activate").click()
        until("The new render key is on", 80)
        try:
            page.get_by_text("In use. The old version goes after the first finished paid shot").wait_for(timeout=30_000)
        except Exception:
            shot("stuck")
            raise AssertionError(page.inner_text("main"))
        shot("5-render-on")
        act = w.ledger.read_activation(w.api)
        assert act["state"] == "active" and act["vaultVersion"] == next(v for (n, v) in p.secrets.held if n == ENTRIES["render"])
        assert w.acct()["dispatchStopped"] is True and w.acct()["admissionStopped"] is True          # never resumed by this page

        # R244: a check on request
        page.get_by_role("button", name="Check the clip key now").click()
        until("The clip key")

        page.set_viewport_size({"width": 400, "height": 900})
        shot("6-phone")
        wide = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        everything = "\n".join(seen) + page.content() + page.evaluate("JSON.stringify([{...localStorage}, {...sessionStorage}])") + json.dumps(p.lines)
        for key in (billing, render):
            assert all(part not in everything for part in (key, *key.split(":")))
        print(json.dumps({"ok": True, "errors": errors, "sideways_scroll_px": wide, "pictures": sorted(x.name for x in PICTURES.glob("*.png"))}))
        assert not errors and wide <= 0
        browser.close()
finally:
    vite.terminate()
    server.shutdown()
