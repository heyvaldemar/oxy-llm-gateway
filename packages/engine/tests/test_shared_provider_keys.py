"""
The operator's own provider keys serve only the organizations the operator names.

Up to 1.1.12 a key in the engine's environment served every organization that had none of its
own. Sign-up is open by default and a new project has no budget, so anyone who reached the
sign-up page could spend the operator's money without limit.
"""
import secrets

import pytest
import structlog

from tests.test_provider_error_path import KEY, MODEL, _chat, gateway  # noqa: F401

ORG = KEY["organization_id"]
SWITCH = "OXY_SHARED_PROVIDER_KEYS"


@pytest.fixture
def operator_key(monkeypatch):
    key = "proof-" + secrets.token_urlsafe(18)
    monkeypatch.setenv("OPENAI_API_KEY", key)
    return key


@pytest.mark.parametrize("setting", [None, "", "none", "org-2", "org-10", "ALLOW"])
def test_an_organization_the_operator_did_not_name_does_not_get_the_key(gateway, monkeypatch, operator_key, setting):
    if setting is None:
        monkeypatch.delenv(SWITCH, raising=False)
    else:
        monkeypatch.setenv(SWITCH, setting)
    g = gateway(200, {}, budget=5)
    with structlog.testing.capture_logs() as logs:
        r = _chat(g.client, MODEL)
    assert r.status_code == 400, r.text
    assert SWITCH in r.json()["detail"] and operator_key not in r.text + repr(logs)
    assert g.upstream.calls == [], "the provider was asked"
    # The refused request has a row and keeps no budget.
    assert [(row["status"], row["cost"]) for row in g.rows] == [("error", 0)]


@pytest.mark.parametrize("setting", ["all", "ALL", ORG, "org-9, %s ,org-8" % ORG])
def test_a_named_organization_gets_it(gateway, monkeypatch, operator_key, setting):
    monkeypatch.setenv(SWITCH, setting)
    g = gateway(500, {"error": {"message": "down"}})
    assert _chat(g.client, MODEL).status_code == 500
    assert len(g.upstream.calls) == 1


@pytest.mark.parametrize("name, variable", [
    ("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY"), ("google", "GEMINI_API_KEY"),
])
def test_the_provider_page_shows_the_key_only_to_who_may_use_it(monkeypatch, name, variable):
    from routes.providers_v1 import _shape_config
    monkeypatch.setenv(variable, "proof-" + secrets.token_urlsafe(18))
    monkeypatch.delenv(SWITCH, raising=False)
    row = {"id": ORG}
    assert _shape_config(row, ORG)[name]["configured_via_env"] is False
    monkeypatch.setenv(SWITCH, ORG)
    assert _shape_config(row, ORG)[name]["configured_via_env"] is True


def test_the_optimizer_does_not_spend_the_operators_key_for_anyone_else(monkeypatch):
    import asyncio

    from routes import cost_optimizer

    asked = []

    class Client:
        def __init__(self, api_key):
            asked.append(api_key)
            raise RuntimeError("stop here")

    monkeypatch.setattr(cost_optimizer.anthropic, "Anthropic", Client)
    monkeypatch.setattr(cost_optimizer, "ANTHROPIC_API_KEY", "proof-" + secrets.token_urlsafe(18))
    usage = cost_optimizer.UsageAnalysis(total_requests=1, total_cost_usd=1.0, model_breakdown={},
                                         period_days=30, organization_id=ORG)
    monkeypatch.delenv(SWITCH, raising=False)
    assert asyncio.run(cost_optimizer.generate_recommendations_with_claude(usage)) == []
    assert asked == []
    monkeypatch.setenv(SWITCH, "all")
    with pytest.raises(RuntimeError):
        asyncio.run(cost_optimizer.generate_recommendations_with_claude(usage))
    assert len(asked) == 1
