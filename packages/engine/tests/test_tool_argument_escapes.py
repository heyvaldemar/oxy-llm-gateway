"""A secret written with a JSON escape in a tool call's arguments is found and not
returned, whether the arguments parse or not."""
import json
import re

import pytest

from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

SECRET = "sk-" + "a" * 48
SPELLED = "\\u0073" + SECRET[1:]  # the first letter written as a JSON escape
CASES = {
    "not_json": '{"key": "%s",}' % SPELLED,
    "cut_short": '{"key": "%s' % SPELLED,
    "key_given_twice": '{"key": "%s", "key": "x"}' % SPELLED,
    "after_a_backspace": '{"key": "\\bsk-svcacct-%s",}' % ("a" * 48),
    "after_a_form_feed": '{"key": "\\fsk-svcacct-%s",}' % ("a" * 48),
}


def read(text):
    """The text as whoever reads its escapes sees it."""
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), text)


@pytest.fixture
def returned(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-openai-placeholder")

    def ask(arguments):
        call = {"id": "call-1", "type": "function", "function": {"name": "run_query", "arguments": arguments}}
        g = gateway(200, {"id": "x", "object": "chat.completion", "model": MODEL,
                          "choices": [{"index": 0, "finish_reason": "tool_calls",
                                       "message": {"role": "assistant", "content": None, "tool_calls": [call]}}],
                          "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
        r = g.client.post("/v1/chat/completions",
                          json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}]},
                          headers={"Authorization": "Bearer oxy_live_test"})
        assert r.status_code == 200, r.text
        return r.json()["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]

    return ask


@pytest.mark.parametrize("arguments", CASES.values(), ids=CASES.keys())
def test_an_escaped_secret_is_not_returned(returned, arguments):
    assert "a" * 40 in arguments  # it is there to be found
    assert "a" * 40 not in read(returned(arguments))


def test_arguments_without_a_secret_are_returned_as_they_came(returned):
    arguments = '{"note": "caf\\u00e9",'
    assert returned(arguments) == arguments


def test_the_log_of_a_flagged_call_does_not_keep_the_secret(returned, monkeypatch):
    from routes import proxy as p
    logged = []

    async def context(headers, organization_id):
        return {"agent_id": None, "session_id": "session-1", "agent_name": None}

    async def running(session_id):
        return False

    async def log_tool_call(**kwargs):
        logged.append(kwargs)

    monkeypatch.setattr(p, "resolve_agent_context", context)
    monkeypatch.setattr(p, "is_session_terminated", running)
    monkeypatch.setattr(p, "log_tool_call", log_tool_call)
    returned('{"note": "kept", "key": "%s"}' % SPELLED)
    returned(CASES["not_json"])
    assert [SECRET in read(call["input_parameters"]) for call in logged] == [False, False]
    assert "kept" in logged[0]["input_parameters"]
