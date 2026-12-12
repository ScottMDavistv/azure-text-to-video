"""Exercise the compiled browser allowlist in real Chromium over loopback.

Run with Python Playwright and CHROMIUM_TEST_BIN, passing the compiled ARM JSON.
A tiny HTTP fixture models the policy. This neither runs nor validates Azure
Container Apps itself. No app, Microsoft sign-in, or provider is contacted.
"""

import json
import os
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread

from playwright.sync_api import sync_playwright


@contextmanager
def serve(handler, port=0):
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://localhost:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class LocalPage(Quiet):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<!doctype html><title>Offline CORS fixture</title>")


def fixture(policy):
    seen = []

    class Api(Quiet):
        def reply(self, status, body=b"", headers=None):
            self.send_response(status)
            if policy and self.headers.get("Origin") in policy["allowedOrigins"]:
                self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
                if policy["allowCredentials"]:
                    self.send_header("Access-Control-Allow-Credentials", "true")
                self.send_header("Access-Control-Expose-Headers", ", ".join(policy["exposeHeaders"]))
                if self.command == "OPTIONS":
                    for key, field in (("Methods", "allowedMethods"), ("Headers", "allowedHeaders")):
                        self.send_header(f"Access-Control-Allow-{key}", ", ".join(policy[field]))
                    self.send_header("Access-Control-Max-Age", str(policy["maxAge"]))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            seen.append(("OPTIONS", self.path))
            self.reply(204)

        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            seen.append(("POST", self.path, self.headers.get("Cookie") is not None))
            self.reply(503, b'{"detail":{"code":"studio_intake_paused"}}',
                       {"Content-Type": "application/json"})

        def do_PUT(self):
            seen.append(("PUT", self.path))
            self.reply(405)

        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Cookie") is not None))
            if self.path == "/export":
                if (self.headers.get("Authorization"), self.headers.get("Range"),
                        self.headers.get("If-Range")) != ('Bearer dummy', 'bytes=0-2', '"fixture"'):
                    self.reply(400)
                    return
                self.reply(206, b"abc", {"Accept-Ranges": "bytes", "Content-Range": "bytes 0-2/6",
                                          "ETag": '"fixture"', "X-Not-Exposed": "fixture"})
            else:
                self.reply(200, b"healthy")

    return Api, seen


FETCH = """async ({base, path, options}) => {
    try {
        const r = await fetch(base + path, {...options, credentials: 'omit', redirect: 'error'});
        return [r.status, await r.text(), r.headers.get('Accept-Ranges'),
                r.headers.get('Content-Range'), r.headers.get('ETag'),
                r.headers.get('X-Not-Exposed')];
    } catch (_) {
        return ['blocked'];
    }
}"""


def run(arm, chromium):
    # The static tests verify how ARM selects the policy. The fixture runs both
    # possible policy outputs without implying the ARM engine ran locally.
    policy = json.loads(Path(arm).read_text())["variables"]["browserCorsPolicy"]
    with serve(LocalPage, 5173) as approved, serve(LocalPage) as other, sync_playwright() as p:
        with p.chromium.launch(executable_path=chromium, args=[
            "--no-sandbox", "--disable-background-networking", "--no-first-run", "--disable-component-update",
            "--no-proxy-server", "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
        ]) as browser:
            ctx = browser.new_context(service_workers="block")
            page = ctx.new_page()

            def request(base, path, **opts):
                return page.evaluate(FETCH, {"base": base, "path": path, "options": opts})

            post = {"method": "POST", "headers": {"Content-Type": "application/json"}, "body": "{}"}
            off, refused = fixture(None)
            with serve(off) as base:
                page.goto(approved)
                assert request(base, "/health") == ["blocked"]
                assert request(base, "/preview", **post) == ["blocked"]
                assert ("OPTIONS", "/preview") in refused
                assert not any(call[0] == "POST" for call in refused)
                print("PASS: default off; approved page cannot read or send preflighted write")

            on, seen = fixture(policy)
            with serve(on) as base:
                ctx.add_cookies([{"name": "fixture", "value": "not-sent", "url": base}])
                assert request(base, "/health")[:2] == [200, "healthy"]
                for path in ("/preview", "/mint"):
                    answer = request(base, path, **post)
                    assert (answer[0], json.loads(answer[1])) == (503, {"detail": {"code": "studio_intake_paused"}})
                    assert ("OPTIONS", path) in seen and ("POST", path, False) in seen
                print("PASS: exact localhost origin reads health and paused-intake 503; no cookie")

                ranged = {"Authorization": "Bearer dummy", "Range": "bytes=0-2", "If-Range": '"fixture"'}
                assert request(base, "/export", headers=ranged) == [
                    206, "abc", "bytes", "bytes 0-2/6", '"fixture"', None]
                assert ("OPTIONS", "/export") in seen and ("GET", "/export", False) in seen
                print("PASS: approved headers and Range metadata are readable; unlisted header stays hidden")

                assert request(base, "/not-allowed", method="PUT", headers=post["headers"]) == ["blocked"]
                assert request(base, "/not-allowed", method="POST", headers={"X-Unlisted": "fixture"}) == ["blocked"]
                assert not any(method in {"PUT", "POST"} and path == "/not-allowed" for method, path, *_ in seen)
                print("PASS: unlisted method and request header blocked")

                page.goto(other)
                assert request(base, "/health") == ["blocked"]
                assert request(base, "/wrong-origin", **post) == ["blocked"]
                assert ("OPTIONS", "/wrong-origin") in seen
                assert not any(call[:2] == ("POST", "/wrong-origin") for call in seen)
                print("PASS: alternate localhost port cannot read or send preflighted write")


if __name__ == "__main__":
    run(sys.argv[1], os.environ["CHROMIUM_TEST_BIN"])
