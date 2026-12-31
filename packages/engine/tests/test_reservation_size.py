"""The budget reserves for the request's real size and the limit it sets."""
import pytest

from core import resources
from providers import PricingEngine
from routes import proxy
from tests.test_provider_error_path import MODEL, Budget, gateway  # noqa: F401

ANSWER = {"choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}}],
          "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def body(content="hello", **extra):
    return {"model": MODEL, "messages": [{"role": "user", "content": content}], **extra}


class CappedBudget(Budget):
    """Refuses a reservation above the cap, as the real one does on an empty counter."""

    async def reserve_budget(self, project_id, organization_id, amount, budget_limit):
        if amount > budget_limit:
            return {"status": "BUDGET_EXCEEDED", "current_spend": 0}
        return await super().reserve_budget(project_id, organization_id, amount, budget_limit)


@pytest.fixture
def send(gateway, monkeypatch):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")

    def run(request, cap=100):
        g = gateway(200, ANSWER, budget=cap)
        monkeypatch.setattr(resources, "budget_manager", CappedBudget(), raising=False)
        r = g.client.post("/v1/chat/completions", json=request, headers={"Authorization": "Bearer oxy_live_test"})
        return r, resources.budget_manager.reserved, g.upstream.calls
    return run


# ------------------------------------------------------------------ through the request path
@pytest.mark.parametrize("request_body", [
    body(max_tokens=1_000_000),
    body(max_completion_tokens=1_000_000),
    body(max_tokens="1000000"),
    body("word " * 100_000),
])
def test_a_request_that_does_not_fit_is_refused_before_the_provider(send, request_body):
    r, _, calls = send(request_body, cap=0.01)
    assert r.status_code == 402, r.text
    assert calls == []


@pytest.mark.parametrize("request_body, at_least", [
    (body(max_tokens=50_000), (0, 50_000)),
    (body(max_tokens=10_000, n=3), (0, 30_000)),
    (body("x" * 600_000), (150_000, 0)),
    (body([{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]), (48_169, 0)),
    (body([{"type": "file", "file": {"file_id": "file-1"}}]), (50_000, 0)),
])
def test_the_reservation_covers_it(send, request_body, at_least):
    r, reserved, _ = send(request_body)
    assert r.status_code == 200, r.text
    assert reserved[0] >= PricingEngine.calculate_cost(MODEL, *at_least)


def test_a_small_request_is_reserved_as_before(send):
    _, reserved, _ = send(body())
    assert reserved == [PricingEngine.calculate_cost(MODEL, 1500, 2000)]


# ------------------------------------------------------------------ the count itself
def test_tools_count_as_input():
    tools = [{"type": "function", "function": {"name": "f", "description": "d" * 9000}}]
    assert proxy.reserved_tokens("openai", MODEL, body(tools=tools))[0] >= 3000


def test_an_image_counts_flat_not_by_its_bytes():
    parts = [{"type": "image_url", "image_url": {"url": "data:image/png;base64," + "A" * 900_000}}]
    assert proxy.reserved_tokens("openai", "gpt-4o", body(parts))[0] == 1500 + proxy.IMAGE_TOKENS
    assert proxy.reserved_tokens("openai", MODEL, body(parts))[0] == 1500 + proxy.DEAR_IMAGE_TOKENS


def test_a_file_carried_in_the_request_counts_flat_and_by_its_bytes():
    parts = [{"type": "file", "file": {"file_data": "A" * 30_000}}]
    assert 60_000 <= proxy.reserved_tokens("openai", MODEL, body(parts))[0] < 61_000


def test_an_image_or_a_file_inside_another_part_counts_too():
    nested = [{"type": "tool_result", "content": [
        {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
        {"type": "document", "source": {"type": "url", "url": "https://example.com/a.pdf"}}]}]
    tokens = proxy.reserved_tokens("anthropic", "m", body(nested))[0]
    assert tokens == 1500 + proxy.IMAGE_TOKENS + proxy.FILE_TOKENS


def test_images_a_document_holds_count_too():
    picture = {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}}
    document = {"type": "document", "source": {"type": "content", "content": [picture] * 3}}
    for parts in ([document], [{"type": "tool_result", "content": [document]}]):
        tokens = proxy.reserved_tokens("anthropic", "m", body(parts))[0]
        assert tokens == 1500 + 3 * proxy.IMAGE_TOKENS + proxy.FILE_TOKENS


@pytest.mark.parametrize("parts", [
    [{"type": "tool_use", "input": {"type": "image", "note": "x" * 90_000}}],
    [{"type": "text", "text": "hi", "more": {"type": "image_url", "note": "x" * 90_000}}],
    [{"type": "image_url", "image_url": {"url": "https://example.com/a.png"}, "note": "x" * 90_000}],
])
def test_text_beside_or_under_an_image_type_is_still_counted(parts):
    assert proxy.reserved_tokens("anthropic", "m", body(parts))[0] >= 30_000


@pytest.mark.parametrize("provider, extra, output", [
    ("openai", {}, 2000),
    ("openai", {"max_tokens": 10}, 10),
    ("openai", {"max_completion_tokens": 50_000}, 50_000),
    ("openai", {"max_tokens": 100, "n": 3}, 300),
    ("openai", {"max_tokens": 100.9, "n": "2"}, 200),
    ("openai", {"max_tokens": -5}, 2000),
    ("openai", {"max_tokens": "lots"}, 2000),
    ("openai", {"max_tokens": True}, 2000),
    ("openai", {"max_tokens": "inf"}, 2000),
    ("openai", {"max_tokens": 10 ** 400}, 10_000_000),
    ("anthropic", {}, 4096),
    ("anthropic", {"max_tokens": 10, "n": 3}, 10),
    ("anthropic", {"max_completion_tokens": 10}, 4096),  # the adapter does not send it
    ("google", {}, 4096),
    ("ollama", {"max_tokens": 70}, 70),
    ("ollama", {"max_completion_tokens": 70}, 2000),  # nor does a local one
])
def test_the_output_is_the_limit_the_adapter_sends(provider, extra, output):
    assert proxy.reserved_tokens(provider, "m", body(**extra))[1] == output
