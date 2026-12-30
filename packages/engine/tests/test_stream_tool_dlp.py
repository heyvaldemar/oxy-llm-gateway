"""A streamed answer is scanned after it has been sent, the arguments of its tool
calls and the text of every choice included, and a finding is recorded."""
import json

import pytest

from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

SECRET = "sk-" + "a" * 48
BODY = {"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "stream": True}


def delta(index=0, **fields):
    return {"choices": [{"index": index, "delta": fields}]}


def fragment(arguments, name=None):
    call = {"index": 0, "function": {"arguments": arguments}}
    if name:
        call.update(id="call_1", type="function")
        call["function"]["name"] = name
    return delta(tool_calls=[call])


# The secret arrives in two fragments, neither of which matches on its own.
IN_A_TOOL_CALL = [fragment('{"key": "' + SECRET[:13], name="run_query"), fragment(SECRET[13:] + '"}')]
IN_A_FUNCTION_CALL = [delta(function_call={"name": "run_query", "arguments": '{"key": "' + SECRET[:13]}),
                      delta(function_call={"arguments": SECRET[13:] + '"}'})]
# Two choices take turns: read as one string, the secret is cut in two by the other choice.
IN_A_SECOND_CHOICE = [delta(index=1, content=SECRET[:13]), delta(content="nothing here"),
                      delta(index=1, content=SECRET[13:])]
NOTHING = [fragment('{"query": "SELECT 1"}', name="run_query")]


class Stream:
    is_error = False

    def __init__(self, chunks):
        self.chunks = chunks

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def aiter_lines(self):
        for chunk in self.chunks:
            yield "data: " + json.dumps(chunk)
        yield "data: [DONE]"


@pytest.fixture
def streamed(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-openai-placeholder")

    def ask(chunks):
        g = gateway(200, {})
        g.upstream.stream = lambda *args, **kwargs: Stream(chunks)
        r = g.client.post("/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer oxy_live_test"})
        assert r.status_code == 200, r.text
        [row] = g.rows
        return row["threat"], row["threat_type"]

    return ask


@pytest.mark.parametrize("chunks", [IN_A_TOOL_CALL, IN_A_FUNCTION_CALL], ids=["tool_calls", "function_call"])
def test_a_secret_in_streamed_tool_arguments_is_recorded(streamed, chunks):
    threat, threat_type = streamed(chunks)
    assert threat == "stream_threat" and threat_type != "none"


def test_a_secret_in_a_second_choice_is_recorded(streamed):
    threat, threat_type = streamed(IN_A_SECOND_CHOICE)
    assert threat == "stream_threat" and threat_type != "none"


def test_a_streamed_tool_call_without_a_secret_records_nothing(streamed):
    assert streamed(NOTHING) == ("safe", "none")


# A server that sends no index: each call is told apart by its id. The secret is written with a
# JSON escape, so it reads as itself only once the arguments are parsed or unescaped.
ESCAPED = '{"key": "\\u0073' + SECRET[1:]
NO_INDEX = [delta(tool_calls=[{"id": "call_1", "function": {"name": "first", "arguments": "{}"}}]),
            delta(tool_calls=[{"id": "call_2", "function": {"name": "second", "arguments": ESCAPED + '"}'}}])]
CUT_SHORT = [fragment(ESCAPED, name="run_query")]


@pytest.fixture
def in_a_session(streamed, monkeypatch):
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
    return lambda chunks: (streamed(chunks), logged)


@pytest.mark.parametrize("chunks,name", [(IN_A_TOOL_CALL, "run_query"), (NO_INDEX, "second"),
                                         (CUT_SHORT, "run_query")], ids=["fragments", "no_index", "cut_short"])
def test_a_flagged_streamed_call_is_entered_without_its_arguments(in_a_session, chunks, name):
    (threat, _), logged = in_a_session(chunks)
    [call] = logged
    assert (threat, call["tool_name"], call["session_id"]) == ("stream_threat", name, "session-1")
    assert call["threat_detected"] is True and call["was_blocked"] is False
    assert call["input_parameters"] == {} and call["output_result"] is None


def test_a_clean_streamed_call_is_not_entered(in_a_session):
    assert in_a_session(NOTHING) == (("safe", "none"), [])


# A client assembles by index, whatever a later fragment says its id is.
NEW_ID_MID_CALL = [fragment('{"key": "' + SECRET[:13], name="run_query"),
                   delta(tool_calls=[{"index": 0, "id": "call_2", "function": {"arguments": SECRET[13:] + '"}'}}])]


def test_a_call_is_assembled_by_its_index(in_a_session):
    (threat, _), [call] = in_a_session(NEW_ID_MID_CALL)
    assert (threat, call["tool_name"]) == ("stream_threat", "run_query")


def test_a_secret_in_a_tool_name_is_not_written_down(in_a_session):
    _, [call] = in_a_session([fragment('{"key": "' + SECRET + '"}', name=SECRET)])
    assert SECRET not in call["tool_name"]
