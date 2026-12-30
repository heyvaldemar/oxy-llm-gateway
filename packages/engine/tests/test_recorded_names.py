"""A model's name is checked before a request is processed, and names and answers are
made fit for the audit tables before they are written (core/recorded_text).
"""
import asyncio
import base64
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import resources

KEY = {
    "organization_id": "org-1", "project_id": "proj-1", "user_id": "user-1", "key_id": "key-1",
    "budget_limit": 0, "api_key": "oxy_live_test", "plan_tier": "free", "org_paused": False,
    "privacy_mode": "metadata_only", "dlp_mode": "block",
}
SECRET = "ghp_" + "A1b2" * 9  # the shape DLP looks for, put together here
CLEAN = [{"role": "user", "content": "hi"}]
LEAKING = [{"role": "user", "content": "use " + SECRET}]
BAD_NAMES = {
    "nul": ("gpt-4\x00", "gpt-4"),
    "surrogate": ("gpt-4\ud800", "gpt-4"),
    "newline": ("gpt\n-4", "gpt-4"),
    "too_long": ("m" * 513, "m" * 512),
    "null": (None, "unknown"),
    "number": (123, "unknown"),
    "object": ({"name": "gpt-4"}, "unknown"),
    "empty": ("", "unknown"),
}


class Quiet:
    async def incr(self, name):
        return 1

    def __getattr__(self, name):
        async def nothing(*args, **kwargs):
            return None
        return nothing


@pytest.fixture
def proxy(monkeypatch):
    from routes import proxy as p

    refused, recorded, key = [], [], dict(KEY)

    async def caller():
        return key

    async def refusal(**kwargs):
        refused.append(kwargs)

    async def row(**kwargs):
        recorded.append(kwargs)

    async def org_status(org_id):
        return {"status": "active"}

    async def allowed(**kwargs):
        return {"allowed": True}

    monkeypatch.setattr(p, "check_execution_allowed", allowed)
    monkeypatch.setattr(p, "get_user_and_key_from_api_key", lambda: caller())
    monkeypatch.setattr(p, "record_blocked_request", refusal)
    monkeypatch.setattr(p, "record_request", row)
    monkeypatch.setattr(p, "get_org_status", org_status)
    monkeypatch.setattr(resources, "redis", Quiet())
    app = FastAPI()
    app.include_router(p.router)
    client = TestClient(app, raise_server_exceptions=False)

    def post(body):
        # json.dumps escapes a surrogate, as a caller's JSON can; the client's own encoder refuses it.
        return client.post("/v1/chat/completions", content=json.dumps(body),
                           headers={"Authorization": "Bearer oxy_live_test", "Content-Type": "application/json"})

    return SimpleNamespace(post=post, refused=refused, recorded=recorded, key=key)


@pytest.mark.parametrize("sent,kept", BAD_NAMES.values(), ids=BAD_NAMES)
def test_a_bad_model_name_is_refused_with_a_row(proxy, sent, kept):
    r = proxy.post({"model": sent, "messages": CLEAN})
    assert r.status_code == 400
    assert r.json()["error"]["code"] == "invalid_request"
    assert [(x["reason"], x["model"]) for x in proxy.refused] == [("invalid_request", kept)]
    assert proxy.recorded == []


@pytest.mark.parametrize("sent,kept", BAD_NAMES.values(), ids=BAD_NAMES)
def test_a_secret_is_refused_as_one_with_any_model_name(proxy, sent, kept):
    r = proxy.post({"model": sent, "messages": LEAKING})
    assert r.status_code == 451
    assert [(x["model"], x["status"], x["threat"]) for x in proxy.recorded] == [(kept, "blocked", "blocked")]
    assert proxy.refused == []


def test_in_detect_mode_a_finding_with_a_bad_name_has_one_row(proxy):
    proxy.key["dlp_mode"] = "log"
    r = proxy.post({"model": "gpt-4\x00", "messages": LEAKING})
    assert r.status_code == 400
    assert [(x["model"], x["status"], x["threat"]) for x in proxy.recorded] == [("gpt-4", "blocked", "detected")]
    assert proxy.refused == []


@pytest.mark.parametrize("name", [
    "local//srv/models/" + "a-long-directory-name/" * 12 + "model-q4_k_m.gguf",
    "docker/hf.co/bartowski/Llama-3.2-1B-Instruct-GGUF:Q4_K_M",
    "m" * 512,
])
def test_a_long_local_model_name_is_kept_as_it_is(proxy, name):
    r = proxy.post({"model": name, "messages": LEAKING})
    assert r.status_code == 451
    assert [x["model"] for x in proxy.recorded] == [name]


def test_a_request_without_a_model_is_still_gpt_4(proxy):
    r = proxy.post({"messages": LEAKING})
    assert r.status_code == 451
    assert [x["model"] for x in proxy.recorded] == ["gpt-4"]


def test_a_request_refused_before_parsing_has_a_clean_name(proxy, monkeypatch):
    from routes import proxy as p

    monkeypatch.setattr(p.limiter.limiter, "hit", lambda *args, **kwargs: False)
    r = proxy.post({"model": "gpt-4\x00\ud800", "messages": CLEAN})
    assert r.status_code == 429
    assert [x["model"] for x in proxy.refused] == ["gpt-4"]


class Table:
    """The rows written to Supabase, whichever way they are written."""

    def __init__(self):
        self.rows = []

    def table(self, name):
        return self

    def upsert(self, row):
        self.rows.append(row)
        return self

    insert = upsert

    async def execute(self):
        return SimpleNamespace(data=[], status_code=201)


def test_the_row_writer_takes_out_what_postgres_refuses(monkeypatch):
    from core import costs

    db = Table()
    monkeypatch.setattr(resources, "supabase", db)
    monkeypatch.setattr(resources, "budget_manager", None)
    monkeypatch.setenv("OXY_DEBUG_FULL_LOGS", "true")
    asyncio.run(costs.record_request(
        user_id="user-1", project_id="proj-1", organization_id="org-1", api_key_id="key-1",
        model="m\x00" + "x" * 600, provider="openai", status="success", threat="none", threat_type="none",
        prompt_tokens=1, completion_tokens=1, cost=Decimal("0"), subscription_id=None,
        reserved_amount=Decimal("0"), cache_hit=False, privacy_mode="debug_full",
        prompt_text="[]", response_text="line one\nline\x00two\ud800", latency_ms=1,
    ))
    assert db.rows[0]["model"] == ("m" + "x" * 600)[:512]
    assert db.rows[0]["response_snapshot"] == "line one\nline\ufffdtwo?"


@pytest.mark.parametrize("sent,kept", [
    ("search", "search"), ("", "unknown"), (None, "unknown"),
    ("search\x00", "[REDACTED_MALFORMED_NAME]"), ("search\ud800", "[REDACTED_MALFORMED_NAME]"),
    ("\x00", "[REDACTED_MALFORMED_NAME]"),
])
def test_a_tool_name_from_the_model_keeps_its_row(monkeypatch, sent, kept):
    from routes import proxy as p

    db = Table()
    monkeypatch.setattr(resources, "supabase", db)
    asyncio.run(p.log_tool_call(
        organization_id="org-1", session_id="session-1", tool_name=sent, tool_id=None, input_parameters={},
        output_result=None, threat_detected=True, threat_type="github_token", privacy_mode="metadata_only",
    ))
    assert [x["tool_name"] for x in db.rows] == [kept]


def test_a_name_is_read_only_as_far_as_a_row_can_hold():
    from core.recorded_text import clean_name

    assert clean_name("\x00" * 600 + "gpt-4") == ""


@pytest.mark.parametrize("sent", [SECRET, SECRET[:20] + "\x00" + SECRET[20:]], ids=["whole", "split"])
def test_a_tool_name_is_redacted_as_the_row_will_hold_it(monkeypatch, sent):
    from routes import proxy as p

    db = Table()
    monkeypatch.setattr(resources, "supabase", db)
    asyncio.run(p.log_tool_call(
        organization_id="org-1", session_id="session-1", tool_name=sent, tool_id=None, input_parameters={},
        output_result=None, threat_detected=True, threat_type="github_token", privacy_mode="metadata_only",
    ))
    assert db.rows and SECRET not in db.rows[0]["tool_name"] and db.rows[0]["tool_name"] != "unknown"


def long_token():
    """A JSON web token longer than a name the row keeps, put together here."""
    part = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")
    return part({"alg": "HS256", "typ": "JWT"}) + "." + part({"sub": "1", "note": "x" * 600}) + "." + "s1g" * 14


@pytest.mark.parametrize("sent", [long_token(), "a" * 9000 + SECRET], ids=["long_token", "past_the_search"])
def test_a_long_secret_in_a_tool_name_is_not_kept_by_its_start(monkeypatch, sent):
    from routes import proxy as p

    db = Table()
    monkeypatch.setattr(resources, "supabase", db)
    asyncio.run(p.log_tool_call(
        organization_id="org-1", session_id="session-1", tool_name=sent, tool_id=None, input_parameters={},
        output_result=None, threat_detected=True, threat_type="jwt", privacy_mode="metadata_only",
    ))
    assert db.rows and db.rows[0]["tool_name"].startswith("[REDACTED") and len(db.rows[0]["tool_name"]) <= 128


KEY_SHAPED = "sk-" + "proj-" + "Ab1_-" * 10  # found only where nothing runs into its start


@pytest.mark.parametrize("sent", [
    "call\n" + KEY_SHAPED,                                        # the control character sets it apart
    "call\n" + KEY_SHAPED[:20] + "\x00" + KEY_SHAPED[20:],         # set apart by one, split by another
], ids=["set_apart", "set_apart_and_split"])
def test_a_secret_a_control_character_sets_apart_is_not_kept(monkeypatch, sent):
    from routes import proxy as p

    db = Table()
    monkeypatch.setattr(resources, "supabase", db)
    asyncio.run(p.log_tool_call(
        organization_id="org-1", session_id="session-1", tool_name=sent, tool_id=None, input_parameters={},
        output_result=None, threat_detected=True, threat_type="github_token", privacy_mode="metadata_only",
    ))
    assert db.rows and KEY_SHAPED[8:28] not in db.rows[0]["tool_name"]
