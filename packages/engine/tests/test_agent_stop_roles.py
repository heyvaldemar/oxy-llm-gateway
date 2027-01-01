"""Any member stops an agent; an owner or admin lets it run again, and the log says who stopped it.

Up to 1.1.12 a member with the developer role could resume an agent someone else
had paused, and a stop from the dashboard (kill, kill all) left no row in the
administrator's log, which only POST /v1/agent-sessions/{id}/kill wrote.
"""
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import resources
from routes import agents

SESSIONS = [{"id": "11111111-1111-1111-1111-111111111111"}, {"id": "22222222-2222-2222-2222-222222222222"}]


class Table:
    """Every query succeeds and returns two rows; what changed is recorded."""

    def __init__(self, writes, name):
        self.writes, self.name = writes, name

    def __getattr__(self, method):
        def step(*args, **kwargs):
            if method in ("update", "insert", "delete"):
                self.writes.append((self.name, method))
            return self
        return step

    async def execute(self):
        return SimpleNamespace(data=list(SESSIONS))


class Http:
    def __init__(self):
        self.posts = []

    async def post(self, url, headers=None, json=None, **kwargs):
        self.posts.append((url, json))


@pytest.fixture
def engine(monkeypatch):
    writes, http = [], Http()
    monkeypatch.setattr(resources, "supabase", SimpleNamespace(table=lambda name: Table(writes, name)))
    monkeypatch.setattr(resources, "http_client", http)

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(agents, "cache_agent_status", nothing)
    monkeypatch.setattr(agents, "mark_session_terminated", nothing)

    def request(role, method, path, body=None):
        app = FastAPI()
        app.include_router(agents.router)
        app.dependency_overrides[agents.get_user_and_org_from_jwt] = lambda: {
            "user_id": "user-1", "organization_id": "org-1", "role": role}
        return TestClient(app).request(method, path, json=body)

    def logged():
        return [body for url, body in http.posts if url.endswith("/rest/v1/admin_audit_logs")]

    return SimpleNamespace(request=request, writes=writes, logged=logged)


@pytest.mark.parametrize("role", ["developer", "viewer"])
def test_a_member_below_admin_does_not_resume(engine, role):
    r = engine.request(role, "POST", "/v1/agents/a1/resume")
    assert r.status_code == 403, r.text
    assert engine.writes == []


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_an_owner_or_admin_resumes(engine, role):
    r = engine.request(role, "POST", "/v1/agents/a1/resume")
    assert r.status_code == 200, r.text
    assert engine.writes == [("agents", "update")]


@pytest.mark.parametrize("path", ["/v1/agents/a1/pause"])
def test_any_member_stops_an_agent(engine, path):
    r = engine.request("developer", "POST", path)
    assert r.status_code == 200, r.text


def test_a_kill_from_the_dashboard_is_in_the_administrators_log(engine):
    session = SESSIONS[0]["id"]
    r = engine.request("developer", "DELETE", "/v1/agents/a1/sessions/%s" % session, {"reason": "looping"})
    assert r.status_code == 200, r.text
    rows = engine.logged()
    assert [(x["event_type"], x["actor_type"], x["actor_id"], x["organization_id"]) for x in rows] == [
        ("agent_session.killed", "user", "user-1", "org-1")]
    assert rows[0]["metadata"] == {"session_id": session, "agent_id": "a1", "reason": "looping"}


def test_kill_all_writes_a_row_for_each_session(engine):
    r = engine.request("developer", "POST", "/v1/agents/a1/kill-all", {"reason": "runaway"})
    assert r.status_code == 200, r.text
    rows = engine.logged()
    assert [x["metadata"]["session_id"] for x in rows] == [s["id"] for s in SESSIONS]
    assert {x["event_type"] for x in rows} == {"agent_session.killed"}
    assert {x["actor_type"] for x in rows} == {"user"}
