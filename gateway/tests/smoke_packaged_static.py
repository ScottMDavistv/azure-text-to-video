"""Smoke-test the packaged Studio gateway in its actual non-root image."""

import asyncio
from html.parser import HTMLParser
import os
from pathlib import Path
from urllib.parse import urlsplit

from studio_durable_gateway.app import create_app

STATIC = Path("/app/static")
CONTENT_TYPES = {".js": b"text/javascript; charset=utf-8", ".css": b"text/css; charset=utf-8"}


class ShellAssets(HTMLParser):
    """Find the same-origin script and stylesheet URLs the browser will load."""

    def __init__(self):
        super().__init__()
        self.paths = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            url = attrs.get("src")
        elif tag == "link" and attrs.get("rel", "").lower() in {"stylesheet", "modulepreload"}:
            url = attrs.get("href")
        else:
            return
        if not url:
            return
        parsed = urlsplit(url)
        if parsed.netloc or parsed.scheme or parsed.query or parsed.fragment:
            raise AssertionError("Studio bundles must use unadorned same-origin paths")
        if (not parsed.path.startswith("/assets/") or "%" in parsed.path
                or any(seg in ("", ".", "..") for seg in parsed.path[1:].split("/"))
                or Path(parsed.path).suffix not in CONTENT_TYPES):
            raise AssertionError("Unexpected Studio bundle URL")
        self.paths.add(parsed.path)


async def request(app, path, method="GET"):
    """Exercise the deployed ASGI router without opening any socket."""
    scope = {
        "type": "http", "http_version": "1.1", "scheme": "https",
        "method": method, "path": path, "raw_path": path.encode("ascii"),
        "root_path": "", "query_string": b"", "headers": [],
        "client": ("127.0.0.1", 10000), "server": ("studio.fixture.test", 443),
    }
    response = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        response.append(message)

    await app(scope, receive, send)
    start = next(message for message in response if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in response
                    if message["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body


async def main():
    if (os.getuid(), os.getgid()) != (10001, 10001):
        raise AssertionError("Run the packaged gateway smoke test as its non-root image user")
    app = create_app()
    if app.durable_mode != "owner-reads":
        raise AssertionError("The smoke test must not enable Studio writes")
    status, _, html = await request(app, "/")
    if status != 200:
        raise AssertionError(f"Expected Studio shell HTTP 200, got {status}")
    shell = ShellAssets()
    shell.feed(html.decode("utf-8"))
    if {Path(path).suffix for path in shell.paths} != set(CONTENT_TYPES):
        raise AssertionError("Studio shell must reference both a local JS bundle and stylesheet")

    async def verify_asset(path):
        code, headers, payload = await request(app, path)
        if code != 200:
            raise AssertionError(f"Studio bundle {path} returned HTTP {code}")
        if headers.get(b"content-type") != CONTENT_TYPES[Path(path).suffix]:
            raise AssertionError(f"Incorrect MIME type for Studio bundle {path}")
        if not payload or payload != (STATIC / path[1:]).read_bytes():
            raise AssertionError(f"Studio bundle {path} differs from the packaged file")

    for path in sorted(shell.paths):
        await verify_asset(path)
    # Lazy-loaded bundles may not appear in the HTML, but must still be served.
    bundles = {
        "/" + p.relative_to(STATIC).as_posix()
        for p in (STATIC / "assets").rglob("*")
        if p.is_file() and p.suffix in CONTENT_TYPES
    }
    for path in sorted(bundles - shell.paths):
        await verify_asset(path)

    missing, _, _ = await request(app, "/assets/does-not-exist-static-smoke.js")
    write, _, _ = await request(
        app, "/projects/22222222-2222-4222-8222-222222222222/jobs", "POST",
    )
    if (missing, write) != (404, 405):
        raise AssertionError("Missing assets or owner-read write boundary regressed")
    print(f"Non-root gateway static smoke passed ({len(bundles | shell.paths)} bundles).")


if __name__ == "__main__":
    asyncio.run(main())
