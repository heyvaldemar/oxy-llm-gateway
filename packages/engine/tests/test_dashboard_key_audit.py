"""The dashboard issues and revokes keys through /management/key. Both leave an entry in the administrator's log."""
import pytest
from fastapi.testclient import TestClient

from core import resources


class Res:
    def __init__(self, status_code, body):
        self.status_code, self.body = status_code, body

    def raise_for_status(self):
        return None

    def json(self):
        return self.body


class Database:
    def __init__(self):
        self.admin_log = []

    async def get(self, url, **kwargs):
        return Res(200, [{"organization_id": "org-1"}])

    async def post(self, url, json=None, **kwargs):
        if url.endswith("/rest/v1/admin_audit_logs"):
            self.admin_log.append(json)
            return Res(201, [])
        return Res(201, [{"id": "key-1"}])

    async def patch(self, url, **kwargs):
        return Res(200, [{"key_hash": "hash-1", "key_prefix": "oxy_live_abc"}])


class Pipe:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def sadd(self, *args):
        return None

    async def execute(self):
        return None


class Redis:
    def pipeline(self, transaction=True):
        return Pipe()


@pytest.fixture
def dashboard(monkeypatch):
    import main

    async def permission(user_id, organization_id, required_role="developer"):
        return True

    async def forget(key_hash, project_id):
        return None

    database = Database()
    monkeypatch.setattr(main, "check_organization_permission", permission)
    monkeypatch.setattr(main, "forget_cached_api_key", forget)
    monkeypatch.setattr(resources, "http_client", database)
    monkeypatch.setattr(resources, "redis", Redis(), raising=False)
    main.app.dependency_overrides[main.get_current_user_id] = lambda: "user-1"
    client = TestClient(main.app, base_url="http://localhost", raise_server_exceptions=False)
    client.cookies.update({"csrf_token": "t"})
    yield client, database
    main.app.dependency_overrides.clear()


def only_entry(database):
    assert len(database.admin_log) == 1, "entries in the administrator's log: %d" % len(database.admin_log)
    entry = database.admin_log[0]
    assert (entry["organization_id"], entry["actor_type"], entry["actor_id"]) == ("org-1", "user", "user-1")
    return entry


def test_a_key_issued_from_the_dashboard_is_in_the_administrators_log(dashboard):
    client, database = dashboard
    r = client.post("/management/key", params={"projectId": "proj-1"}, headers={"X-CSRF-Token": "t"})
    assert r.status_code == 200
    entry = only_entry(database)
    assert entry["event_type"] == "api_key.created"
    assert entry["metadata"]["key_id"] == "key-1"
    issued = r.json()["api_key"]
    assert issued.startswith(entry["metadata"]["prefix"])
    key_is_in_the_log = issued in str(entry)
    assert not key_is_in_the_log


def test_a_key_revoked_from_the_dashboard_is_in_the_administrators_log(dashboard):
    client, database = dashboard
    r = client.delete("/management/key/key-1", params={"projectId": "proj-1"}, headers={"X-CSRF-Token": "t"})
    assert r.status_code == 200
    entry = only_entry(database)
    assert entry["event_type"] == "api_key.revoked"
    assert entry["metadata"] == {"key_id": "key-1", "prefix": "oxy_live_abc"}


def test_the_revocation_is_recorded_when_the_cached_record_stays(dashboard, monkeypatch):
    # The row is revoked by then: the 503 asks for a repeat, the log already says who did it.
    import main

    async def redis_down(key_hash, project_id):
        raise ConnectionError("redis is down")

    monkeypatch.setattr(main, "forget_cached_api_key", redis_down)
    client, database = dashboard
    r = client.delete("/management/key/key-1", params={"projectId": "proj-1"}, headers={"X-CSRF-Token": "t"})
    assert r.status_code == 503
    assert only_entry(database)["event_type"] == "api_key.revoked"
