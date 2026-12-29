"""A planted violation is caught, missed, or its proof did not finish.

The third used to be told as one of the other two: a proof that crashed wrote no result and was
reported as not seeing its bug, and a proof whose setup failed wrote `ok: False` and was counted
as having caught it.
"""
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
STOPPED = {"ok": False, "finished": False, "error": "AssertionError: registering the server failed: 500"}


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


def test_an_audit_step_that_raises_leaves_audit_unfinished(monkeypatch):
    def raises(tenants):
        raise KeyError("api_key")

    monkeypatch.setattr(run_proofs, "audit_revoke", raises)
    monkeypatch.setattr(run_proofs, "audit_rate_limited", lambda tenants: {"ok": True})
    audit = run_proofs.run(["audit"])["audit"]
    assert audit["finished"] is False and audit["ok"] is False and "KeyError" in audit["error"]


def test_the_summary_and_the_status_page_say_did_not_finish():
    results = {"mcp": STOPPED, "dlp": {"ok": True}}
    plants = {"mcp_call": {"proof": "mcp", "outcome": "unfinished", "caught": False},
              "dlp": {"proof": "dlp", "outcome": "caught", "caught": True}}
    rows = {row[0]: row for row in summary.rows(results, plants)}
    assert rows["mcp"][2] == "did not finish: AssertionError: registering the server failed: 500"
    assert rows["mcp"][4] == "unfinished" and rows["dlp"][4] is True
    checks, _measured = status.checks_and_measured(results, plants)
    assert checks[-1]["state"] == "FAIL"
    assert checks[-1]["name"].endswith("2 plants: 1 caught, 0 missed, 1 did not finish")


def test_a_missed_plant_is_not_hidden_behind_an_unfinished_one():
    plants = {"one": {"proof": "dlp", "outcome": "unfinished", "caught": False},
              "two": {"proof": "dlp", "outcome": "missed", "caught": False}}
    assert summary.rows({"dlp": {"ok": True}}, plants)[0][4] is False
