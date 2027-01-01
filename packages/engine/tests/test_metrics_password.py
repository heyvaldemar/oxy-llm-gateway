"""/metrics is closed until the operator sets METRICS_PASSWORD.

Up to 1.1.12 an unset variable meant the password "changeme", and an empty one,
as DEPLOY.md's template leaves it, admitted an empty password. The page shows
spend, request volume and costs.
"""
import pytest
from fastapi.testclient import TestClient

from main import app


def client():
    return TestClient(app, base_url="http://localhost")


def get(auth):
    return client().get("/metrics", auth=auth)


@pytest.mark.parametrize("password", ["changeme", "", "admin"])
def test_no_password_set_admits_nobody(monkeypatch, password):
    monkeypatch.delenv("METRICS_PASSWORD", raising=False)
    monkeypatch.delenv("METRICS_USER", raising=False)
    r = get(("admin", password))
    assert r.status_code == 403, r.text
    assert "METRICS_PASSWORD" in r.json()["detail"]


def test_an_empty_password_in_the_environment_admits_nobody(monkeypatch):
    monkeypatch.setenv("METRICS_PASSWORD", "")
    monkeypatch.delenv("METRICS_USER", raising=False)
    assert get(("admin", "")).status_code == 403


def test_the_set_password_is_the_only_one(monkeypatch):
    monkeypatch.setenv("METRICS_PASSWORD", "a-password-of-the-operators")
    monkeypatch.delenv("METRICS_USER", raising=False)
    assert get(("admin", "a-password-of-the-operators")).status_code == 200
    assert get(("admin", "changeme")).status_code == 401
    assert get(("admin", "")).status_code == 401
    assert client().get("/metrics").status_code == 401
