"""A planted violation is caught, missed, or its proof did not finish.

The third used to be told as one of the other two: a proof that crashed wrote no result and was
reported as not seeing its bug, and a proof whose setup failed wrote `ok: False` and was counted
as having caught it.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "proofs"))
sys.path.insert(0, str(ROOT / "scripts"))

import plant_violations  # noqa: E402
import run_proofs  # noqa: E402
import status  # noqa: E402
import summary  # noqa: E402

FAILED = {"ok": False}
HELD = {"ok": True}
STOPPED = {"ok": False, "finished": False, "raised": "AssertionError", "at": "proof_mcp, line 7",
           "error": "AssertionError: registering the server failed: the body of an answer"}


@pytest.mark.parametrize("results, expected", [
    ({"dlp": FAILED}, "caught"),
    ({"dlp": HELD}, "missed"),
    ({}, "unfinished"),                                  # run_proofs.py itself died
    ({"dlp": STOPPED}, "unfinished"),
    ({"budget": STOPPED, "dlp": FAILED}, "unfinished"),  # the proof run beside it stopped
])
def test_outcome(results, expected):
    assert plant_violations.outcome({"proof": "dlp"}, results) == expected


@pytest.mark.parametrize("stops_at, expected", [("registering the server", "caught"), ("sign-up", "unfinished")])
def test_a_plant_that_is_meant_to_stop_a_proof_names_the_step(stops_at, expected):
    plant = {"proof": "mcp", "stops_at": stops_at}
    assert plant_violations.outcome(plant, {"mcp": STOPPED}) == expected


@pytest.mark.parametrize("error", [
    AssertionError("sign-up failed: 500"),
    AttributeError("'str' object has no attribute 'get'"),
    subprocess.CalledProcessError(1, ["docker", "compose", "exec"], stderr="service \"postgres\" is not running"),
])
def test_a_proof_that_raises_has_no_verdict_and_the_next_one_still_runs(monkeypatch, capsys, error):
    def raises(results, tenants):
        raise error

    def holds(results, tenants):
        results["dlp"] = {"ok": True}

    monkeypatch.setattr(run_proofs, "PROOFS", {"budget": raises, "dlp": holds})
    results = run_proofs.run(["budget", "dlp"])
    assert results["budget"]["finished"] is False and results["budget"]["ok"] is False
    assert results["budget"]["error"].startswith(type(error).__name__ + ": ")
    assert getattr(error, "stderr", None) is None or error.stderr in results["budget"]["error"]
    assert results["dlp"] == {"ok": True}
    assert "Traceback" in capsys.readouterr().err


AUDIT_STEPS = ("audit_revoke", "audit_rate_limited", "audit_interrupted_streams", "audit_minute_limited")


@pytest.mark.parametrize("broken", AUDIT_STEPS)
def test_an_audit_step_that_raises_leaves_audit_unfinished(monkeypatch, broken):
    def raises(tenants):
        raise KeyError("api_key")

    for name in AUDIT_STEPS:
        monkeypatch.setattr(run_proofs, name, raises if name == broken else lambda tenants: {"ok": True})
    audit = run_proofs.run(["audit"])["audit"]
    assert audit["finished"] is False and audit["ok"] is False and "KeyError" in audit["error"]


def test_the_summary_and_the_status_page_say_did_not_finish():
    results = {"mcp": STOPPED, "dlp": {"ok": True}}
    plants = {"mcp_call": {"proof": "mcp", "outcome": "unfinished", "caught": False},
              "dlp": {"proof": "dlp", "outcome": "caught", "caught": True}}
    rows = {row[0]: row for row in summary.rows(results, plants)}
    assert rows["mcp"][2] == "did not finish: AssertionError in proof_mcp, line 7"
    assert rows["mcp"][4] == "unfinished" and rows["dlp"][4] is True
    checks, _measured = status.checks_and_measured(results, plants)
    assert checks[-1]["state"] == "FAIL"
    assert not [c for c in checks if "body of an answer" in c["name"]]
    assert checks[-1]["name"].endswith("2 plants: 1 caught, 0 missed, 1 did not finish")


def test_a_missed_plant_is_not_hidden_behind_an_unfinished_one():
    plants = {"one": {"proof": "dlp", "outcome": "unfinished", "caught": False},
              "two": {"proof": "dlp", "outcome": "missed", "caught": False}}
    assert summary.rows({"dlp": {"ok": True}}, plants)[0][4] is False


PLANTED = {
    "an Oxy key": "oxy_live_0123456789abcdef",
    "a session token": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl",
    "a token cut short": "eyJhbGciOiJIUzI1NiIsInR5",
    "a bearer value": "abcdef.ghijkl",
    "the service key of the stand": run_proofs.SERVICE,
    "a sign-up password": "proof-0123456789-local",
}


@pytest.mark.parametrize("secret", PLANTED.values(), ids=PLANTED.keys())
def test_no_key_reaches_the_error_or_the_traceback(monkeypatch, capsys, secret):
    header = "Bearer " + secret

    def quotes_it(results, tenants):
        raise AssertionError("sign-up failed: " + header)

    def runs_it(results, tenants):
        raise subprocess.CalledProcessError(1, ["curl", "-H", header], stderr="x" * 600 + " refused " + header)

    monkeypatch.setattr(run_proofs, "PROOFS", {"budget": quotes_it, "dlp": runs_it})
    results = run_proofs.run(["budget", "dlp"])
    said = capsys.readouterr().err + json.dumps(results)
    assert secret not in said and "[redacted]" in said


def test_a_scan_that_never_comes_back_still_leaves_dlp_a_verdict(monkeypatch):
    """The planted quadratic e-mail pattern can hold the engine past every timeout, so nothing
    in the proof may need the engine after the prompt that shows it. On a slow runner the step
    after it could not sign up, and the plant was reported as unfinished."""
    stuck = []

    class Tenant:
        sent, key, org = 0, "oxy_live_test", "org"

        def __init__(self, label, budget):
            assert not stuck, "onboarding failed: 0"

        def chat(self, content, **kwargs):
            if "[proof:dlp:linear]" in content:
                stuck.append(content)
            return (0, None) if stuck else (200, {})

    monkeypatch.setattr(run_proofs, "Tenant", Tenant)
    monkeypatch.setattr(run_proofs, "http", lambda *args, **kwargs: (0 if stuck else 200, [], {}))
    monkeypatch.setattr(run_proofs, "psql", lambda sql: [])
    monkeypatch.setattr(run_proofs.time, "sleep", lambda seconds: None)
    result = run_proofs.run(["dlp"])["dlp"]
    assert stuck and result.get("finished", True), result
    assert result["ok"] is False and result["hostile_prompt"]["status"] == 0
