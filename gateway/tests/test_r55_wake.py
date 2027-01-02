"""Release 5.5 (R238): Studio wakes the API at the moment it starts itself."""
import asyncio

import pytest

from studio_durable_gateway import app as durable


class Upstream:
    def __init__(self):
        self.wakes = 0

    def wake(self):
        self.wakes += 1


def start(monkeypatch, tmp_path, environ, binding=("o", "p")):
    monkeypatch.setattr(durable, "_durable_binding", lambda env: ("synthetic", binding))
    (tmp_path / "index.html").write_text("<!doctype html><title>x</title>")
    up = Upstream()
    gate = durable.DurableOwnerGateway(environ=environ, static_root=str(tmp_path), upstream=up)
    sent, messages = [], [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]

    async def go():
        async def receive():
            await asyncio.sleep(0.02)
            return messages.pop(0)

        async def send(m):
            sent.append(m["type"])
        await gate({"type": "lifespan"}, receive, send)
    asyncio.run(go())
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    return up.wakes


@pytest.mark.parametrize("value,binding,wakes", [("true", ("o", "p"), 1), (None, ("o", "p"), 0), ("1", ("o", "p"), 0), ("true", None, 0)])
def test_one_wake_for_each_start_and_only_when_switched_on(monkeypatch, tmp_path, value, binding, wakes):
    assert start(monkeypatch, tmp_path, {} if value is None else {"STUDIO_WAKE_API_AT_START": value}, binding) == wakes
