"""One file names the example models; what a reader copies and what the proofs run agree with it."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "proofs"))

import run_proofs  # noqa: E402
from example_models import GEMINI_MODEL, HEALTHCHECK_MODEL, MODEL  # noqa: E402

from providers import PricingEngine  # noqa: E402
from routes.proxy import maybe_handle_gateway_healthcheck  # noqa: E402

NAMED = re.compile(r"\b(?:gpt|gemini|claude)-[0-9a-z]*[0-9][0-9a-z.-]*[0-9a-z]")
# The workshop is not here: it checks out a release and shows what that release printed.
FOLLOW = ["README.md", ".devcontainer/demo_setup.py", "proofs/run_proofs.py", "proofs/fake_provider.py",
          *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "scripts").glob("*.sh"))]


PROMPT = "healthcheck bot for the Oxy Gateway"
# The model of each request that carries the healthcheck prompt, quoted or escaped for a shell.
ASKED = re.compile(r'model[\\"]*:\s*[\\"]*([0-9a-z.-]+)(?:(?!model).){0,200}?' + PROMPT, re.S)
ASKING = [p for p in FOLLOW if PROMPT in (ROOT / p).read_text(encoding="utf-8")]


@pytest.mark.parametrize("path", FOLLOW)
def test_no_other_model_is_named(path):
    allowed = {MODEL, GEMINI_MODEL} | ({HEALTHCHECK_MODEL} if path in ASKING else set())
    named = set(NAMED.findall((ROOT / path).read_text(encoding="utf-8")))
    assert named <= allowed, named - allowed


@pytest.mark.parametrize("path", ASKING)
def test_a_healthcheck_prompt_is_sent_to_the_model_the_gateway_answers(path):
    """With another model the prompt goes to a provider: two CI jobs failed on that."""
    assert ASKED.findall((ROOT / path).read_text(encoding="utf-8")) == [HEALTHCHECK_MODEL]


def test_the_gateway_answers_that_model():
    messages = [{"role": "system", "content": "You are a " + PROMPT + "."}, {"role": "user", "content": "ping"}]
    assert ASKING and maybe_handle_gateway_healthcheck(HEALTHCHECK_MODEL, messages, {}) is not None


def test_the_proofs_read_the_price_the_engine_charges():
    assert run_proofs.unit_cost() == PricingEngine.calculate_cost(MODEL, 1500, 2000)


@pytest.mark.parametrize("model, provider", [(MODEL, "openai"), (GEMINI_MODEL, "google")])
def test_each_example_model_has_its_own_price_and_provider(model, provider):
    from providers import provider_registry
    assert provider_registry.get_provider_name_for_model(model) == provider
    text = (ROOT / "packages/engine/providers/pricing.py").read_text(encoding="utf-8")
    assert re.search(r'"%s":\s*\(\s*"[0-9.]+"' % re.escape(model), text)
