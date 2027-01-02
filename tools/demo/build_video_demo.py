"""R91: the Build Video demo. Synthetic only; see README.md. Exit 0 ok, 1 the check failed, 2 refused to start."""
import argparse
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
LOOPBACK = ("127.0.0.1", "::1", "localhost")


class Refused(RuntimeError):
    pass


def only_this_computer(patch):
    """Every outgoing connection in this process that is not to this computer is refused."""
    real, real_ex = socket.socket.connect, socket.socket.connect_ex

    def check(address):
        host = address[0] if isinstance(address, tuple) else None
        if host is not None and host not in LOOPBACK:
            raise Refused("the demo may only connect to this computer")
    patch.setattr(socket.socket, "connect", lambda self, a: (check(a), real(self, a))[1])
    patch.setattr(socket.socket, "connect_ex", lambda self, a: (check(a), real_ex(self, a))[1])


def world(folder, patch, shots, seconds, balance):
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend" / "tests"), str(ROOT / "gateway")]
    os.chdir(ROOT / "backend")
    import r53_synthetic as syn
    syn.refuse_cloud_environment(os.environ)
    import test_r184_ledger_writer_service as ws
    import test_r184_protocol_v3 as v3
    patch.setattr(v3, "Clock", ws.NowClock)               # start at the real time, so the page's clock agrees
    return syn, syn.SyntheticStudio(folder, patch, shots=shots, seconds=seconds, balance_usd=balance)


def finishing(studio, patch, folder):
    """5.4: the versions table, queue and storage, and stand-ins for Speech, Translator and the model."""
    import test_r54_part2 as two
    import test_r54_part3 as three
    for k, v in {**three.RATES, **three.SERVICES, "STUDIO_FINISHING_PREVIEW_MICRO": "2000000", "STUDIO_FINISHING_DAILY_MICRO": "20000000"}.items():
        two.ENV[k] = v
    patch.setenv("STUDIO_SEGMENT_LIBRARY", "1")                 # 5.5 (R220)
    films = two.Studio54(studio, patch, Path(folder), film=False)

    class Azure(three.Azure):
        def __call__(self, url, *, headers, body, limit, **before):
            asked = json.loads(body)["response_format"]["json_schema"]["schema"]["required"] if body and b"json_schema" in body else []
            self.answer = ({"name": "Kites in the wind", "about": "Colored kites rise over a quiet beach."} if "name" in asked else {"line": "Shorter words."} if "line" in asked else
                           {"appearances": [{"start_ms": 0, "end_ms": 3000, "position": "bottom-right", "width_percent": 18, "fade_in_ms": 0, "fade_out_ms": 1000, "black_from_ms": None, "black_to_ms": None}]})
            return super().__call__(url, headers=headers, body=body, limit=limit, **before)
    films.azure = Azure()
    return films


def content_check(films, patch):
    """5.5: the content check before work and after it, with a stand-in for Azure that says what the demo is told to."""
    import content_safety as cs
    import long_video_routes as lv
    import test_r55_content_safety as made
    env = {**made.ENV, "STUDIO_SAFETY_SINCE": "2020-01-01T00:00:00+00:00", "STUDIO_SAFETY_ADMIN": __import__("r53_synthetic").ws.OWNER_OID, "STUDIO_SAFETY_PRICES_READ": films.s.clock().date().isoformat(), "STUDIO_SAFETY_DAILY_MICRO": "100000000", "STUDIO_SAFETY_OVERRIDE": "1"}
    for k, v in env.items():
        patch.setenv(k, v)
    films.env.update(env)
    azure, conf = made.Azure(), cs.settings(env)
    store, client = cs.Store(films.table, clock=films.s.clock), cs.Client(conf, lambda: "synthetic", azure)
    patch.setattr(lv, "_safety", lambda project: (store, client, conf))
    from datetime import timedelta
    patch.setattr(cs, "VIEWING", timedelta(hours=20))               # the demo's clock runs about sixty times too fast
    films.says, films.fresh, films.times = "fine", 0, 0
    import fresh_sign_in

    def proven(project, headers):
        if films.fresh < 1:
            raise fresh_sign_in.NotFresh("sign_in_not_new")
        films.fresh -= 1
        films.times += 1
        return films.s.bearers[headers["authorization"]], SimpleNamespace(sign_in_id=f"sign-in {films.times}")
    patch.setattr(fresh_sign_in, "proven_sign_in", proven)

    def inspect(project, sha, frames, sound, seconds, language, said, scene, aside):
        azure.broken = (503, b"") if films.says == "down" else None
        bad = made.BAD.encode() if films.says == "violence" else b""
        try:
            return cs.look_at(sha, [(at, jpeg + bad) for at, jpeg in frames], sound, seconds, language, script=said, scene=scene, aside=aside, project=project, store=store, client=client, conf=conf, listen=lambda data, code: "a kite")
        finally:
            azure.broken = None
    films.also = {"inspect": inspect, "safety": lambda project, items, passed=(): cs.check(items, project=project, store=store, client=client, conf=conf, passed=passed)}


class Demo:
    """The synthetic world behind a small web server on this computer, with its jobs on a fast clock."""

    def __init__(self, folder, patch, *, shots=12, seconds=10, minute=1.0, balance=40, safety=False):
        self.syn, self.studio = world(folder, patch, shots, seconds, balance)
        self.open = {"segments"}                                    # the gateway's own switches: one for each part
        for k in ("STUDIO_WORK_IDS", "STUDIO_MONEY_APART", "STUDIO_FAL_KEYS"):
            patch.setenv(k, "0")
        self.fast = 0                                              # minutes still to pass quickly after a deposit
        self.films = finishing(self.studio, patch, folder)
        self.films.also = {}
        if safety:
            content_check(self.films, patch)
        self.lock, self.minute, self.stopping = threading.RLock(), minute, threading.Event()
        self.studio.collector()
        demo = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _go(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                status, headers, data = demo.answer(self.command, self.path, dict(self.headers), body)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = _go
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, method, path, headers, body):
        project = self.syn.PROJECT

        def reply(doc, status=200):
            return status, {"content-type": "application/json", "cache-control": "no-store"}, json.dumps(doc).encode()
        bearer = {k.lower(): v for k, v in headers.items()}.get("authorization")
        if (method, path) == ("POST", "/projects/demo-owner-token"):
            with self.lock:
                return reply({"token": self.studio.owner_token()})
        if (method, path) == ("POST", "/projects/demo-deposit"):       # $25 more in the synthetic Fal account
            with self.lock:
                self.studio.balance_nano += 25 * 10**9
                self.studio.minutes(1)
                self.fast = 2
            return reply({"ok": True})
        if method == "POST" and path in ("/projects/demo-check-fine", "/projects/demo-check-down", "/projects/demo-check-violence"):
            self.films.says = path.rpartition("-")[2]                 # what the next look at a finished video finds
            return reply({"ok": True})
        if (method, path) == ("POST", "/projects/demo-check-later"):       # the wait before a second attempt is over
            import content_safety
            content_safety.PATIENCE *= 0
            return reply({"ok": True})
        if (method, path) == ("POST", "/projects/demo-sign-in-again"):
            self.films.fresh = 1                                       # good for one step
            return reply({"ok": True})
        if method == "POST" and path.startswith("/projects/demo-parts"):   # 5.5: which parts the server has on, as "-work-amounts-keys"
            on = path.removeprefix("/projects/demo-parts").split("-")
            os.environ.update({"STUDIO_WORK_IDS": "01"["work" in on], "STUDIO_MONEY_APART": "01"["amounts" in on], "STUDIO_FAL_KEYS": "01"["keys" in on]})
            self.open = {"segments", *on}
            return reply({"ok": True})
        if (method, path) == ("GET", "/projects/demo-time"):           # the page's clock follows this one
            return reply({"now": self.studio.clock().isoformat()})
        if path.startswith("/projects/") and "/long-video/" not in path and "/film-" not in path and "/content-overrides" not in path and "/work" not in path and not path.endswith(("/ledger/setup", "/ledger/setup/stop")):          # the rest of Studio, empty
            if bearer != self.syn.OWNER_H["Authorization"]:
                return reply({"detail": "sign in"}, 401)
            if path == "/projects/studio-projects":
                return reply({"projects": [{"id": project, "owner_id": self.studio.bearers[bearer], "name": "Demo project"}]})
            if path.split("?")[0] == f"/projects/{project}/jobs":
                return reply({"jobs": [], "next_after": None})
            return reply({"detail": "not part of the demo"}, 403)
        keep = {k: v for k, v in headers.items() if k.lower() in ("authorization", "content-type", "x-ledger-owner-token", "range")}
        with self.lock:
            got = self.studio.api.request(method, path, headers=keep, content=body or None)
        out = {k: v for k, v in got.headers.items() if k.lower() in ("content-type", "cache-control", "content-range", "accept-ranges", "etag", "content-disposition")}
        return got.status_code, out, self.relayed(method, path, body, got)

    def relayed(self, method, path, body, got):
        """The production gateway's own rules for each answer (its real functions): what Studio really receives."""
        from studio_durable_gateway import app as gateway
        from studio_durable_gateway import money, segments, versions, work
        if got.status_code in (409, 422) and method == "POST":             # a refusal: its fixed code, as in production
            detail = got.json().get("detail")
            code = detail.get("code") if isinstance(detail, dict) and detail.get("code") in gateway.LV_REASON_CODES else None
            return json.dumps({"detail": gateway.REFUSED, **({k: detail[k] for k in ("code", "line", "shot") if k in detail} if code else {}), **(gateway._where(detail.get("where")) if code in ("content_refused", "content_unchecked") else {})}).encode()
        if not 200 <= got.status_code < 300 or path.endswith("/export") or versions.FILE.pattern.fullmatch(path) or versions.VIEWING.pattern.fullmatch(path) or segments.FILE.pattern.fullmatch(path):
            return got.content
        doc = got.json()
        if method == "GET":
            amounts, job = money.ROUTE.pattern.fullmatch(path), next((r for r in work.READS if r.pattern.fullmatch(path)), None)
            if amounts or job:
                return json.dumps(money.read(doc, self.syn.PROJECT, amounts["quote"]) if amounts else work.read(job.name, doc, self.syn.PROJECT)).encode()
            if path.endswith("/film-versions"):
                return json.dumps(versions.only_open(versions.read("lv-version-list", doc), self.open)).encode()
            build, old = gateway.BUILD_ROUTE.pattern.fullmatch(path), gateway.PROMPTS_ROUTE.pattern.fullmatch(path)
            film = next((r for r in (*versions.READS, versions.SERVICES, *segments.READS) if r.pattern.fullmatch(path)), None)
            doc = (gateway._setup_status(doc) if path.endswith("/ledger/setup") else (segments if film.name in segments.NAMES else versions).read(film.name, doc) if film else gateway._prompts(doc, self.syn.PROJECT, old["quote"]) if old else
                   gateway._build_status(doc, self.syn.PROJECT, build["quote"]) if build
                   else gateway._build_list(doc, self.syn.PROJECT))
        else:
            spec = gateway._mutation(method, path, long_video=True, ledger=True, setup=True, film=True, clips=True)
            picture = spec is not None and spec.name in gateway.FILE_ROUTES            # 5.4: the body is the picture itself
            sent = json.loads(body) if body and not picture else None
            if spec is None or (sent is not None and not gateway._payload_ok(spec.name, sent, hosted=True, ledger=True)):
                raise Refused("the production gateway would not relay this")
            doc = gateway._setup_receipt(spec, doc) if spec.name in gateway.SETUP_ROUTES else gateway._long_video_receipt(spec, doc, sent, ledger=True)
        return json.dumps(doc).encode()

    def busy(self):
        """A build is being made, joined or settled: only then does time run fast."""
        rows = self.studio.w.table.rows
        plans = {k[1]: v["state"] for k, v in rows.items() if k[1].startswith("approval:")}
        finals = {k[1].split(":")[1] for k in rows if k[1].startswith("final:")}
        return self.studio.money()[1] > 0 or any(
            state == "active" or (state == "complete" and key.split(":")[1] not in finals) for key, state in plans.items())

    def run_jobs(self):
        idle = 0.0
        while not self.stopping.wait(self.minute):
            with self.lock:
                idle += self.minute
                if any(r["at"] <= self.studio.clock() for r in self.films.queue.rows):
                    self.films.run(services=self.films.azure.services, **self.films.also)
                if self.busy() or self.fast > 0 or idle >= 60:                     # otherwise a real minute takes a minute
                    idle, self.fast = 0.0, max(self.fast - 1, 0)
                    self.studio.minutes(1)

    def close(self):
        self.stopping.set()
        self.server.shutdown()
        self.server.server_close()


def check(folder, patch):
    """One small build over the demo's own web server, then a summary."""
    import urllib.request
    demo = Demo(folder, patch, shots=3, seconds=5)
    s, base = demo.studio, f"http://127.0.0.1:{demo.port}"

    def call(method, path, doc=None, **headers):
        req = urllib.request.Request(base + path, method=method, data=json.dumps(doc).encode() if doc is not None else None,
                                     headers={**demo.syn.OWNER_H, "content-type": "application/json", **headers})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=60) as r:
            return r.read()
    try:
        lv = f"/projects/{demo.syn.PROJECT}/long-video/"
        q = json.loads(call("POST", lv + "quotes", {"model_id": "happywan-720p", "shared_brief": "", "concurrency": 1,
                                                    "shots": [{"prompt": f"demo shot {i}", "duration_s": 5} for i in (1, 2, 3)]}))
        one = lv + "quotes/" + q["quote_id"]
        hold = json.loads(call("POST", one + "/ledger-preview"))
        token = json.loads(call("POST", "/projects/demo-owner-token"))["token"]
        call("POST", one + "/approve", {"quote_digest": q["quote_digest"], "confirm": hold["confirm"], "cutoff": hold["cutoff"]},
             **{"X-Ledger-Owner-Token": token})
        for _ in range(36):
            s.minutes(5)
            b = json.loads(call("GET", one + "/build"))
            if b["phase"] != "rendering" and not b["settling"] and b["phase"] != "finishing":
                break
        video = call("GET", one + "/export") if b["phase"] == "ready" else b""
        out = {"phase": b["phase"], "shots": [x["state"] for x in b["shots"]], "approvals": 1, "sent": s.fal.posts,
               "chargedUsd": int(b["charged_nano"]) / 1e9, "heldUsd": int(b["held_nano"]) / 1e9, "videoBytes": len(video)}
        print(json.dumps(out))
        return 0 if b["phase"] == "ready" and out["heldUsd"] == 0 and b"ftyp" in video[:16] else 1
    finally:
        demo.close()


def serve(folder, patch, shots, balance=40, safety=False):
    def stop(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)                    # leave nothing running behind
    demo = Demo(folder, patch, shots=shots, balance=balance, safety=safety)
    env = {"PATH": os.environ["PATH"], "HOME": folder, "DEMO_CACHE_DIR": str(Path(folder) / "vite")}
    page = subprocess.Popen(["node", str(ROOT / "frontend/e2e/serve-demo-studio.mjs"), str(demo.port)], cwd=ROOT / "frontend",
                            env=env, stdout=subprocess.PIPE, text=True)
    try:
        port = page.stdout.readline().strip()
        if not port.isdigit():
            print("The Studio page did not start. Run `npm ci` in frontend first.", file=sys.stderr)
            return 1
        print(f"Demo Studio: http://127.0.0.1:{port}   (synthetic only; press Ctrl+C to stop)", flush=True)
        demo.run_jobs()
        return 0
    except KeyboardInterrupt:
        return 0
    finally:
        demo.close()
        page.terminate()


def main(argv=None):
    args = argparse.ArgumentParser(description="Build Video demo: synthetic, on this computer only")
    args.add_argument("--check", action="store_true", help="one build without a browser")
    args.add_argument("--shots", type=int, default=12, choices=range(1, 13), metavar="1-12")
    args.add_argument("--balance", type=int, default=40, help="US dollars in the synthetic Fal account")
    args.add_argument("--safety", action="store_true", help="with the content check, answered by a stand-in")
    args = args.parse_args(argv)
    sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "backend" / "tests")]
    logging.disable(logging.CRITICAL)
    import pytest
    patch = pytest.MonkeyPatch()
    cwd = os.getcwd()
    try:
        # first of all, before any product module is loaded
        found = [k for k in os.environ if k.startswith(("AZURE_", "LEDGER_", "STUDIO_FAL", "FAL_", "IDENTITY_", "MSI_", "R184_"))]
        if found:
            print("Refused: cloud, ledger or Fal settings are present: " + ", ".join(sorted(found)), file=sys.stderr)
            return 2
        only_this_computer(patch)
        with tempfile.TemporaryDirectory(prefix="build-video-demo-") as folder:
            return check(folder, patch) if args.check else serve(folder, patch, args.shots, args.balance, args.safety)
    finally:
        patch.undo()
        os.chdir(cwd)


if __name__ == "__main__":
    sys.exit(main())
