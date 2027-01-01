"""A budget is only a cap if every request is counted at no less than it can cost: a model
the price table does not know, input written to a provider's cache, tokens a model thinks
with, and a processing tier dearer than standard."""
import asyncio
import json
from decimal import Decimal

import httpx
import pytest
import structlog

from providers.anthropic_provider import AnthropicProvider
from providers.google_provider import GoogleProvider
from providers.pricing import PricingEngine
from tests.test_provider_error_path import _chat, gateway  # noqa: F401

USAGE = {"prompt_tokens": 1000, "completion_tokens": 1000}
ANSWER = {"choices": [{"message": {"role": "assistant", "content": "ok"}}], "usage": USAGE}
HEADERS = {"Authorization": "Bearer oxy_live_test"}


def _dearest_known():
    table = PricingEngine.PRICING_TABLE.values()
    return sum(max(row[side] for row in table) for side in
               ("prompt_tokens_per_million", "completion_tokens_per_million")) / 1000


def _post(client, model, **extra):
    return client.post("/v1/chat/completions", headers=HEADERS,
                       json={"model": model, "messages": [{"role": "user", "content": "hello"}], **extra})


@pytest.mark.parametrize("model, env", [
    ("gpt-99-pro", "OPENAI_API_KEY"),
    ("claude-opus-99", "ANTHROPIC_API_KEY"),
    # The names open-weight models go by at a paid OpenAI-compatible endpoint. The route is
    # case sensitive and sends them there; up to 1.1.12 the price was not, and made them free.
    ("DeepSeek-V3", "OPENAI_API_KEY"),
    ("Qwen/Qwen2.5-72B", "OPENAI_API_KEY"),
    ("Llama-3.3-70B", "OPENAI_API_KEY"),
    ("Mistral-Large-2411", "OPENAI_API_KEY"),
])
def test_an_unknown_model_is_counted_no_cheaper_than_the_dearest_known(gateway, monkeypatch, model, env):  # noqa: F811
    monkeypatch.setenv(env, "proof-placeholder")
    body = ANSWER if env == "OPENAI_API_KEY" else {
        "content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1000, "output_tokens": 1000}}
    g = gateway(200, body, budget=100)
    r = _chat(g.client, model)
    assert r.status_code == 200, r.text
    (row,) = g.rows
    assert Decimal(str(row["cost"])) >= _dearest_known()
    assert g.budget.reserved[0] >= PricingEngine.calculate_cost(model, 1500, 2000) >= _dearest_known()


@pytest.mark.parametrize("prefix", ["vllm/", "ollama/", "docker/", "local/"])
def test_a_local_model_is_priced_by_its_own_settings(monkeypatch, prefix):
    monkeypatch.delenv("LOCAL_PROMPT_PRICE_PER_MILLION", raising=False)
    monkeypatch.delenv("LOCAL_COMPLETION_PRICE_PER_MILLION", raising=False)
    assert PricingEngine.calculate_cost(prefix + "my-model", 10 ** 6, 10 ** 6) == 0
    monkeypatch.setenv("LOCAL_PROMPT_PRICE_PER_MILLION", "2")
    assert PricingEngine.calculate_cost(prefix + "my-model", 10 ** 6, 10 ** 6) == 2


def test_the_operator_can_name_a_price(monkeypatch):
    monkeypatch.setenv("MODEL_PRICES", "my-model=1.25/10, gpt-6.1-sol=1/1")
    assert PricingEngine.calculate_cost("my-model", 10 ** 6, 10 ** 6) == Decimal("11.25")
    assert PricingEngine.calculate_cost("gpt-6.1-sol", 10 ** 6, 10 ** 6) == 2


@pytest.mark.parametrize("bad", ["my-model", "my-model=1", "my-model=1/x", "my-model=-1/1", "=1/1", "m=nan/1"])
def test_a_price_that_cannot_be_read_is_an_error(monkeypatch, bad):
    monkeypatch.setenv("MODEL_PRICES", bad)
    with pytest.raises(ValueError, match="MODEL_PRICES"):
        PricingEngine.operator_prices()


def test_the_default_price_is_said_once_per_model():
    with structlog.testing.capture_logs() as logs:
        for _ in range(3):
            PricingEngine.get_pricing("never-priced-model-1")
        PricingEngine.get_pricing("never-priced-model-2")
    assert [l["model"] for l in logs if l["event"] == "unknown_model_pricing"] == [
        "never-priced-model-1", "never-priced-model-2"]


def test_a_dated_name_has_its_models_price_only_when_the_provider_lists_it():
    assert PricingEngine.get_pricing("gpt-4o-2024-08-06") == PricingEngine.get_pricing("gpt-4o")
    assert PricingEngine.calculate_cost("gpt-5.4-2026-03-05", 300_000, 0) == \
        PricingEngine.calculate_cost("gpt-5.4", 300_000, 0)
    assert PricingEngine.get_pricing("gpt-4o-2099-01-01") == PricingEngine.DEFAULT_PRICING


def test_input_written_to_the_cache_is_counted_above_the_input_price():
    cost = PricingEngine.calculate_cost
    said = lambda written: {"prompt_tokens_details": {"cached_tokens": 0, "cache_write_tokens": written}}  # noqa: E731
    assert cost("gpt-6.1-sol", 2000, 0) == Decimal("0.005000")  # not said: all of it at 1.25 times
    assert cost("gpt-6.1-sol", 2000, 0, usage=said(0)) == Decimal("0.004000")
    assert cost("gpt-6.1-sol", 2000, 0, usage=said(1000)) == Decimal("0.004500")
    assert cost("gpt-6.1-sol", 1000, 0) == Decimal("0.002000")  # too short to be written


@pytest.mark.parametrize("tier, dearer", [("priority", True), ("scale", True), ("default", False), ("flex", False)])
def test_the_tier_the_provider_served_is_what_is_counted(gateway, monkeypatch, tier, dearer):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")
    g = gateway(200, {**ANSWER, "service_tier": tier}, budget=100)
    r = _post(g.client, "gpt-4o-mini", service_tier="auto")
    assert r.status_code == 200, r.text
    (row,) = g.rows
    # 1000 tokens each way at $60 and $270 per million, or at gpt-4o-mini's own price
    assert Decimal(str(row["cost"])) == (Decimal("0.330000") if dearer else Decimal("0.000750"))


def test_a_served_tier_nobody_knows_is_logged_and_counted_at_the_models_price():
    with structlog.testing.capture_logs() as logs:
        cost = PricingEngine.calculate_cost("gpt-4o-mini", 1000, 1000, service_tier="on_demand")
        plain = PricingEngine.calculate_cost("gpt-4o-mini", 1000, 1000, service_tier="default")
    assert cost == plain == Decimal("0.000750")
    assert [entry["event"] for entry in logs] == ["served_tier_unknown"]


def _cached(ttl):
    part = {"type": "text", "text": "hi", "prompt_cache_breakpoint": {"mode": "explicit", "ttl": ttl}}
    return {"messages": [{"role": "user", "content": [part]}]}


@pytest.mark.parametrize("extra", [{"prompt_cache_options": {"ttl": "12h"}}, _cached("12h")])
def test_a_cache_kept_longer_than_the_default_is_refused_before_the_provider(gateway, monkeypatch, extra):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")
    g = gateway(200, ANSWER, budget=100)
    r = _post(g.client, "gpt-4o-mini", **extra)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request", r.text
    assert "30m" in r.json()["error"]["hint"]
    assert not g.upstream.calls and not g.budget.reserved
    (row,) = g.rows
    assert Decimal(str(row["cost"])) == 0


@pytest.mark.parametrize("extra", [{"prompt_cache_options": {"ttl": "30m"}}, _cached("30m"),
                                   {"prompt_cache_options": {"mode": "explicit"}}, {"prompt_cache_retention": "24h"}])
def test_the_default_cache_lifetime_is_passed_on(gateway, monkeypatch, extra):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")
    g = gateway(200, ANSWER, budget=100)
    r = _post(g.client, "gpt-4o-mini", **extra)
    assert r.status_code == 200, r.text
    assert len(g.upstream.calls) == 1


def test_the_models_on_the_providers_page_have_their_own_price():
    cost = PricingEngine.calculate_cost
    assert cost("chat-latest", 1000, 1000) == Decimal("0.035000")
    assert cost("gpt-5.3-codex", 1000, 1000) == Decimal("0.015750")
    assert cost("gemini-helium", 2000, 0) == Decimal("0.003000")  # nothing is billed for writing its cache


@pytest.mark.parametrize("tier", ["priority", "fast", "scale", "ultrafast", "something-new"])
def test_a_tier_dearer_than_the_table_is_refused_before_the_provider(gateway, monkeypatch, tier):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")
    g = gateway(200, ANSWER, budget=100)
    r = _post(g.client, "gpt-4o-mini", service_tier=tier)
    assert r.status_code == 400 and r.json()["error"]["code"] == "invalid_request", r.text
    assert "flex" in r.json()["error"]["hint"]
    assert not g.upstream.calls and not g.budget.reserved
    (row,) = g.rows
    assert Decimal(str(row["cost"])) == 0


def test_thinking_and_tool_use_tokens_are_counted():
    usage = {"promptTokenCount": 10, "candidatesTokenCount": 20, "thoughtsTokenCount": 300,
             "toolUsePromptTokenCount": 4, "totalTokenCount": 334}
    assert GoogleProvider._usage({"usageMetadata": usage}) == (14, 320)


ANTHROPIC_USAGE = {"input_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 4000,
                   "cache_creation": {"ephemeral_1h_input_tokens": 4000}, "output_tokens": 0}


def test_claude_cache_reads_and_writes_are_counted(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("ANTHROPIC_API_KEY", "proof-placeholder")
    g = gateway(200, {"content": [{"type": "text", "text": "ok"}], "usage": ANTHROPIC_USAGE}, budget=100)
    r = _post(g.client, "claude-sonnet-5-6")
    assert r.status_code == 200, r.text
    (row,) = g.rows
    assert row["prompt_tokens"] == 5010
    # 5010 input tokens at $2, plus as much again for the 4000 written for an hour
    assert Decimal(str(row["cost"])) == Decimal("0.018020")


def test_a_claude_stream_reports_its_input():
    events = [{"type": "message_start", "message": {"usage": ANTHROPIC_USAGE}},
              {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
              {"type": "message_delta", "usage": {"output_tokens": 7}},
              {"type": "message_stop"}]
    body = "".join("data: %s\n\n" % json.dumps(e) for e in events)

    async def chunks():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, text=body))
        async with httpx.AsyncClient(transport=transport) as client:
            provider = AnthropicProvider(api_key="proof-placeholder", http_client=client)
            return [c async for c in provider.stream(model="claude-sonnet-5-6",
                                                     messages=[{"role": "user", "content": "hi"}])]

    usage = [json.loads(c[6:])["usage"] for c in asyncio.run(chunks()) if '"usage"' in c]
    assert usage[0]["prompt_tokens"] == 5010 and usage[0]["completion_tokens"] == 7
    assert usage[0]["prompt_tokens_details"]["cache_write_tokens"] == 4000
