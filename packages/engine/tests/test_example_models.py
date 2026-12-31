"""One file names the example models; what a reader copies and what the proofs run agree with it."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "proofs"))

import run_proofs  # noqa: E402
from example_models import GEMINI_MODEL, MODEL  # noqa: E402

from providers import PricingEngine  # noqa: E402

NAMED = re.compile(r"\b(?:gpt|gemini|claude)-[0-9a-z]*[0-9][0-9a-z.-]*[0-9a-z]")
# The workshop is not here: it checks out a release and shows what that release printed.
FOLLOW = ["README.md", ".devcontainer/demo_setup.py", "proofs/run_proofs.py", "proofs/fake_provider.py",
          *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "scripts").glob("*.sh"))]


@pytest.mark.parametrize("path", FOLLOW)
def test_no_other_model_is_named(path):
    named = set(NAMED.findall((ROOT / path).read_text(encoding="utf-8")))
    assert named <= {MODEL, GEMINI_MODEL}, named - {MODEL, GEMINI_MODEL}


def test_the_proofs_read_the_price_the_engine_charges():
    assert run_proofs.unit_cost() == PricingEngine.calculate_cost(MODEL, 1500, 2000)


@pytest.mark.parametrize("model, provider", [(MODEL, "openai"), (GEMINI_MODEL, "google")])
def test_each_example_model_has_its_own_price_and_provider(model, provider):
    from providers import provider_registry
    assert provider_registry.get_provider_name_for_model(model) == provider
    text = (ROOT / "packages/engine/providers/pricing.py").read_text(encoding="utf-8")
    assert re.search(r'"%s":\s*\(\s*"[0-9.]+"' % re.escape(model), text)
