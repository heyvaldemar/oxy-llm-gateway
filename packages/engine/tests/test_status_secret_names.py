"""status.json names the secret types the DLP proof sent, so a page can list them
instead of typing them."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

import status  # noqa: E402

RUN = {"id": 1, "html_url": "https://example.invalid/run", "created_at": "2026-01-01T00:00:00Z",
       "head_sha": "0123456789abcdef"}


def test_the_dlp_entry_lists_the_types_the_proof_sent():
    results = {"dlp": {"ok": True, "secret_types": 2, "reached_provider": 0,
                       "per_type": {"openai_key": {"status": 451}, "jwt": {"status": 451}}}}
    assert status.proof_numbers(results, {}, RUN)["dlp"]["secret_type_names"] == ["openai_key", "jwt"]


def test_a_run_without_the_dlp_proof_names_none():
    assert status.proof_numbers({}, {}, RUN)["dlp"]["secret_type_names"] == []
