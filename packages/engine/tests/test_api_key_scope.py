"""An API key is for models, tools and the agent's sessions. A signed-in person manages the gateway.

Up to 1.1.12 the key an agent holds also managed the gateway: it issued a second
key that kept working after the first was revoked, revoked other keys, and, when
an owner had made it, lifted the organization's pause. Every route that manages
the gateway, or gives out what an agent must not read, now answers a key with 403
before anything is touched. OXY_ALLOW_API_KEY_MANAGEMENT gives keys those routes
back, for an operator whose scripts manage with a key; the administrator's log
never opens to a key.
"""
import importlib

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import dependencies
from core import resources
from tests._roles import RoleAwareClient
from tests.test_org_settings_roles import WRITES, Untouchable

SWITCH = "OXY_ALLOW_API_KEY_MANAGEMENT"
KEY_TOKEN = "oxy_live_test"
SESSION_TOKEN = "eyJ0.eyJ1.c2ln"  # shaped as a session: the lookup behind it is stubbed

KEY = {"organization_id": "org-1", "project_id": "proj-1", "user_id": "user-1", "key_id": "key-agent",
       "budget_limit": 100, "api_key": KEY_TOKEN}
SESSION = {"organization_id": "org-1", "project_id": "proj-1", "user_id": "user-2", "key_id": None,
           "budget_limit": 100, "api_key": ""}

# Closed to a key unless the operator's switch is on.
MANAGEMENT = [
    ("routes.api_keys_v1", "GET", "/v1/api-keys", None),
    ("routes.api_keys_v1", "POST", "/v1/api-keys", {"name": "spare"}),
    ("routes.api_keys_v1", "DELETE", "/v1/api-keys/key-1", None),
    *WRITES,
    ("routes.requests", "GET", "/v1/requests", None),
    ("routes.exports", "GET", "/v1/exports/requests.csv", None),
    ("routes.notifications_v1", "GET", "/v1/notifications/settings", None),
    ("routes.notifications_v1", "GET", "/v1/webhooks", None),
    ("routes.team_v1", "GET", "/v1/team", None),
    ("routes.prompts_v1", "POST", "/v1/prompts/", {"name": "A prompt", "content": "Answer the question briefly."}),
    ("routes.prompts_v1", "PATCH", "/v1/prompts/p1", {"name": "Renamed"}),
    ("routes.prompts_v1", "DELETE", "/v1/prompts/p1", None),
]
ADMIN_LOG = ("routes.audit", "GET", "/v1/audit/logs", None)
ALL = MANAGEMENT + [ADMIN_LOG]


def ids(routes):
    return ["%s %s" % (r[1], r[2]) for r in routes]


@pytest.fixture
def call(monkeypatch):
    """One request to one router, the database untouchable: what it answered and what was reached."""
    monkeypatch.delenv(SWITCH, raising=False)

    def _call(module, method, path, body, token=KEY_TOKEN, role="owner", bad_key=False):
        mod = importlib.import_module(module)

        async def by_key():
            if bad_key:
                raise HTTPException(status_code=401, detail="Invalid API key")
            return dict(KEY)

        async def by_session(creds):
            return dict(SESSION)

        monkeypatch.setattr(mod, "get_user_and_key_from_api_key", lambda: by_key())
        monkeypatch.setattr(dependencies, "get_session_key_context", by_session)
        db = Untouchable()
        monkeypatch.setattr(resources, "http_client", RoleAwareClient(db, role))
        monkeypatch.setattr(resources, "supabase", db)
        app = FastAPI()
        app.include_router(mod.router)
        headers = {"Authorization": "Bearer " + token} if token else {}
        r = TestClient(app, raise_server_exceptions=False).request(method, path, json=body, headers=headers)
        return r, db.touched

    return _call


@pytest.mark.parametrize("module, method, path, body", ALL, ids=ids(ALL))
def test_a_key_is_refused_before_anything_is_touched(call, module, method, path, body):
    r, touched = call(module, method, path, body)
    assert r.status_code == 403, r.text
    assert touched == []
    assert "signed-in" in r.json()["detail"]


@pytest.mark.parametrize("module, method, path, body", MANAGEMENT, ids=ids(MANAGEMENT))
def test_the_operators_switch_gives_keys_those_routes_back(call, monkeypatch, module, method, path, body):
    monkeypatch.setenv(SWITCH, "true")
    r, touched = call(module, method, path, body)
    assert r.status_code not in (401, 403), r.text
    assert touched, "the handler was not reached"


def test_the_switch_never_opens_the_administrators_log(call, monkeypatch):
    monkeypatch.setenv(SWITCH, "true")
    r, touched = call(*ADMIN_LOG)
    assert r.status_code == 403, r.text
    assert touched == []


@pytest.mark.parametrize("value", ["", "false", "0", "no", "off"])
def test_the_switch_is_off_unless_it_says_yes(call, monkeypatch, value):
    monkeypatch.setenv(SWITCH, value)
    r, touched = call("routes.api_keys_v1", "POST", "/v1/api-keys", {"name": "spare"})
    assert r.status_code == 403, r.text
    assert touched == []


@pytest.mark.parametrize("module, method, path, body", ALL, ids=ids(ALL))
def test_a_signed_in_owner_is_admitted(call, module, method, path, body):
    r, touched = call(module, method, path, body, token=SESSION_TOKEN)
    assert r.status_code not in (401, 403), r.text
    assert touched, "the handler was not reached"


@pytest.mark.parametrize("role", ["developer", "viewer", None], ids=["developer", "viewer", "no-membership"])
@pytest.mark.parametrize("token", [SESSION_TOKEN, KEY_TOKEN], ids=["a session", "a key the operator lets manage"])
def test_only_an_owner_or_admin_issues_a_key(call, monkeypatch, role, token):
    # A member who issues keys replaces the one that was revoked.
    monkeypatch.setenv(SWITCH, "true")
    r, touched = call("routes.api_keys_v1", "POST", "/v1/api-keys", {"name": "spare"}, token=token, role=role)
    assert r.status_code == 403, r.text
    assert "owner or admin" in r.json()["detail"]
    assert touched == []


def test_any_member_revokes_a_key(call):
    r, touched = call("routes.api_keys_v1", "DELETE", "/v1/api-keys/key-1", None, token=SESSION_TOKEN,
                      role="developer")
    assert r.status_code not in (401, 403), r.text
    assert touched, "the handler was not reached"


def test_the_older_route_that_issues_keys_asks_for_an_admin_too(monkeypatch):
    import main

    asked = []

    async def permission(user_id, organization_id, required_role="developer"):
        asked.append((user_id, organization_id, required_role))
        return False

    class Projects:
        async def get(self, url, **kwargs):
            class Res:
                def raise_for_status(self):
                    return

                def json(self):
                    return [{"organization_id": "org-1"}]

            return Res()

    monkeypatch.setattr(main, "check_organization_permission", permission)
    monkeypatch.setattr(resources, "http_client", Projects())
    main.app.dependency_overrides[main.get_current_user_id] = lambda: "user-2"
    try:
        client = TestClient(main.app, base_url="http://localhost", raise_server_exceptions=False)
        client.cookies.update({"csrf_token": "t"})
        r = client.post("/management/key", params={"projectId": "proj-1"}, headers={"X-CSRF-Token": "t"})
    finally:
        main.app.dependency_overrides.clear()
    assert r.status_code == 403, r.text
    assert asked == [("user-2", "org-1", "admin")]


def test_a_developer_does_not_read_the_administrators_log(call):
    r, touched = call(*ADMIN_LOG, token=SESSION_TOKEN, role="developer")
    assert r.status_code == 403, r.text
    assert touched == []


@pytest.mark.parametrize("switch", ["false", "true"])
def test_a_key_that_is_not_one_is_401(call, monkeypatch, switch):
    monkeypatch.setenv(SWITCH, switch)
    r, touched = call("routes.api_keys_v1", "POST", "/v1/api-keys", {"name": "spare"}, bad_key=True)
    assert r.status_code == 401, r.text
    assert touched == []


def test_no_authorization_at_all_is_401(call):
    r, touched = call("routes.api_keys_v1", "GET", "/v1/api-keys", None, token=None)
    assert r.status_code == 401, r.text
    assert touched == []


# What a key may use on the whole mounted app. A new route that takes a key has to be added here,
# which is the moment to ask whether an agent should be able to call it.
A_KEY_MAY = {
    ("POST", "/v1/chat/completions"),
    ("GET", "/v1/agent-sessions"),
    ("GET", "/v1/agent-sessions/{session_id}"),
    ("POST", "/v1/agent-sessions/{session_id}/kill"),
    ("GET", "/v1/guardrails"),
    ("GET", "/v1/privacy"),
    ("GET", "/v1/org"),
    ("GET", "/v1/providers/config"),
    ("GET", "/v1/setup/status"),
    ("GET", "/v1/prompts/"),
    ("GET", "/v1/prompts/{prompt_id}"),
    ("GET", "/v1/attribution/summary"),
    ("GET", "/v1/billing/overview"),
    ("GET", "/v1/cost-optimizer/recommendations"),
    ("GET", "/v1/intelligence/overview"),
}


def _api_routes(routes):
    from fastapi.routing import APIRoute

    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        inner = getattr(route, "routes", None) or getattr(getattr(route, "original_router", None), "routes", None)
        if inner:
            yield from _api_routes(inner)


def test_the_routes_a_plain_key_may_use_are_these_and_no_others():
    from main import app

    takes_key = set()
    for route in _api_routes(app.routes):
        for dependant in route.dependant.dependencies:
            if getattr(dependant.call, "__qualname__", "").startswith("build_api_key_dependency."):
                takes_key.update((method, route.path) for method in route.methods)
    assert takes_key == A_KEY_MAY


def test_a_tool_calls_approval_takes_a_signed_in_person_and_nothing_else():
    from main import app

    asked_for = {}
    for route in _api_routes(app.routes):
        if route.path.startswith("/v1/mcp/approvals"):
            for method in route.methods:
                asked_for[method, route.path] = {d.call.__name__ for d in route.dependant.dependencies}
    assert asked_for == {
        ("GET", "/v1/mcp/approvals"): {"get_person_from_jwt"},
        ("GET", "/v1/mcp/approvals/{approval_id}"): {"get_person_from_jwt"},
        ("POST", "/v1/mcp/approvals/{approval_id}"): {"get_person_from_jwt"},
    }
