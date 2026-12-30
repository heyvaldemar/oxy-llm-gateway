"""A local model's streamed answer reaches the client as server-sent events: each
ends with a blank line, which is what a client reads them by."""
import asyncio
import json

import httpx
import pytest

from providers.local_provider import (DockerModelRunnerProvider, OllamaProvider, OpenAICompatibleProvider,
                                      VLLMProvider)


def _event(text):
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": text}}]}) + "\n\n"


UPSTREAM = (_event("one ") + _event("two ") + _event("three") + "data: [DONE]\n\n").encode()


def _events(raw):
    """The data of each event as the SSE specification reads it: a blank line
    dispatches an event, and the data lines before it are one event's data."""
    events, data = [], []
    for line in raw.split("\n"):
        if not line:
            if data:
                events.append("\n".join(data))
                data = []
        elif line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
    return events


def _relayed(provider, upstream):
    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=upstream))
        async with httpx.AsyncClient(transport=transport) as client:
            stream = provider("placeholder", client, base_url="http://upstream").stream(
                model="m", messages=[{"role": "user", "content": "hi"}])
            return "".join([chunk async for chunk in stream])

    return asyncio.run(run())


@pytest.mark.parametrize("provider", [OllamaProvider, VLLMProvider, DockerModelRunnerProvider,
                                      OpenAICompatibleProvider])
def test_each_event_of_a_local_stream_arrives_as_one_event(provider):
    events = _events(_relayed(provider, UPSTREAM))
    assert len(events) == 4 and events[-1] == "[DONE]"
    assert [json.loads(e)["choices"][0]["delta"]["content"] for e in events[:-1]] == ["one ", "two ", "three"]


def test_a_bare_line_from_ollama_is_an_event_of_its_own():
    assert _events(_relayed(OllamaProvider, b'{"a": 1}\n{"b": 2}\n')) == ['{"a": 1}', '{"b": 2}']
