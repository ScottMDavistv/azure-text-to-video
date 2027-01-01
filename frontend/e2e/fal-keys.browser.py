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
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
PICTURES = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/fal-keys")
PICTURES.mkdir(parents=True, exist_ok=True)
patch = pytest.MonkeyPatch()
for k, v in {"STUDIO_FAL_KEYS": "1", "FAL_KEY_SERVICE_URL": "https://keys.internal.example", "STUDIO_FAL_KEYS_ADMIN": "00000000-0000-4000-8000-0000000000dd", "ENABLE_PROJECT_ROUTES": "false"}.items():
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
from test_v55_key_service import http as refused_by_vault                          # noqa: E402
from test_v55_key_versions import OWNER, RUN, V                                       # noqa: E402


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
del w.table.rows[(w.ledger.pk, "keyhandover")]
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
    if seen is not None:
        seen.append(SimpleNamespace(entra_object_id=OWNER))


patch.setattr(lv, "_setup_owner", owner)


patch.setattr("fal_key_callers.bearer", lambda env: "Bearer the-api")


def post(url, *, json, headers, timeout, allow_redirects):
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
            time.sleep(1.1)                                                        # two sign-ins of a person are never in the same second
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
            ledger_worker_main.attest_open_check(lane, "long-video", lambda: vault_now(env["STUDIO_FAL_RENDER_SECRET_VERSION"]), env)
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


def vault_now(version):
    return "r:the-first-one" if version == V["render"] else next(r["value"] for (name, _), r in reversed(p.secrets.held.items()) if name == ENTRIES["render"] and "value" in r)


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
        assert page.get_by_text("Written down. Not confirmed yet").count() == 4              # no job has shown its key yet
        shot("1-the-keys")

        # before every job has taken over and Fal has confirmed all four, no key is replaced
        enter("billing", make("billing"))
        until("The first set-up is not finished yet")                                       # said before any sign-in
        shot("1a-not-adopted")
        assert not p.secrets.held
        with lock:
            w.adopt()
        page.get_by_text("Written down. Not confirmed yet").first.wait_for(state="hidden", timeout=40_000)

        # the last step of the set-up, once: the install's receipt
        page.get_by_role("heading", name="Last step of the set-up").wait_for(timeout=40_000)
        assert page.get_by_label("New key from Fal").is_disabled()
        page.get_by_label("The receipt’s SHA-256").fill("a" * 64)
        page.get_by_role("button", name="Go on").click()
        page.get_by_role("button", name="Sign in and confirm the receipt").wait_for()
        shot("1b-receipt")
        page.get_by_role("button", name="Sign in and confirm the receipt").click()
        page.get_by_text("The set-up is finished.").wait_for()
        page.get_by_role("heading", name="Last step of the set-up").wait_for(state="hidden")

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
            reader, fp = p.client(ROLE_COLLECT), sha256(billing.partition(":")[0].encode()).hexdigest()
            w.take_over()
            use = reader.command("key_use_begin", {"purpose": "billing", "version": new, "key_id_fp": fp, "proof": True, "execution": RUN["billing"], "vault_end": (w.clock() + timedelta(days=20)).isoformat()}).result["useId"]
            w.clock.held = w.clock.t
            w.full_run(claimed=True)
            w.clock.held = None
            assert reader.command("record_key_proof", {"use_id": use, "worked": True}).result == {"state": "active"}
            assert reader.command("key_use_end", {"use_ids": [use]}).result == {"ended": True}
            assert p.service.tidy({}) == {"off": 1}
        page.get_by_text("End it in Fal too,").wait_for(timeout=40_000)

        # the vault refuses a new render key: the old one is off, and can be turned on again
        fal_list.append({"key_id": "r", "mode": "custom", "permissions": w.rights("render"), "expires_at": w.render_end})
        p.secrets.fail = refused_by_vault(403)
        enter("render", make("render"))
        until("This key is right")
        page.get_by_role("button", name="Save and activate").click()
        page.get_by_text("The vault refused the key").wait_for()
        page.get_by_text("so you can turn this key on again").wait_for(timeout=40_000)
        shot("5a-can-return")
        p.secrets.fail = None
        page.get_by_role("button", name="Turn it on again").click()
        until("The old render key is on", 80)
        assert w.ledger.read_activation(w.api)["vaultVersion"] == V["render"] and w.acct()["dispatchStopped"] is True
        page.get_by_role("button", name="Turn it on again").wait_for(state="hidden", timeout=40_000)

        # the render key: one click, and it is on
        render = make("render")
        enter("render", render)
        until("This key is right")
        page.get_by_role("button", name="Save and activate").click()
        until("The new render key is on", 80)
        try:
            page.get_by_text("Turned on. No job has used it yet").wait_for(timeout=30_000)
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

        # a run that died without a word keeps an old key on; Azure's own record and a new sign-in end it
        with lock:
            slot = w.slot("requests")
            fps = {"old": slot["active"]["keyIdFp"], "new": H("one more")}
            w.use("requests", version=slot["active"]["version"], fp=fps["old"], proof=False)
            w.ledger._finish(w.acct(), [w.k._put(w.ledger._get("keyslot:requests"), retiring=slot["active"], active={**slot["active"], "version": "9" * 32, "keyIdFp": fps["new"]})])
        page.get_by_role("heading", name="An old key waits for a run to end").wait_for(timeout=40_000)
        assert page.get_by_text(RUN["requests"]).first.is_visible() and page.get_by_text("az containerapp job execution show").is_visible()
        held = w.k.read_status(w.api)["keys"][2]["heldBy"][0]
        said = {"id": held["job"] + "/executions/" + held["execution"], "name": held["execution"], "status": "Running", "startTime": held["since"], "endTime": held["since"]}
        page.get_by_label("Azure’s answer").fill(json.dumps(said))
        page.get_by_role("button", name="Check Azure’s answer").click()
        page.get_by_text("Azure says that this run is not over").wait_for()
        page.get_by_label("Azure’s answer").fill(json.dumps({**said, "status": "Failed"}))
        page.get_by_role("button", name="Check Azure’s answer").click()
        page.get_by_role("button", name="I have looked in Azure. This run is over").wait_for()
        shot("5b-a-run-that-died")
        page.get_by_role("button", name="I have looked in Azure. This run is over").click()
        page.get_by_text("That run is over.").wait_for()
        page.get_by_role("heading", name="An old key waits for a run to end").wait_for(state="hidden")
        with lock:
            w.ledger._finish(w.acct(), [w.k._put(w.ledger._get("keyslot:requests"), retiring=None, active=slot["active"])])

        # a saved key that is not wanted after all: two clicks, and "discarded" is not yet "switched off"
        p.service.tidy, tidy = lambda body=None: {"off": 0}, p.service.tidy
        enter("clip", make("clip"))
        until("This key is right")
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("The new clip key is saved").wait_for()
        page.get_by_role("button", name="Discard the new clip key").click()
        page.get_by_role("button", name="Sign in and discard").wait_for()
        shot("6-discard")
        page.get_by_role("button", name="Sign in and discard").click()
        try:
            page.get_by_text("It is not switched off yet").wait_for()
        except Exception:
            shot("stuck")
            raise AssertionError(page.inner_text("main"))
        page.get_by_text("not switched off yet.", exact=True).wait_for(timeout=40_000)
        shot("7-discarded")
        with lock:
            assert tidy({}) == {"off": 1}
        page.get_by_text("The old or discarded clip key is off here").wait_for(timeout=40_000)

        # a save whose answer was lost, and that nobody finds
        p.secrets.fail = OSError()
        enter("clip", make("clip"))
        until("This key is right")
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_role("heading", name="One save is unclear").wait_for(timeout=40_000)
        assert page.get_by_label("New key from Fal").is_disabled()
        shot("8-unclear")
        row = w.row("keypermit:" + w.acct()["keyPermitId"])
        row["usedAt"], row["looks"] = (w.clock() - timedelta(hours=2)).isoformat(), 3
        page.get_by_role("button", name="I have looked in Azure. End it").click(timeout=40_000)
        page.get_by_role("button", name="Sign in and end it").click()
        page.get_by_text("The unclear save is ended").wait_for()
        page.get_by_role("heading", name="One save is unclear").wait_for(state="hidden")

        p.secrets.fail = None
        # Fal refuses the billing key in use: a new one has to check itself
        with lock:
            assert p.client(ROLE_COLLECT).command("record_key_refused", {"version": new}).result == {"noted": True}
        page.get_by_label("Which key").select_option("billing")
        page.get_by_text("a new billing key has to check itself").wait_for(timeout=40_000)
        enter("billing", make("billing"))
        page.get_by_text("Give the end date that Fal shows").first.wait_for()
        page.get_by_label("Ends in Fal on").fill((w.clock() + timedelta(days=28)).date().isoformat())
        enter("billing", make("billing"))
        page.get_by_text("This key is not checked yet").wait_for()
        shot("8a-checks-itself")
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Its first run now checks it").wait_for()

        page.set_viewport_size({"width": 400, "height": 900})
        shot("9-phone")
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
