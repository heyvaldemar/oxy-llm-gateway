"""The response cache keeps whole answers, so it follows the organization's privacy mode:
in zero_prompt_logging nothing is written to it and nothing is served from it."""
from types import SimpleNamespace

import fakeredis
import httpx
import pytest

from core import resources
from core.response_cache import ResponseCache
from tests.test_provider_error_path import KEY, MODEL, gateway  # noqa: F401

ANSWER = {"choices": [{"message": {"role": "assistant", "content": "canary-answer"}}],
          "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
BODY = {"model": MODEL, "temperature": 0, "messages": [{"role": "user", "content": "the same question"}]}


@pytest.fixture
def cached(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-openai-placeholder")
    server = fakeredis.FakeServer()
    monkeypatch.setattr(resources, "response_cache",
                        ResponseCache(fakeredis.FakeAsyncRedis(server=server, decode_responses=True)), raising=False)
    g = gateway(200, ANSWER)

    def ask():
        r = g.client.post("/v1/chat/completions", json=BODY, headers={"Authorization": "Bearer oxy_live_test"})
        assert r.status_code == 200, r.text

    with g.client:  # one event loop for every request, as the cache's client needs
        yield SimpleNamespace(
            ask=ask,
            upstream=g.upstream,
            entries=lambda: fakeredis.FakeRedis(server=server).keys("response_cache:*"),
            provider_calls=lambda: len([url for url in g.upstream.calls if "completions" in str(url)]),
        )


@pytest.mark.parametrize("mode", ["metadata_only", "debug_full"])
def test_a_repeated_request_is_answered_from_the_cache(cached, monkeypatch, mode):
    monkeypatch.setitem(KEY, "privacy_mode", mode)
    cached.ask()
    cached.ask()
    assert cached.provider_calls() == 1 and len(cached.entries()) == 1


def test_zero_prompt_logging_writes_nothing_to_the_cache(cached, monkeypatch):
    monkeypatch.setitem(KEY, "privacy_mode", "zero_prompt_logging")
    cached.ask()
    cached.ask()
    assert cached.provider_calls() == 2 and cached.entries() == []


def test_an_entry_made_before_the_switch_is_not_served(cached, monkeypatch):
    cached.ask()
    assert len(cached.entries()) == 1
    monkeypatch.setitem(KEY, "privacy_mode", "zero_prompt_logging")
    cached.ask()
    assert cached.provider_calls() == 2


def test_a_mode_that_cannot_be_read_leaves_the_cache_alone(cached, monkeypatch):
    read = cached.upstream.get

    async def get(url, *args, **kwargs):
        if url.endswith("/organizations"):
            raise httpx.ConnectError("the database is away")
        return await read(url, *args, **kwargs)

    monkeypatch.setitem(KEY, "privacy_mode", None)
    monkeypatch.setattr(cached.upstream, "get", get)
    cached.ask()
    cached.ask()
    assert cached.provider_calls() == 2 and cached.entries() == []
