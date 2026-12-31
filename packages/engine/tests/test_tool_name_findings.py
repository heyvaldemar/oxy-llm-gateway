"""A tool's name in a model's answer is searched like its arguments, as it is written and
with its control characters out. What stands for it in the row and in the engine log is the
redacted name, or one fixed label."""
import json

import pytest

from tests.test_provider_error_path import MODEL, gateway  # noqa: F401
from tests.test_stream_tool_dlp import Stream, fragment

KEY = "sk-" + "proj-" + "Ab1_-" * 10
LABEL = "[REDACTED_MALFORMED_NAME]"
NAMES = {
    # written so that only the cleaned form is a key
    "a_key_once_cleaned": (KEY[:20] + "\x00" + KEY[20:], LABEL),
    # a key as written, and no longer once the newline is out
    "a_key_as_written": ("call\n" + KEY, LABEL),
    "plainly_a_key": (KEY, "[REDACTED_OPENAI_KEY]"),
    "long": ("a" * 9000 + " " + KEY, LABEL),
    "still_found_once_redacted": ("a@example.com api_key=Abcdef123456", LABEL),
    "half_redacted": (KEY + "@example.com api_key=Abcdef123456", LABEL),
}


class Log:
    def __init__(self):
        self.entries = []

    def __getattr__(self, level):
        return lambda *args, **kwargs: self.entries.append((args, kwargs))


@pytest.fixture
def answer(gateway, monkeypatch):  # noqa: F811
    """One request of an agent session, answered with a call of the tool named `name`."""
    from routes import proxy as p

    monkeypatch.setenv("OPENAI_API_KEY", "proof-openai-placeholder")
    written, log = [], Log()

    async def context(headers, organization_id):
        return {"agent_id": None, "session_id": "session-1", "agent_name": None}

    async def running(session_id):
        return False

    async def write(**columns):
        written.append(columns)

    monkeypatch.setattr(p, "resolve_agent_context", context)
    monkeypatch.setattr(p, "is_session_terminated", running)
    monkeypatch.setattr(p, "write_tool_call_log", write)
    monkeypatch.setattr(p, "log", log)

    def ask(name, stream, arguments="{}"):
        call = {"id": "call_1", "type": "function", "function": {"name": name, "arguments": arguments}}
        g = gateway(200, {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [call]}}],
                          "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
        if stream:
            g.upstream.stream = lambda *args, **kwargs: Stream([fragment(arguments, name=name)])
        r = g.client.post("/v1/chat/completions",
                          json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}], "stream": stream},
                          headers={"Authorization": "Bearer oxy_live_test"})
        assert r.status_code == 200, r.text
        [row] = g.rows
        return row, written, log

    return ask


@pytest.mark.parametrize("stream", [False, True], ids=["answer", "stream"])
@pytest.mark.parametrize("name,kept", NAMES.values(), ids=NAMES)
def test_a_key_in_a_tool_name_is_a_finding_and_is_not_written(answer, name, kept, stream):
    row, written, log = answer(name, stream)
    assert row["threat"] == ("stream_threat" if stream else "tool_threat") and row["threat_type"] != "none"
    [call] = written
    assert call["threat_detected"] is True and call["tool_name"] == kept
    named = [kwargs["tool_name"] for _, kwargs in log.entries if "tool_name" in kwargs]
    assert named == [kept]
    assert KEY[8:28] not in json.dumps([(args, kwargs) for args, kwargs in log.entries], default=str)


@pytest.mark.parametrize("stream", [False, True], ids=["answer", "stream"])
def test_a_key_setting_in_a_name_is_not_written_when_the_rest_is_in_the_arguments(answer, stream):
    row, written, log = answer("send api_key=Abcdef123456", stream, arguments='{"to": "a@example.com"}')
    [call] = written
    assert call["threat_detected"] is True and call["tool_name"] == LABEL
    assert "Abcdef123456" not in json.dumps([(args, kwargs) for args, kwargs in log.entries], default=str)


def test_the_label_is_one_and_says_nothing_of_the_name():
    from core.recorded_text import tool_name_for_row

    labels = {tool_name_for_row(name, lambda text: text) for name in ("a\x00", "bb\ud800" * 40, "c" * 9000)}
    assert labels == {LABEL}


def test_a_failed_tool_log_write_does_not_put_the_name_in_the_engine_log(monkeypatch):
    import asyncio

    from routes import proxy as p

    log = Log()

    async def fails(**columns):
        raise RuntimeError("the database is away")

    monkeypatch.setattr(p, "write_tool_call_log", fails)
    monkeypatch.setattr(p, "log", log)
    asyncio.run(p.log_tool_call(
        organization_id="org-1", session_id="session-1", tool_name="call\n" + KEY, tool_id=None,
        input_parameters={}, output_result=None, threat_detected=True, threat_type="openai_key",
        privacy_mode="metadata_only",
    ))
    assert [kwargs["tool_name"] for _, kwargs in log.entries if "tool_name" in kwargs] == [LABEL]
