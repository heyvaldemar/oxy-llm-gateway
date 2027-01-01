"""A streamed answer has its request_logs row, and its reservation is settled,
however the stream ends: read to the end, stopped by the kill switch, or left
by the client after the first chunk or before it."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import ClientDisconnect

from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

BODY = json.dumps({"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "stream": True}).encode()
CHUNK = {"choices": [{"index": 0, "delta": {"content": "twelve chars"}}]}


class Stream:
    """The provider's stream: a chunk, then "done", a generation that "goes_on",
    or a connection that "breaks"."""

    is_error = False

    def __init__(self, then="done", first=CHUNK):
        self.then, self.first = then, first

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def aiter_lines(self):
        if self.first is not None:
            yield "data: " + json.dumps(self.first)
        if self.then == "breaks":
            raise httpx.ReadError("the connection was reset")
        if self.then == "goes_on":
            await asyncio.sleep(3600)
        yield "data: [DONE]"


@pytest.fixture
def streaming(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-openai-placeholder")

    def make(then="done", middleware=False, first=CHUNK):
        g = gateway(200, {}, budget=5)
        g.upstream.stream = lambda *args, **kwargs: Stream(then, first)
        if middleware:
            async def passthrough(request, call_next):
                return await call_next(request)
            g.client.app.middleware("http")(passthrough)
        return g

    return make


async def _leave(app, when):
    """One request over ASGI by a client that goes away: "after_first_chunk",
    "at_done" (as soon as it has [DONE]) or "before_the_stream" (the connection
    is gone when the answer starts)."""
    request = [{"type": "http.request", "body": BODY, "more_body": False}]
    gone = asyncio.Event()

    async def receive():
        if request:
            return request.pop(0)
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if when == "before_the_stream" and message["type"] == "http.response.start":
            raise OSError("connection lost")
        body = message.get("body") if message["type"] == "http.response.body" else None
        if body and (when != "at_done" or b"[DONE]" in body):
            gone.set()

    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.4" if when == "before_the_stream" else "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http", "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions", "query_string": b"", "root_path": "", "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
        "headers": [(b"host", b"testserver"), (b"authorization", b"Bearer oxy_live_test"),
                    (b"content-type", b"application/json"), (b"content-length", str(len(BODY)).encode())],
    }
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=5)
    except (OSError, ClientDisconnect):
        pass
    await asyncio.sleep(0.05)


def _settled(g):
    [row] = g.rows
    assert row["reserved_amount"] == g.budget.reserved[0] > 0
    return SimpleNamespace(**row)


def _ask(g):
    return g.client.post("/v1/chat/completions", content=BODY, headers={"Authorization": "Bearer oxy_live_test"})


@pytest.mark.parametrize("middleware", [False, True])
def test_a_client_that_leaves_mid_stream_has_a_row(streaming, middleware):
    g = streaming("goes_on", middleware=middleware)
    asyncio.run(_leave(g.client.app, "after_first_chunk"))
    row = _settled(g)
    assert (row.status, row.threat_type, row.completion_tokens) == ("interrupted", "client_disconnected", 3)
    assert row.cost == row.reserved_amount  # cut short with no usage: nothing is given back


def test_a_client_gone_before_the_stream_starts_has_a_row_and_costs_nothing(streaming):
    g = streaming()
    asyncio.run(_leave(g.client.app, "before_the_stream"))
    row = _settled(g)
    assert (row.status, row.threat_type, row.cost, row.prompt_tokens) == ("interrupted", "client_disconnected", 0, 0)


def test_a_stream_the_kill_switch_stops_has_a_row(streaming, monkeypatch):
    from routes import proxy as p

    async def context(headers, organization_id):
        return {"agent_id": None, "session_id": "session-1", "agent_name": None}

    async def terminated(session_id):
        return True

    monkeypatch.setattr(p, "resolve_agent_context", context)
    monkeypatch.setattr(p, "is_session_terminated", terminated)
    g = streaming("goes_on")
    r = _ask(g)
    assert r.status_code == 200 and r.text.endswith("data: [DONE]\n\n")
    row = _settled(g)
    assert (row.status, row.threat_type, row.completion_tokens) == ("interrupted", "session_killed", 3)
    assert row.cost == row.reserved_amount


def test_a_stream_read_to_the_end_has_one_row(streaming):
    g = streaming()
    assert _ask(g).status_code == 200
    row = _settled(g)
    assert (row.status, row.threat_type, row.response_text) == ("success", "none", "twelve chars")
    assert 0 < row.cost < row.reserved_amount


def test_usage_the_provider_reported_is_what_a_cut_stream_costs(streaming):
    from providers.pricing import PricingEngine

    reported = {**CHUNK, "usage": {"prompt_tokens": 7, "completion_tokens": 9}}
    g = streaming("goes_on", first=reported)
    asyncio.run(_leave(g.client.app, "after_first_chunk"))
    row = _settled(g)
    assert row.cost == PricingEngine.calculate_cost(MODEL, 7, 9) < row.reserved_amount


def test_an_answer_that_breaks_off_is_charged_and_scanned(streaming):
    secret = {"choices": [{"index": 0, "delta": {"content": "sk-" + "a" * 48}}]}
    g = streaming("breaks", first=secret)
    assert "stream_interrupted" in _ask(g).text
    row = _settled(g)
    assert (row.status, row.threat, row.completion_tokens) == ("error", "stream_threat", 12)
    assert row.threat_type != "none" and row.cost == row.reserved_amount


def test_a_stream_that_breaks_before_any_output_keeps_its_reservation(streaming):
    # The provider accepted the request and the connection broke: it may bill for it. Up to
    # 1.1.12 the reservation came back (core/provider_failure.py).
    g = streaming("breaks", first=None)
    assert "stream_interrupted" in _ask(g).text
    row = _settled(g)
    assert (row.status, row.threat, row.threat_type, row.completion_tokens) == ("error", "safe", "no_answer", 0)
    assert row.cost == row.reserved_amount


@pytest.mark.parametrize("slow", ["provider_close", "kill_switch_read"])
def test_a_client_that_closes_at_done_has_read_the_whole_answer(streaming, monkeypatch, slow):
    from routes import proxy as p

    async def put_away(self, *exc):
        await asyncio.sleep(0.002)
        return False

    async def context(headers, organization_id):
        return {"agent_id": None, "session_id": "session-1", "agent_name": None}

    async def terminated(session_id):
        await asyncio.sleep(0.001)  # one Redis round trip
        return False

    if slow == "provider_close":
        monkeypatch.setattr(Stream, "__aexit__", put_away)
    else:
        monkeypatch.setattr(p, "resolve_agent_context", context)
        monkeypatch.setattr(p, "is_session_terminated", terminated)
    g = streaming()
    asyncio.run(_leave(g.client.app, "at_done"))
    row = _settled(g)
    assert (row.status, row.threat_type) == ("success", "none")
    assert 0 < row.cost < row.reserved_amount


def test_a_provider_connection_that_fails_to_close_leaves_a_finished_answer_a_success(streaming, monkeypatch):
    async def reset(self, *exc):
        raise httpx.ReadError("the connection was reset")

    monkeypatch.setattr(Stream, "__aexit__", reset)
    g = streaming()
    text = _ask(g).text
    assert text.endswith("data: [DONE]\n\n") and "stream_interrupted" not in text
    row = _settled(g)
    assert (row.status, row.threat_type) == ("success", "none")
    assert 0 < row.cost < row.reserved_amount


def test_nothing_is_forwarded_after_done(streaming, monkeypatch):
    from providers.openai_provider import OpenAIProvider

    async def goes_past_the_end(self, model, messages, **kwargs):
        yield "data: " + json.dumps(CHUNK) + "\n\n"
        yield "data: [DONE]\n\n"
        yield "data: after the end\n\n"

    monkeypatch.setattr(OpenAIProvider, "stream", goes_past_the_end)
    g = streaming()
    assert _ask(g).text.endswith("data: [DONE]\n\n")
    row = _settled(g)
    assert (row.status, row.response_text) == ("success", "twelve chars")
