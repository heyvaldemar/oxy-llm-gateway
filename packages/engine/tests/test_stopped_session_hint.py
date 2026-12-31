"""What the caller of a stopped session is told: that it was stopped, not to retry or open
another one, and to contact the operator. Never how to start a new session, nor who stopped
it: any key of the organization can."""
import uuid

import pytest

from routes import mcp, proxy
from tests.test_provider_error_path import MODEL, gateway  # noqa: F401

SESSION = str(uuid.uuid4())


@pytest.fixture
def stopped(monkeypatch):
    async def context(session_id):
        return {"organization_id": "org-1", "agent_id": str(uuid.uuid4()), "terminated": True}, True

    monkeypatch.setattr(proxy, "_session_context", context)


def _says_it(text: str):
    assert "was stopped" in text and "Do not retry" in text and "do not open a new session" in text
    assert "contact your operator" in text and "operator stopped" not in text.lower()


def test_a_chat_request_in_a_stopped_session(gateway, monkeypatch, stopped):  # noqa: F811
    monkeypatch.setenv("OPENAI_API_KEY", "proof-placeholder")
    g = gateway(200, {})
    r = g.client.post("/v1/chat/completions",
                      headers={"Authorization": "Bearer oxy_live_test", "X-Oxy-Session-Id": SESSION},
                      json={"model": MODEL, "messages": [{"role": "user", "content": "hello"}]})
    assert r.status_code == 410, r.text
    error = r.json()["error"]
    assert error["code"] == "session_terminated"
    _says_it(error["hint"])
    assert "POST /v1/agents" not in r.text and "Create a new session" not in r.text


@pytest.mark.asyncio
async def test_a_tool_call_in_a_stopped_session(stopped):
    with pytest.raises(mcp.ToolCallRefused) as refused:
        await mcp._check_agent_session(SESSION, "org-1")
    assert refused.value.status_code == 410
    _says_it(refused.value.detail["hint"])


def test_the_refusal_of_an_approved_call_says_the_same():
    status, code, _, hint = mcp._CLAIM_REFUSALS["session_killed"]
    assert (status, code) == (410, "session_terminated")
    _says_it(hint)
