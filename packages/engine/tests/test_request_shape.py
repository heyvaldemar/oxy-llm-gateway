"""
A request whose messages or tools are not lists of objects is refused, and has its row.

Up to 1.1.12 `{"messages": ["x"]}` raised inside the gateway: a 500 with no request_logs row.
What is inside an object is the provider's to judge.
"""
import secrets

import pytest

from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

MODELS = [(MODEL, "OPENAI_API_KEY"), ("claude-3-5-haiku-20241022", "ANTHROPIC_API_KEY"),
          ("gemini-1.5-flash", "GOOGLE_API_KEY")]
USER = {"role": "user", "content": "hello"}

SHAPES = {
    "messages-a-string": {"messages": "hello"},
    "messages-an-object": {"messages": {"role": "user"}},
    "messages-null": {"messages": None},
    "messages-a-number": {"messages": 7},
    "a-message-a-string": {"messages": ["x"]},
    "a-message-null": {"messages": [USER, None]},
    "a-message-a-list": {"messages": [[USER]]},
    "tools-a-string": {"messages": [USER], "tools": "x"},
    "tools-an-object": {"messages": [USER], "tools": {"type": "function"}},
    "a-tool-a-string": {"messages": [USER], "tools": ["x"]},
    "functions-a-string": {"messages": [USER], "functions": "x"},
    "a-function-a-number": {"messages": [USER], "functions": [3]},
}


def _post(g, body):
    return g.client.post("/v1/chat/completions", json=body, headers={"Authorization": "Bearer oxy_live_test"})


def _key(monkeypatch, env):
    monkeypatch.setenv(env, "AIza" + "x" * 35 if env == "GOOGLE_API_KEY" else "proof-" + secrets.token_urlsafe(18))


@pytest.mark.parametrize("model, env", MODELS, ids=["openai", "anthropic", "google"])
@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES.keys())
def test_a_misshapen_request_is_refused_with_a_row(gateway, monkeypatch, model, env, shape):
    _key(monkeypatch, env)
    g = gateway(200, {}, budget=5)
    r = _post(g, {"model": model, **shape})
    assert r.status_code == 400, r.text
    assert r.json()["detail"]["error"]["code"] == "INVALID_REQUEST_SHAPE"
    assert [(row["status"], row["threat_type"], row["cost"]) for row in g.rows] == [("blocked", "invalid_request", 0)]
    assert g.upstream.calls == [] and g.budget.reserved == []


@pytest.mark.parametrize("extra", [{}, {"tools": None, "functions": None}, {"tools": [], "functions": []}],
                         ids=["plain", "null-tools", "empty-tools"])
def test_an_ordinary_request_is_not_refused_for_its_shape(gateway, monkeypatch, extra):
    _key(monkeypatch, "OPENAI_API_KEY")
    g = gateway(200, {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}, budget=5)
    r = _post(g, {"model": MODEL, "messages": [USER], **extra})
    assert r.status_code == 200, r.text
