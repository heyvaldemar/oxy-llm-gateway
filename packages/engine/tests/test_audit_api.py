import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import dependencies
from core import resources
from routes import audit
from tests._roles import RoleAwareClient

# The administrator's log opens to a signed-in owner or admin, never to an API key
# (tests/test_api_key_scope.py). Shaped as a session: the lookup behind it is stubbed.
SESSION = {"Authorization": "Bearer eyJ0.eyJ1.c2ln"}


class FakeHttpClient:
    def __init__(self, events):
        self.events = events

    async def get(self, url, params=None, headers=None):
        class Res:
            def __init__(self, data):
                self._data = data
                self.status_code = 200

            def raise_for_status(self):
                return

            def json(self):
                return self._data

        return Res(self.events)


@pytest.fixture
def client_for(monkeypatch):
    def _client(events):
        async def signed_in(creds):
            return {"organization_id": "org-1", "project_id": "proj-1", "user_id": "user-1", "key_id": None,
                    "budget_limit": 100, "api_key": ""}

        monkeypatch.setattr(dependencies, "get_session_key_context", signed_in)
        monkeypatch.setattr(resources, "http_client", RoleAwareClient(FakeHttpClient(events), "owner"))
        app = FastAPI()
        app.include_router(audit.router)
        return TestClient(app)

    return _client


def test_audit_list_limit(client_for):
    events = [{"id": "1", "event_type": "guardrails.updated", "organization_id": "org-1"}]
    r = client_for(events).get("/v1/audit/logs?limit=5", headers=SESSION)
    assert r.status_code == 200
    assert "events" in r.json()


def test_audit_filter_event_type(client_for):
    events = [{"id": "1", "event_type": "privacy.updated", "organization_id": "org-1"}]
    r = client_for(events).get("/v1/audit/logs?event_type=privacy.updated", headers=SESSION)
    assert r.status_code == 200
    body = r.json()
    assert body["events"][0]["event_type"] == "privacy.updated"
