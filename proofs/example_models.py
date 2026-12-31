"""The model names the proofs, the recording fake provider, the Codespaces demo and the commands in
the README and the scripts use. Change them here: packages/engine/tests/test_example_models.py
says what else has to follow. The workshop keeps its own, those of the release it checks out."""

MODEL = "gpt-6-luna"               # the everyday example
GEMINI_MODEL = "gemini-3.8-flash"  # where a proof needs a second provider
# Not an example to copy: the one model the gateway answers a healthcheck prompt for itself, with no
# provider call (routes/proxy.py). The smoke scripts and the walkthrough send that prompt.
HEALTHCHECK_MODEL = "gpt-4.1-mini"
