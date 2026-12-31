"""A streamed answer is costed from what the provider says it used.

OpenAI says it only when asked (`stream_options.include_usage`), in one more chunk with no
choices. Without it the gateway estimated from the visible text, which leaves out the tokens a
model spends reasoning. The gateway asks for it, and a client that did not ask does not get the
extra chunk.
"""
import json

import httpx
import pytest
import structlog

from core import resources
from tests.test_provider_error_path import MODEL, Upstream, _openai_key, gateway  # noqa: F401

USAGE = {"prompt_tokens": 11, "completion_tokens": 900, "total_tokens": 911}
# What some OpenAI-compatible servers send first: no choices, and no usage either.
FIRST = {"id": "x", "object": "chat.completion.chunk", "choices": []}
SAID = {"id": "x", "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]}
USED = {"id": "x", "object": "chat.completion.chunk", "choices": [], "usage": USAGE}


class Server(Upstream):
    """Answers a stream as OpenAI does: the usage chunk only when the request asks for it."""

    def __init__(self, refusal=None):
        super().__init__(200, {})
        self.refusal, self.sent = refusal, []

    def stream(self, method, url, **kwargs):
        def answer(request):
            sent = json.loads(request.content)
            self.sent.append(sent)
            if self.refusal and "stream_options" in sent:
                return httpx.Response(400, json={"error": {"message": self.refusal}})
            asked = (sent.get("stream_options") or {}).get("include_usage")
            chunks = [FIRST, SAID] + ([USED] if asked else [])
            text = "".join("data: %s\n\n" % json.dumps(c) for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=text.encode(), headers={"content-type": "text/event-stream"})

        return httpx.AsyncClient(transport=httpx.MockTransport(answer)).stream(method, url, **kwargs)


@pytest.fixture
def stream(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", _openai_key())

    def run(server=None, **extra):
        g = gateway(200, {})
        server = server or Server()
        monkeypatch.setattr(resources, "http_client", server)
        r = g.client.post("/v1/chat/completions", headers={"Authorization": "Bearer oxy_live_test"},
                          json={"model": MODEL, "stream": True,
                                "messages": [{"role": "user", "content": "hello"}], **extra})
        assert r.status_code == 200, r.text
        chunks = [json.loads(line[6:]) for line in r.text.splitlines()
                  if line.startswith("data: ") and line != "data: [DONE]"]
        return chunks, server, g.rows[-1]
    return run


def test_the_cost_comes_from_the_provider_and_the_extra_chunk_stays_here(stream):
    chunks, server, row = stream()
    assert server.sent[0]["stream_options"] == {"include_usage": True}
    assert (row["prompt_tokens"], row["completion_tokens"]) == (11, 900)
    assert chunks == [FIRST, SAID]


def test_a_client_that_asked_for_usage_gets_the_chunk(stream):
    chunks, _, row = stream(stream_options={"include_usage": True})
    assert chunks == [FIRST, SAID, USED]
    assert row["completion_tokens"] == 900


def test_the_clients_other_options_stay(stream):
    chunks, server, row = stream(stream_options={"include_usage": False, "include_obfuscation": False})
    assert server.sent[0]["stream_options"] == {"include_usage": True, "include_obfuscation": False}
    assert chunks == [FIRST, SAID] and row["completion_tokens"] == 900


@pytest.mark.parametrize("flag", ["false", "true", 0, 1])
def test_only_a_boolean_true_is_the_client_asking(stream, flag):
    chunks, server, row = stream(stream_options={"include_usage": flag})
    assert server.sent[0]["stream_options"]["include_usage"] is True
    assert chunks == [FIRST, SAID] and row["completion_tokens"] == 900


def test_a_server_that_does_not_know_the_option_is_asked_without_it(stream):
    chunks, server, row = stream(Server(refusal="Unrecognized request argument: stream_options"))
    assert ["stream_options" in sent for sent in server.sent] == [True, False]
    assert chunks == [FIRST, SAID]
    assert row["status"] == "success" and row["completion_tokens"] >= 1


def test_a_server_of_your_own_that_refuses_without_naming_the_option_still_works(stream, monkeypatch):
    monkeypatch.setenv("OPENAI_API_BASE", "http://models.internal.test/v1")
    chunks, server, row = stream(Server(refusal="Bad Request"))
    assert ["stream_options" in sent for sent in server.sent] == [True, False]
    assert chunks == [FIRST, SAID] and row["status"] == "success"


def test_openai_itself_is_not_asked_twice_for_another_error(stream):
    chunks, server, row = stream(Server(refusal="The model does not exist"))
    assert len(server.sent) == 1 and row["status"] == "error"


def test_a_stream_with_no_usage_is_logged_without_its_text(stream):
    with structlog.testing.capture_logs() as logs:
        stream(Server(refusal="Unrecognized request argument: stream_options"))
    (said,) = [entry for entry in logs if entry["event"] == "stream_usage_missing"]
    assert set(said) == {"event", "log_level", "model", "project_id"} and said["log_level"] == "warning"


def test_a_stream_with_usage_is_not(stream):
    with structlog.testing.capture_logs() as logs:
        stream()
    assert not [entry for entry in logs if entry["event"] == "stream_usage_missing"]
