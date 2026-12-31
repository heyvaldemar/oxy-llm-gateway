"""A local model's streamed request carries what a plain one carries."""
import asyncio

import pytest

from providers.local_provider import (DockerModelRunnerProvider, LocalEndpointProvider,
                                      OllamaProvider, OpenAICompatibleProvider, VLLMProvider)

PROVIDERS = [OllamaProvider, VLLMProvider, DockerModelRunnerProvider,
             OpenAICompatibleProvider, LocalEndpointProvider]
MESSAGES = [{"role": "user", "content": "hi"}]
FIELDS = {
    "max_tokens": 7,
    "temperature": 0.0,
    "top_p": 0.5,
    "stop": ["\n"],
    "response_format": {"type": "json_object"},
    "tools": [{"type": "function", "function": {"name": "look", "parameters": {}}}],
    "tool_choice": "none",
}


class Answer:
    status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [], "usage": {}}

    async def aiter_lines(self):
        yield "data: [DONE]"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class Client:
    sent = None

    async def post(self, url, json=None, **kwargs):
        self.sent = json
        return Answer()

    def stream(self, method, url, json=None, **kwargs):
        self.sent = json
        return Answer()


def sent_by(provider_class, streamed, fields):
    client = Client()
    provider = provider_class("key", client, base_url="http://models.test")

    async def run():
        if not streamed:
            await provider.complete("local/model", MESSAGES, **fields)
            return
        async for _ in provider.stream("local/model", MESSAGES, **fields):
            pass

    asyncio.run(run())
    return {name: value for name, value in client.sent.items() if name != "stream"}


@pytest.mark.parametrize("provider_class", PROVIDERS)
def test_a_streamed_request_sends_what_a_plain_one_sends(provider_class):
    assert sent_by(provider_class, True, FIELDS) == sent_by(provider_class, False, FIELDS)


@pytest.mark.parametrize("provider_class", PROVIDERS)
def test_the_limit_and_temperature_reach_the_server(provider_class):
    sent = sent_by(provider_class, True, FIELDS)
    assert sent["max_tokens"] == 7
    assert sent["temperature"] == 0.0


@pytest.mark.parametrize("provider_class", PROVIDERS)
def test_a_request_without_them_adds_neither(provider_class):
    sent = sent_by(provider_class, True, {})
    assert "max_tokens" not in sent
    assert "temperature" not in sent
