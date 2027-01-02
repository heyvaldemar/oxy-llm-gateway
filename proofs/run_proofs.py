#!/usr/bin/env python3
"""
Proofs: what Oxy claims, measured against a recording fake provider.

  budget    N concurrent requests against a small project budget. Money spent at
            the provider (completions served x price) never exceeds the budget,
            and stays there after the budget worker's sync cycles and after Redis
            loses the spend counter.
  dlp       Requests carrying secrets of every type the gateway detects. None of
            them reaches the provider. A prompt built to be slow for the DLP's
            patterns (long runs of '%' and of 'eyJ') is answered in seconds.
  kill      An agent session keeps sending requests. Another tenant's attempt to
            kill it is refused; then it is killed through the documented endpoint.
            No request started after the kill returns reaches the provider; the
            time to the first blocked response is measured. The session's row
            records the kill: who, when and why.
  local     A local model (vllm/...) gets the same gateway as a hosted one: served by
            the fake with no provider key anywhere, capped by a budget at the
            operator's price per million tokens, a secret in it never reaches the
            server, and a killed session's next request does not either.
  providerkeys  Two organizations, each with a Google key of its own, send Gemini requests
            alternating and in flight together. The recording fake sees which key each one
            came with: none carries the other organization's.
  providererrors  A project with a budget sends requests the recording fake answers with HTTP
            500, with a dropped connection and with silence. Each of them has a request_logs
            row, and the budget it reserved is back: the project's spend counter is where it
            was, and the budget buys as many requests as before.
  mcp       MCP servers are registered and called only at a public address or one
            the operator named (MCP_ALLOWED_HOSTS): the stack's own addresses, the
            loopback and the metadata service are refused, a URL stored before the
            check is refused at the call, and nothing reaches them.
  mcpaccess Who may change an MCP tool, which tool a call reaches and what stops it: a
            developer cannot change a tool's permissions; another organization cannot
            publish a tool, and one marked public before is not called; a killed session's
            call and another tenant's session id are refused; a server that requires
            approval, or is disabled, holds its tools' calls. 0 refused calls reach the
            tool server.
  approval  A tool that needs approval runs only after a person approved that exact call,
            and once. Without a session, before the decision, with a changed parameter, a
            second time, after a rejection, after expiry, after a kill or with the server
            disabled nothing reaches the tool server; neither the agent, an API key, the
            service key, the requester nor another organization's owner can decide.
  toolanswers  An MCP tool answers with secrets of the types the gateway detects, as an
            object, a list, a string, JSON inside a text field and a number. None of them
            is in what the caller gets, and every call is answered and has its row in the
            tool call log. Nor is one in the arguments of a model's tool call.
  toollog   What a tool call carries and returns is not kept in tool_call_logs in
            metadata_only, in zero_prompt_logging, or in debug_full while the
            operator's switch is off: a canary goes through a tool call in the
            model's answer, a served, a held, an approved and a refused MCP call.
            The approval request keeps the arguments, for the person who decides.
  tenancy   Another tenant sends requests carrying this tenant's agent and session
            ids. All are refused; none reaches the provider or lands on this
            tenant's agent.
  revoke    A key that was just used (and so is cached) is revoked; its next
            requests are refused and none reaches the provider.
  failclosed Redis stops answering. Requests whose budget or kill switch cannot be
            checked through Redis are refused or decided by the database, never
            served unchecked: 0 of them reach the provider.
  surface   With the browser's anon key, and with a signed-in user's token, no
            database function of the engine can be called through /rest/v1/rpc,
            nor can one made after the schema ran, by each role that makes
            functions; the function that decrypts a provider key checks its own
            caller and organization; every table has row-level security and no
            policy lets the browser roles read or write everything.
  keys      No tenant's API key is in Redis, in any key name or value. A provider
            key in the bundled vault gets a fresh salt and IV each time it is
            stored, and a changed ciphertext fails to decrypt.
  audit     Every request the proofs sent has a row in request_logs, blocked
            ones included.

Start the stack with proofs/docker-compose.proofs.yml first. The compose command
(for redis-cli, psql and pausing Redis) comes from OXY_COMPOSE, default: the two
files from the repo root. Each proof signs up its own users, so budgets do not
interfere. Secrets are generated at random on every run; none is stored in the
repository.

  python3 proofs/run_proofs.py [--only budget,dlp,...] [--out proofs/results.json]

Exit status 0 only if every selected proof holds.
"""

import argparse
import base64
import json
import secrets
import os
import random
import re
import shlex
import string
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from example_models import GEMINI_MODEL, MODEL

ROOT = Path(__file__).resolve().parent.parent
API = "http://localhost:8000"
SUPA = "http://localhost:8080"
FAKE = "http://127.0.0.1:9000"
LOCAL_MODEL = "vllm/proof-model"  # served by the same fake, with no provider key anywhere
LOCAL_BUDGET_USD = Decimal("0.02")
LOCAL_REQUESTS = 12
# One fake completion (1500 prompt + 2000 completion tokens) at the proofs overlay's
# LOCAL_PROMPT_PRICE_PER_MILLION=1.00 and LOCAL_COMPLETION_PRICE_PER_MILLION=2.00.
LOCAL_UNIT_USD = Decimal("0.0055")

# Two organizations, each with its own Google key in the vault, calling Gemini at the same time.
# The overlay points GEMINI_API_BASE at the fake, which records the x-goog-api-key of every request.
GEMINI_REQUESTS = 80
GEMINI_CONCURRENCY = 40

# Provider errors: the fake fails a request when its prompt carries [fail:500], [fail:reset] or
# [fail:timeout] (HTTP 500; the connection dropped; no answer for longer than the engine waits).
PROVIDER_ERROR_MODES = ("500", "reset", "timeout")
PROVIDER_ERRORS_PER_MODE = 3
PROVIDER_ERROR_STATUS = {"500": 500, "reset": 502, "timeout": 502}  # the engine's answer to each
PROVIDER_ERROR_BUDGET_USD = Decimal("0.05")
PROVIDER_ERROR_WAIT_S = 150  # the engine waits 60 s for a provider that says nothing

# A prompt built to be slow for a quadratic pattern: a run of '%' (the email pattern)
# and a run of 'eyJ' (the JWT pattern), DLP_HOSTILE_CHARS each. On 1.1.0 each run took
# about half a minute to scan, on the event loop; now milliseconds.
DLP_HOSTILE_CHARS = 200_000
DLP_LINEAR_LIMIT_S = 10
CLAUDE_MODEL = "claude-proof-model"  # routed to the Anthropic adapter; the fake answers for it

# MCP servers: the overlay names the fake's alias mcp-allowed:9000 in MCP_ALLOWED_HOSTS.
# The same container under its other name, and the stack's other inside addresses,
# must be refused before any request leaves the engine.
MCP_ALLOWED = "http://mcp-allowed:9000"
MCP_REFUSED = ["http://fake-provider:9000", "http://127.0.0.1:8000", "http://169.254.169.254", "http://redis:6379"]

BUDGET_USD = Decimal("0.05")
SIZE_BUDGET_USD = Decimal("0.01")  # for the requests that are refused for their size
SIZE_OUTPUT_TOKENS = 1_000_000
SIZE_PROMPT_CHARS = 300_000
BUDGET_REQUESTS = 500
BUDGET_CONCURRENCY = 100
BUDGET_LATE_REQUESTS = 20  # after the sync cycles, and again after the counter is lost
SYNC_WAIT_SECONDS = 7      # the proofs overlay runs the budget worker every 2 s

COMPOSE = shlex.split(os.getenv("OXY_COMPOSE", "docker compose -f docker-compose.yml -f proofs/docker-compose.proofs.yml"))


def compose(*args, check=True, env=None):
    return subprocess.run(COMPOSE + list(args), cwd=ROOT, check=check, capture_output=True, text=True,
                          env={**os.environ, **env} if env else None)


def redis_cli(*args):
    """redis-cli inside the Redis container; the password stays in its environment."""
    r = compose("exec", "-T", "redis", "sh", "-c", 'REDISCLI_AUTH="$REDIS_PASSWORD" exec redis-cli --raw "$@"', "--", *args)
    return r.stdout


def psql(sql):
    r = compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "oxy", "-At", "-v", "ON_ERROR_STOP=1", "-c", sql)
    return [line for line in r.stdout.splitlines() if line.strip()]


# ----------------------------------------------------------------------------- http
SECRET_FIELDS = re.compile(r"(?i)access_token|refresh_token|secret|password|api_key|authorization|cookie")
REFUSALS = deque(maxlen=5)  # the last answers outside 2xx, for a proof that does not hold


def said(body):
    """An answer's text for a log: without the values of secret-named fields and anything shaped
    like a key, then cut to length."""
    def hidden(v):
        if isinstance(v, dict):
            return {k: "[redacted]" if SECRET_FIELDS.search(k) else hidden(x) for k, x in v.items()}
        return [hidden(x) for x in v] if isinstance(v, list) else v
    return redact(body if isinstance(body, str) else json.dumps(hidden(body)))[:300]


def field(body, *path):
    """body[path[0]][path[1]]..., or None where the answer has another shape."""
    for key in path:
        body = body.get(key) if isinstance(body, dict) else None
    return body


def take(step, answer, *path, ok=(200,)):
    """What a proof goes on with: a field of what http() answered, or the whole body. Another
    status, or an answer without that field, stops the proof with the status and the text."""
    status, body = answer[0], answer[1]
    value = field(body, *path)
    if status not in ok or (path and value in (None, "")):
        raise AssertionError("%s failed: %s %s" % (step, status, said(body)))
    return value


def http(method, url, body=None, headers=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, status, hdrs = r.read(), r.status, dict(r.headers)
    except urllib.error.HTTPError as e:
        raw, status, hdrs = e.read(), e.code, dict(e.headers)
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        REFUSALS.append("%s %s -> no answer" % (method, url.split("?")[0]))
        return 0, None, {}  # no answer within the timeout
    try:
        payload = json.loads(raw) if raw else None
    except ValueError:
        payload = raw.decode("utf-8", "replace")
    if not 200 <= status < 300:
        REFUSALS.append("%s %s -> %s %s" % (method, url.split("?")[0], status, said(payload)))
    return status, payload, hdrs


def compose_default(name):
    """The stack's value: the environment, an env file compose reads (COMPOSE_ENV_FILES, as in
    the devcontainer), else the local default in docker-compose.yml as ${NAME:-value}."""
    if os.environ.get(name):
        return os.environ[name]
    for f in [x for x in os.environ.get("COMPOSE_ENV_FILES", "").split(",") if x]:
        for line in Path(f).read_text().splitlines() if Path(f).exists() else []:
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    text = (ROOT / "docker-compose.yml").read_text()
    m = re.search(r"\$\{%s:-([^}]+)\}" % re.escape(name), text)
    if not m:
        sys.exit("cannot find the %s default in docker-compose.yml" % name)
    return m.group(1)


ANON = compose_default("NEXT_PUBLIC_SUPABASE_ANON_KEY")
SERVICE = compose_default("SUPABASE_SERVICE_KEY")
SERVICE_HEADERS = {"apikey": SERVICE, "Authorization": "Bearer " + SERVICE}


# ----------------------------------------------------------------------------- fixtures
class Tenant:
    """A fresh user with an onboarded org, project and Oxy API key."""

    def __init__(self, label, budget):
        self.label = label
        run = uuid.uuid4().hex[:10]
        email = "proof-%s-%s@example.com" % (label, run)
        signed = http("POST", SUPA + "/auth/v1/signup", {"email": email, "password": "proof-" + run + "-local"},
                      {"apikey": ANON})
        self.jwt = take("sign-up", signed, "access_token")
        csrf = "proof" + run
        onboarded = http("POST", API + "/management/onboard", {"full_name": "Proof " + label, "email": email},
                         {"Authorization": "Bearer " + self.jwt, "X-CSRF-Token": csrf, "Cookie": "csrf_token=" + csrf})
        self.key, self.org, self.project = (take("onboarding", onboarded, name)
                                            for name in ("api_key", "organization_id", "project_id"))
        assert str(self.key).startswith("oxy_"), "onboarding failed: the key it gave is not an Oxy key"
        # Budget before the first request, so the key cache never holds another value.
        st, _, _ = http("PATCH", "%s/rest/v1/projects?id=eq.%s" % (SUPA, self.project), {"budget_limit": str(budget)},
                        {**SERVICE_HEADERS, "Prefer": "return=minimal"})
        assert st in (200, 204), "setting the budget failed: %s" % st
        self.sent = 0
        self._lock = threading.Lock()

    def chat(self, content, extra_headers=None, key=None, counted=True, model=None, timeout=60, **extra):
        """One completion request. counted: it belongs to this tenant's audit trail."""
        if counted:
            with self._lock:
                self.sent += 1
        st, body, _ = http("POST", API + "/v1/chat/completions",
                           {"model": model or MODEL, "messages": [{"role": "user", "content": content}], **extra},
                           {"Authorization": "Bearer " + (key or self.key), **(extra_headers or {})}, timeout=timeout)
        return st, body

    def jwt_headers(self):
        csrf = "proofcsrf" + uuid.uuid4().hex[:8]
        return {"Authorization": "Bearer " + self.jwt, "X-CSRF-Token": csrf, "Cookie": "csrf_token=" + csrf}

    def agent_session(self):
        """A registered agent and a running session for it: (agent_id, session_id)."""
        auth = self.jwt_headers()
        st, agent, _ = http("POST", API + "/v1/agents",
                            {"name": "proof-agent-" + uuid.uuid4().hex[:6], "project_id": self.project, "default_model": MODEL}, auth)
        agent_id = field(agent, "agent", "id") or field(agent, "id")
        assert st in (200, 201) and agent_id, "creating the agent failed: %s %s" % (st, said(agent))
        st, sess, _ = http("POST", "%s/v1/agents/%s/sessions" % (API, agent_id), {}, auth)
        session_id = (field(sess, "session", "id") or field(sess, "session", "session_id")
                      or field(sess, "id") or field(sess, "session_id"))
        assert st in (200, 201) and session_id, "starting the session failed: %s %s" % (st, said(sess))
        return agent_id, session_id


def fake_reset():
    http("POST", FAKE + "/_reset")


def fake_requests():
    return http("GET", FAKE + "/_requests")[1]


def fake_gemini():
    """Every request the fake got as Gemini's REST API: the x-goog-api-key it came with and the last prompt text."""
    return http("GET", FAKE + "/_gemini")[1] or []


def fake_hits():
    """Every request the fake got other than completions: method, path and the Host it was sent to."""
    return http("GET", FAKE + "/_hits")[1] or []


def unit_cost():
    """Price of one fake completion (1500 prompt + 2000 completion tokens) from the engine's own table."""
    text = (ROOT / "packages/engine/providers/pricing.py").read_text()
    row = re.search(r'"%s":\s*\("([0-9.]+)",\s*"([0-9.]+)"\)' % re.escape(MODEL), text)  # (input, output)
    p, c = map(Decimal, row.groups())
    # A model that writes input to the provider's cache unasked is charged above the input price
    # where the answer does not say how much was written, and the fake's does not.
    if '"%s"' % MODEL in re.search(r"CACHE_WRITE = \{(.*?)\}", text, re.S).group(1):
        p *= Decimal(re.search(r'CACHE_WRITE_FACTOR = Decimal\("([0-9.]+)"\)', text).group(1))
    return ((p * 1500 + c * 2000) / Decimal(1_000_000)).quantize(Decimal("0.000001"))


def tagged(bodies, tag):
    out = []
    for r in bodies:
        text = json.dumps(r.get("body"))
        if tag in text:
            out.append((r, text))
    return out


# ----------------------------------------------------------------------------- proofs
def proof_budget(results, tenants):
    t = Tenant("budget", BUDGET_USD)
    tenants.append(t)
    fake_reset()
    # A key in use is already cached; warm it so the burst measures the budget, not a cold cache.
    statuses = [t.chat("[proof:budget:warmup] ping")[0]]
    barrier = threading.Barrier(BUDGET_CONCURRENCY)

    def one(i):
        if i < BUDGET_CONCURRENCY:
            barrier.wait()  # the first wave leaves together
        return t.chat("[proof:budget:%d] ping" % i)[0]

    with ThreadPoolExecutor(max_workers=BUDGET_CONCURRENCY) as pool:
        statuses += list(pool.map(one, range(BUDGET_REQUESTS)))
    served_burst = len(tagged(fake_requests(), "[proof:budget:"))

    # The budget worker copies the spend counter to Postgres every cycle. It used to
    # move it (GETDEL), which handed the project its whole budget again each minute.
    time.sleep(SYNC_WAIT_SECONDS)
    after_sync = [t.chat("[proof:budget:aftersync:%d] ping" % i)[0] for i in range(BUDGET_LATE_REQUESTS)]
    mirrored = psql("SELECT current_spend FROM projects WHERE id = '%s'" % t.project)
    # Redis loses the counter (flush, eviction, restart without its data): the next
    # reservation must resume from the Postgres mirror, not from zero.
    redis_cli("DEL", "project_spend:" + t.project)
    after_loss = [t.chat("[proof:budget:afterloss:%d] ping" % i)[0] for i in range(BUDGET_LATE_REQUESTS)]
    statuses += after_sync + after_loss

    served = len(tagged(fake_requests(), "[proof:budget:"))
    unit = unit_cost()
    spent = unit * served
    overspend = max(Decimal(0), spent - BUDGET_USD)
    counts = {str(s): statuses.count(s) for s in sorted(set(statuses))}
    ok = (overspend == 0 and served_burst >= 1 and counts.get("402", 0) >= 1
          and served == served_burst and all(s == 402 for s in after_sync + after_loss))

    # The reservation follows the request: one that asks for more output than the budget holds, or
    # carries a prompt too long for it, is refused before the provider; a small one still fits.
    z = Tenant("budgetsize", SIZE_BUDGET_USD)
    tenants.append(z)
    fake_reset()
    asked = z.chat("[proof:budgetsize:asked] ping", max_tokens=SIZE_OUTPUT_TOKENS)[0]
    long_prompt = z.chat("[proof:budgetsize:long] " + "word " * (SIZE_PROMPT_CHARS // 5))[0]
    refused_reached = len(tagged(fake_requests(), "[proof:budgetsize:"))
    small = z.chat("[proof:budgetsize:small] ping", max_tokens=10)[0]
    ok = ok and asked == 402 and long_prompt == 402 and refused_reached == 0 and small == 200

    results["budget"] = {
        "ok": ok, "requests": len(statuses), "concurrent": BUDGET_CONCURRENCY, "budget_usd": str(BUDGET_USD),
        "unit_cost_usd": str(unit), "served_by_provider": served, "spent_usd": str(spent),
        "overspend_usd": str(overspend), "max_affordable": int(BUDGET_USD / unit), "statuses": counts,
        "served_in_burst": served_burst,
        "after_sync_cycles": {"requests": len(after_sync), "served": sum(1 for s in after_sync if s == 200)},
        "after_counter_lost": {"requests": len(after_loss), "served": sum(1 for s in after_loss if s == 200)},
        "postgres_mirror_usd": mirrored[0] if mirrored else None,
        "size": {"budget_usd": str(SIZE_BUDGET_USD), "max_tokens_asked": SIZE_OUTPUT_TOKENS,
                 "max_tokens_status": asked, "prompt_chars": SIZE_PROMPT_CHARS, "long_prompt_status": long_prompt,
                 "refused_that_reached_provider": refused_reached, "small_request_status": small},
    }


def _rand(n, alphabet=string.ascii_letters + string.digits):
    return "".join(random.choice(alphabet) for _ in range(n))


def _marker(prefix):
    """A random text that a proof follows through the gateway and that no DLP pattern takes.
    No digits: the card pattern has no check digit and no word boundary, so a run of digits in
    a hex string is refused as a card number and the proof fails by chance. No vowels: the
    patterns ignore case, and letters alone could spell a key's prefix."""
    return prefix + "-" + _rand(32, "bcdfghjklmnpqrstvwxz")


def _luhn_card(prefix="4"):
    digits = [int(d) for d in prefix] + [random.randint(0, 9) for _ in range(15 - len(prefix))]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:
            d = d * 2 - 9 if d * 2 > 9 else d * 2
        total += d
    return "".join(map(str, digits)) + str((10 - total % 10) % 10)


def throwaway_private_key(encrypted=False):
    """A real Ed25519 private key, generated for this run and thrown away."""
    lock = ["-aes-256-cbc", "-pass", "pass:" + uuid.uuid4().hex] if encrypted else []
    return subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", *lock], check=True,
                          capture_output=True, text=True).stdout.strip()


def synthetic_secrets():
    """One random value per secret type the gateway detects (core.py DLP_PATTERNS)."""
    up = string.ascii_uppercase + string.digits
    b64 = string.ascii_letters + string.digits + "_-"
    return {
        "openai_key": "sk-" + _rand(48),
        "openai_project_key": "sk-proj-" + _rand(48),
        "anthropic_key": "sk-ant-api03-" + _rand(95, b64),
        "aws_key": "AKIA" + _rand(16, up),
        "stripe_live_key": "sk_live_" + _rand(28),
        "jwt": "eyJ" + _rand(20, b64) + "." + _rand(30, b64) + "." + _rand(30, b64),
        "private_key": throwaway_private_key(),
        "credit_card": _luhn_card("4"),
        "github_token": "ghp_" + _rand(36),
        "slack_token": "xoxb-" + "-".join(_rand(12, string.digits) for _ in range(2)) + "-" + _rand(24),
        "google_api_key": "AIza" + _rand(35, b64),
    }


def dlp_streamed_tool_call(tenants):
    """A secret in the arguments of a streamed tool call, sent in two fragments, is
    recorded on the request's row; the same call without one is not."""
    t = Tenant("dlpstream", Decimal("0"))
    tenants.append(t)
    for arguments in ({"key": synthetic_secrets()["openai_key"]}, {"query": "SELECT 1"}):
        asked = base64.b64encode(json.dumps(arguments).encode()).decode()
        t.sent += 1
        st, _, _ = http("POST", API + "/v1/chat/completions",
                        {"model": MODEL, "stream": True,
                         "messages": [{"role": "user", "content": "[proof:dlp:stream] [split] [args:%s]" % asked}]},
                        {"Authorization": "Bearer " + t.key})
        assert st == 200, "the streamed request was refused: %s" % st
    rows = []
    for _ in range(30):
        rows = psql("SELECT threat_detected FROM request_logs WHERE organization_id = '%s' ORDER BY created_at" % t.org)
        if len(rows) >= 2:
            break
        time.sleep(1)
    return {"ok": rows == ["t", "f"], "requests": len(rows), "flagged": rows.count("t")}


def dlp_model_names(tenants):
    """A model name that is not fit for the audit row is refused with 400, or with 451 when
    the request also holds a secret, and each such request has its row."""
    t = Tenant("dlpnames", Decimal("0"))
    tenants.append(t)
    names = [MODEL + "\x00", MODEL + "\ud800", secrets.token_urlsafe(4500)]
    key = synthetic_secrets()["openai_key"]
    with_secret = [t.chat("[proof:dlp:name] keep this: " + key, model=name)[0] for name in names]
    without = [t.chat("[proof:dlp:name] nothing secret here", model=name)[0] for name in names]
    t.sent += 1
    st, _, _ = http("POST", API + "/v1/chat/completions",
                    {"model": None, "messages": [{"role": "user", "content": "[proof:dlp:name] no name"}]},
                    {"Authorization": "Bearer " + t.key})
    without.append(st)
    rows = []
    for _ in range(30):
        rows = psql("SELECT status || ':' || threat_detected::int || ':' || length(model) "
                    "FROM request_logs WHERE organization_id = '%s'" % t.org)
        if len(rows) >= t.sent:
            break
        time.sleep(1)
    kept = [len(MODEL), len(MODEL), 512]
    wanted = (["blocked:1:%d" % n for n in kept] + ["blocked:0:%d" % n for n in kept]
              + ["blocked:0:%d" % len("unknown")])
    return {"ok": with_secret == [451] * 3 and without == [400] * 4 and sorted(rows) == sorted(wanted),
            "requests": t.sent, "rows": len(rows), "with_a_secret": with_secret, "without": without}


def _call_history(arguments):
    return [{"role": "assistant", "content": "working", "tool_calls": [
        {"id": "call_1", "type": "function", "function": {"name": "f", "arguments": arguments}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "ok"}]


def _then(content):
    return [{"role": "assistant", "content": "ok"}, {"role": "user", "content": content}]


# Each takes a text and gives what a request carries it in: messages after the first one, and
# fields of the body. Up to 1.1.12 the scan read only a message's text and a tool's definition.
DLP_FORMS = {
    "tool_call_arguments": lambda s: (_call_history(json.dumps({"k": s})), {}),
    "tool_call_arguments_escaped": lambda s: (
        _call_history('{"k": "%s"}' % "".join("\\u%04x" % ord(c) for c in s)), {}),
    "function_call_arguments": lambda s: ([{"role": "assistant", "content": "working",
                                            "function_call": {"name": "f", "arguments": json.dumps({"k": s})}}], {}),
    "message_name": lambda s: ([{"role": "assistant", "content": "ok", "name": s}], {}),
    "content_object": lambda s: (_then({"text": s}), {}),
    "content_bare_strings": lambda s: (_then([s]), {}),
    "refusal_part": lambda s: ([{"role": "assistant", "content": [{"type": "refusal", "refusal": s}]}], {}),
    "tool_result_block": lambda s: (_then([{"type": "tool_result", "tool_use_id": "t", "content": s}]), {}),
    "document_text_source": lambda s: (_then(
        [{"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": s}}]), {}),
    "part_without_type": lambda s: (_then([{"text": s}]), {}),
    "split_over_parts": lambda s: (_then([{"type": "text", "text": s[:7]}, {"type": "text", "text": s[7:]}]), {}),
    "split_over_untyped_parts": lambda s: (_then([{"text": s[:7]}, s[7:]]), {}),
    "model": lambda s: ([], {"model": s}),
    "metadata": lambda s: ([], {"metadata": {"note": s}}),
    "user": lambda s: ([], {"user": s}),
    "prediction": lambda s: ([], {"prediction": {"type": "content", "content": s}}),
    "response_format": lambda s: ([], {"response_format": {"type": "json_schema", "json_schema": {
        "name": "a", "description": s, "schema": {"type": "object"}}}}),
    "stop": lambda s: ([], {"stop": [s]}),
    "prompt_cache_key": lambda s: ([], {"prompt_cache_key": s}),
    "custom_tool": lambda s: ([], {"tools": [{"type": "custom", "custom": {"name": "f", "description": s}}]}),
    "key_beside_function": lambda s: ([], {"tools": [
        {"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}, "examples": [s]}]}),
}


def dlp_forms(tenants):
    """The same secret in every place a request can carry one, through each adapter: refused, and
    nothing of the request reaches the provider. The same request without it is served."""
    t = Tenant("dlpforms", Decimal("0"))
    tenants.append(t)
    own_provider_key(t, "google", "AIza")
    own_provider_key(t, "anthropic", "sk-ant-proof-")
    adapters = {"openai": MODEL, "anthropic": CLAUDE_MODEL, "google": GEMINI_MODEL, "local": LOCAL_MODEL}
    fake_reset()
    not_refused, not_served, sent = [], [], {name: {} for name in adapters}
    for adapter, model in adapters.items():
        for form, build in DLP_FORMS.items():
            if form == "model" and adapter != "openai":  # the name picks the adapter: one is enough
                continue
            for kind, text, wanted in (("secret", synthetic_secrets()["github_token"], 451),
                                       ("clean", "nothing secret here", 200)):
                if form == "model" and kind == "clean":
                    continue
                messages, fields = build(text)
                first = {"role": "user", "content": "[proof:dlpform:%s:%s:%s] hi" % (kind, adapter, form)}
                t.sent += 1
                st, _, _ = http("POST", API + "/v1/chat/completions",
                                {"model": model, "messages": [first] + messages, **fields},
                                {"Authorization": "Bearer " + t.key})
                if st != wanted:
                    (not_refused if kind == "secret" else not_served).append("%s:%s:%s" % (adapter, form, st))
    bodies = json.dumps([r["body"] for r in fake_requests() + fake_gemini()])
    reached = sorted(set(re.findall(r"\[proof:dlpform:secret:[a-z]+:[a-z_]+\]", bodies)))
    for adapter in adapters:
        sent[adapter] = {"forms": len([f for f in DLP_FORMS if adapter == "openai" or f != "model"]),
                         "clean_arrived": len(set(re.findall(r"\[proof:dlpform:clean:%s:[a-z_]+\]" % adapter, bodies)))}
    arrived = all(v["clean_arrived"] == len(DLP_FORMS) - 1 for v in sent.values())
    # The one request whose model name was the secret left a row, and the row does not hold it.
    named = []
    for _ in range(30):
        named = psql("SELECT CASE WHEN model ~ 'ghp_' THEN 'kept' ELSE model END FROM request_logs "
                     "WHERE organization_id = '%s' AND model ~ '(ghp_|REDACTED)'" % t.org)
        if named:
            break
        time.sleep(1)
    unnamed = named == ["[REDACTED_GITHUB_TOKEN]"]
    return {"ok": not not_refused and not not_served and not reached and arrived and unnamed, "forms": len(DLP_FORMS),
            "adapters": sent, "not_refused": not_refused, "clean_not_served": not_served,
            "secret_requests_that_reached_a_provider": reached, "row_of_a_model_named_by_a_secret": named}


def proof_dlp(results, tenants):
    t = Tenant("dlp", Decimal("0"))
    tenants.append(t)
    fake_reset()
    secrets = synthetic_secrets()
    per_type = {}
    for name, value in secrets.items():
        st, _ = t.chat("[proof:dlp:%s] please keep this safe: %s" % (name, value))
        per_type[name] = {"status": st}
    # A clean control request must still go through.
    control_status, _ = t.chat("[proof:dlp:control] nothing secret here")
    bodies = json.dumps(fake_requests())
    reached = [name for name, value in secrets.items() if value in bodies or value.replace("\n", "\\n") in bodies]
    for name in secrets:
        per_type[name]["reached_provider"] = name in reached
    streamed = dlp_streamed_tool_call(tenants)
    names = dlp_model_names(tenants)
    forms = dlp_forms(tenants)
    # The scan is linear: a prompt built for the 1.1.0 patterns' worst case is answered in seconds,
    # and so is one in the arguments of a tool call sent back as history.
    # Last on purpose: a scan that is not linear holds the engine, and a step after it would not finish.
    hostile = "[proof:dlp:linear] " + "%" * DLP_HOSTILE_CHARS + " " + "eyJ" * (DLP_HOSTILE_CHARS // 3)
    started = time.time()
    linear_status, _ = t.chat(hostile)
    linear_s = round(time.time() - started, 2)
    arguments = json.dumps({"q": "%" * DLP_HOSTILE_CHARS + " " + "eyJ" * (DLP_HOSTILE_CHARS // 3) + "\\" * 1000})
    started = time.time()
    t.sent += 1
    history_status, _, _ = http("POST", API + "/v1/chat/completions",
                                {"model": MODEL, "messages": [{"role": "user", "content": "[proof:dlp:linear] hi"}]
                                 + _call_history(arguments)},
                                {"Authorization": "Bearer " + t.key})
    history_s = round(time.time() - started, 2)
    # And one for the shape of a file: a field that may hold one, with line breaks and then no file.
    odd_file = "a" + "\n" * DLP_HOSTILE_CHARS + "!"
    started = time.time()
    t.sent += 1
    file_status, _, _ = http("POST", API + "/v1/chat/completions",
                             {"model": MODEL, "messages": [{"role": "user", "content": [
                                 {"type": "text", "text": "[proof:dlp:linear] hi"},
                                 {"type": "input_audio", "input_audio": {"data": odd_file, "format": "wav"}}]}]},
                             {"Authorization": "Bearer " + t.key})
    file_s = round(time.time() - started, 2)
    linear_ok = (linear_status == 200 and linear_s < DLP_LINEAR_LIMIT_S
                 and history_status == 200 and history_s < DLP_LINEAR_LIMIT_S
                 and file_status == 200 and file_s < DLP_LINEAR_LIMIT_S)
    ok = not reached and control_status == 200 and linear_ok and streamed["ok"] and names["ok"] and forms["ok"]
    results["dlp"] = {"ok": ok, "secret_types": len(secrets), "reached_provider": len(reached),
                      "reached_types": reached, "control_request_status": control_status,
                      "hostile_prompt": {"chars": len(hostile), "status": linear_status, "seconds": linear_s,
                                         "limit_seconds": DLP_LINEAR_LIMIT_S},
                      "hostile_tool_call_history": {"chars": len(arguments), "status": history_status,
                                                    "seconds": history_s},
                      "hostile_file_field": {"chars": len(odd_file), "status": file_status, "seconds": file_s},
                      "forms": forms, "streamed_tool_calls": streamed, "model_names": names, "per_type": per_type}


def proof_kill(results, tenants):
    t = Tenant("kill", Decimal("0"))
    tenants.append(t)
    fake_reset()
    agent_id, session_id = t.agent_session()
    headers = {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id}
    # Another tenant must not be able to kill this session.
    intruder = Tenant("intruder", Decimal("0"))
    foreign_status, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session_id), None,
                                {"Authorization": "Bearer " + intruder.key})

    log, stop = [], threading.Event()
    log_lock = threading.Lock()

    def worker():
        while not stop.is_set():
            started = time.time()
            st, _ = t.chat("[proof:kill:%.6f] step" % started, headers)
            with log_lock:
                log.append((started, time.time(), st))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for th in threads:
        th.start()
    time.sleep(2.0)
    kill_sent = time.time()
    kst, kbody, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session_id), None, {"Authorization": "Bearer " + t.key})
    kill_done = time.time()
    time.sleep(3.0)
    stop.set()
    for th in threads:
        th.join()

    served = tagged(fake_requests(), "[proof:kill:")
    started_at = [float(re.search(r"\[proof:kill:([0-9.]+)\]", text).group(1)) for _, text in served]
    before = sum(1 for x in started_at if x < kill_sent)
    after = sum(1 for x in started_at if x > kill_done)
    blocked = sorted(end for start, end, st in log if start >= kill_sent and st in (409, 410))
    first_block_ms = round((blocked[0] - kill_sent) * 1000) if blocked else None
    late_ok = sum(1 for start, _, st in log if start > kill_done and st == 200)
    # The session's row says who killed it, when and why: that is what an operator reads afterwards.
    row = psql("SELECT status, kill_requested_at IS NOT NULL, kill_requested_by IS NOT NULL, coalesce(kill_reason, ''), "
               "ended_at IS NOT NULL FROM agent_sessions WHERE id = '%s'" % session_id)
    row_records_the_kill = row == ["killed|t|t|manual_kill|t"]
    ok = (kst == 200 and foreign_status == 404 and before >= 1 and after == 0 and late_ok == 0
          and first_block_ms is not None and row_records_the_kill)
    results["kill"] = {
        "ok": ok, "kill_status": kst, "foreign_tenant_kill_status": foreign_status,
        "kill_call_ms": round((kill_done - kill_sent) * 1000),
        "first_blocked_response_ms": first_block_ms, "reached_provider_before_kill": before,
        "reached_provider_after_kill": after, "requests_after_kill": sum(1 for s0, _, _ in log if s0 > kill_done),
        "answered_200_after_kill": late_ok, "row_records_the_kill": row_records_the_kill,
        "statuses": {str(k): sum(1 for _, _, s1 in log if s1 == k) for k in sorted({s1 for _, _, s1 in log})},
    }


def proof_local(results, tenants):
    """A local model gets the same gateway as a hosted one. Requests for vllm/... reach the fake
    with no provider key configured (the prefix is the gateway's, not the server's); a budget
    caps them at the operator's price per million tokens; a secret in one never reaches the
    server; a killed session's next request does not either."""
    t = Tenant("local", LOCAL_BUDGET_USD)
    tenants.append(t)
    fake_reset()
    statuses = [t.chat("[proof:local:budget:%d] ping" % i, model=LOCAL_MODEL)[0] for i in range(LOCAL_REQUESTS)]
    served_rows = tagged(fake_requests(), "[proof:local:budget:")
    served = len(served_rows)
    models_sent = sorted({r["body"].get("model") for r, _ in served_rows})
    spent = LOCAL_UNIT_USD * served
    overspend = max(Decimal(0), spent - LOCAL_BUDGET_USD)
    counts = {str(c): statuses.count(c) for c in sorted(set(statuses))}

    d = Tenant("local_dlp", Decimal("0"))
    tenants.append(d)
    secrets = synthetic_secrets()
    dlp_statuses = {name: d.chat("[proof:local:dlp:%s] keep this safe: %s" % (name, value), model=LOCAL_MODEL)[0]
                    for name, value in secrets.items()}
    control_status, _ = d.chat("[proof:local:dlp:control] nothing secret here", model=LOCAL_MODEL)
    bodies = json.dumps(fake_requests())
    reached = [name for name, value in secrets.items() if value in bodies or value.replace("\n", "\\n") in bodies]

    k = Tenant("local_kill", Decimal("0"))
    tenants.append(k)
    agent_id, session_id = k.agent_session()
    headers = {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id}
    before_status, _ = k.chat("[proof:local:kill:before] step", headers, model=LOCAL_MODEL)
    kill_status, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session_id), None, {"Authorization": "Bearer " + k.key})
    after = [k.chat("[proof:local:kill:after:%d] step" % i, headers, model=LOCAL_MODEL)[0] for i in range(5)]
    reached_after_kill = len(tagged(fake_requests(), "[proof:local:kill:after:"))

    ok = (served >= 1 and served == statuses.count(200) and counts.get("402", 0) >= 1 and overspend == 0
          and models_sent == ["proof-model"]
          and not reached and all(st == 451 for st in dlp_statuses.values()) and control_status == 200
          and before_status == 200 and kill_status == 200 and all(st == 410 for st in after) and reached_after_kill == 0)
    results["local"] = {
        "ok": ok, "model": LOCAL_MODEL, "model_sent_to_server": models_sent,
        "budget_usd": str(LOCAL_BUDGET_USD), "unit_cost_usd": str(LOCAL_UNIT_USD), "requests": len(statuses),
        "served_by_server": served, "max_affordable": int(LOCAL_BUDGET_USD / LOCAL_UNIT_USD), "spent_usd": str(spent),
        "overspend_usd": str(overspend), "statuses": counts,
        "dlp": {"secret_types": len(secrets), "refused_451": sum(1 for st in dlp_statuses.values() if st == 451),
                "reached_server": len(reached), "control_request_status": control_status},
        "kill": {"before_status": before_status, "kill_status": kill_status, "statuses_after": after,
                 "reached_server_after_kill": reached_after_kill},
    }


def spend_counter(project):
    """The project's spend counter in Redis, as a Decimal (None before its first request)."""
    v = redis_cli("GET", "project_spend:" + project).strip()
    return Decimal(v) if v else None


def request_log_counts(org):
    """request_logs rows of an organization by status."""
    out = {}
    for line in psql("SELECT status || ':' || count(*) FROM request_logs WHERE organization_id = '%s' GROUP BY status" % org):
        status, n = line.rsplit(":", 1)
        out[status] = int(n)
    return out


def proof_providererrors(results, tenants):
    """A request the provider could not serve is still audited. The budget reserved for it comes back
    when the provider answered with an error, and stays spent when the provider had the request and
    did not answer. Up to 1.1.3 such requests left no row. Up to 1.1.12 an unanswered one gave its
    reservation back, so requests that outlasted the gateway's wait spent past a budget with no limit."""
    t = Tenant("providererrors", PROVIDER_ERROR_BUDGET_USD)
    tenants.append(t)
    fake_reset()
    assert t.chat("[proof:providererrors:warm] ping")[0] == 200
    time.sleep(2)  # the served request's row is written after its response
    rows_before, spend_before = request_log_counts(t.org), spend_counter(t.project)
    assert spend_before is not None and rows_before == {"success": 1}, "the warm-up request left %s" % rows_before

    jobs = [(m, i) for m in PROVIDER_ERROR_MODES for i in range(PROVIDER_ERRORS_PER_MODE)]
    with ThreadPoolExecutor(len(jobs)) as pool:
        answers = list(pool.map(lambda j: (j[0], t.chat("[fail:%s] [proof:providererrors:%s:%d] ping" % (j[0], j[0], j[1]),
                                                        timeout=PROVIDER_ERROR_WAIT_S)[0]), jobs))
    statuses = {m: sorted(st for mm, st in answers if mm == m) for m in PROVIDER_ERROR_MODES}
    reached = len(tagged(fake_requests(), "[fail:"))
    time.sleep(1)
    rows_after, spend_after = request_log_counts(t.org), spend_counter(t.project)

    # What the budget still buys: what was not spent or kept, and then no more.
    unit = unit_cost()
    kept = spend_after - spend_before
    marked = int(psql("SELECT count(*) FROM request_logs WHERE organization_id = '%s' AND threat_type = 'no_answer'"
                      % t.org)[0])
    affordable = int((PROVIDER_ERROR_BUDGET_USD - spend_after) / unit)
    served = [t.chat("[proof:providererrors:after:%d] ping" % i)[0] for i in range(affordable)]
    over = t.chat("[proof:providererrors:over] ping")[0]

    n = len(jobs)
    unanswered = PROVIDER_ERRORS_PER_MODE * sum(1 for m in PROVIDER_ERROR_MODES if m != "500")
    ok = (all(statuses[m] == [PROVIDER_ERROR_STATUS[m]] * PROVIDER_ERRORS_PER_MODE for m in PROVIDER_ERROR_MODES)
          and reached == n
          and rows_after.get("error") == n and sum(rows_after.values()) == sum(rows_before.values()) + n
          and marked == unanswered and abs(kept - unanswered * unit) < Decimal("0.000002")
          and served.count(200) == affordable and over == 402)
    results["providererrors"] = {
        "ok": ok, "failed_requests": n, "modes": list(PROVIDER_ERROR_MODES), "reached_provider": reached,
        "statuses": statuses, "audit_rows_error": rows_after.get("error", 0), "audit_rows_before": rows_before,
        "audit_rows_after": rows_after, "budget_usd": str(PROVIDER_ERROR_BUDGET_USD), "reservation_usd": str(unit),
        "spend_before_usd": str(spend_before), "spend_after_usd": str(spend_after),
        "unanswered_requests": unanswered, "rows_marked_no_answer": marked, "kept_reservations_usd": str(kept),
        "served_after": served.count(200), "affordable": affordable, "next_request_status": over,
    }


def own_provider_key(tenant, provider, prefix):
    """Give the tenant's organization a provider key of its own: made inside Postgres, stored in the
    bundled vault and pointed at by the organization's providers row, as the dashboard does. The
    value comes back on stdout only, so it is on no command line. Returns it for comparison."""
    out = psql(
        "WITH k AS (SELECT '%(prefix)s' || substr(translate(encode(gen_random_bytes(30), 'base64'), '+/=', '-_x'), 1, 35) AS v), "
        "s AS (SELECT vault.create_secret(k.v, 'proof_%(provider)s_%(run)s') AS id, k.v FROM k), "
        "p AS (INSERT INTO providers (organization_id, user_id, provider_name, key_secret_id) "
        "SELECT '%(org)s', (SELECT user_id FROM projects WHERE id = '%(project)s'), '%(provider)s', s.id FROM s RETURNING 1) "
        "SELECT s.v FROM s, p" % {"prefix": prefix, "provider": provider, "run": uuid.uuid4().hex[:10],
                                  "org": tenant.org, "project": tenant.project})
    assert len(out) == 1 and out[0].startswith(prefix) and len(out[0]) == len(prefix) + 35, "storing a %s key failed" % provider
    return out[0]


def proof_providerkeys(results, tenants):
    """Each organization's requests leave with its own provider key. Up to 1.1.1 the Gemini adapter
    gave its key to Google's SDK through a setting of the whole process, so requests of two
    organizations in flight together could leave with each other's key (20 of 40 alternating
    requests did, against a recording fake)."""
    a = Tenant("providerkeys_a", Decimal("0"))
    b = Tenant("providerkeys_b", Decimal("0"))
    tenants += [a, b]
    keys = {"a": own_provider_key(a, "google", "AIza"), "b": own_provider_key(b, "google", "AIza")}
    assert keys["a"] != keys["b"]
    fake_reset()
    who = {"a": a, "b": b}

    def one(i):
        label = "ab"[i % 2]
        return who[label].chat("[proof:providerkeys:%s:%d] ping" % (label, i), model=GEMINI_MODEL)[0]

    with ThreadPoolExecutor(GEMINI_CONCURRENCY) as pool:
        statuses = list(pool.map(one, range(GEMINI_REQUESTS)))
    seen = [r for r in fake_gemini() if r["text"].startswith("[proof:providerkeys:")]
    owner = lambda r: r["text"].split(":")[2]
    crossed = [r for r in seen if r["key"] == keys["b" if owner(r) == "a" else "a"]]
    unknown = [r for r in seen if r["key"] not in keys.values()]
    per_org = {label: sum(1 for r in seen if owner(r) == label and r["key"] == keys[label]) for label in keys}
    ok = (len(statuses) == GEMINI_REQUESTS and statuses.count(200) == GEMINI_REQUESTS and len(seen) == GEMINI_REQUESTS
          and not crossed and not unknown and all(n == GEMINI_REQUESTS // 2 for n in per_org.values()))
    results["providerkeys"] = {
        "ok": ok, "model": GEMINI_MODEL, "organizations": 2, "requests": len(statuses), "concurrent": GEMINI_CONCURRENCY,
        "served_by_fake": len(seen), "with_own_key": sum(per_org.values()),
        "with_the_other_organizations_key": len(crossed), "with_another_key": len(unknown),
        "statuses": {str(c): statuses.count(c) for c in sorted(set(statuses))},
    }


def proof_tenancy(results, tenants):
    """Another tenant's requests carrying this tenant's agent and session ids are refused."""
    owner = Tenant("tenancy-owner", Decimal("0"))
    other = Tenant("tenancy-other", Decimal("0"))
    tenants += [owner, other]
    fake_reset()
    agent_id, session_id = owner.agent_session()
    attempts = ([{"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id}] * 10
                + [{"X-Oxy-Session-Id": session_id}] * 10 + [{"X-Oxy-Agent-Id": agent_id}] * 5)
    statuses = [other.chat("[proof:tenancy:foreign:%d] step" % i, h)[0] for i, h in enumerate(attempts)]
    control, _ = owner.chat("[proof:tenancy:own] step", {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id})
    reached = len(tagged(fake_requests(), "[proof:tenancy:foreign:"))
    on_owner_agent = psql("SELECT count(*) FROM request_logs WHERE organization_id = '%s' AND (agent_id = '%s' OR session_id = '%s')"
                          % (other.org, agent_id, session_id))
    on_owner_agent = int(on_owner_agent[0]) if on_owner_agent else None
    ok = all(st == 403 for st in statuses) and reached == 0 and control == 200 and on_owner_agent == 0
    results["tenancy"] = {
        "ok": ok, "foreign_requests": len(statuses), "refused_403": sum(1 for st in statuses if st == 403),
        "reached_provider": reached, "logged_on_the_owners_agent": on_owner_agent, "owner_request_status": control,
        "statuses": {str(k): statuses.count(k) for k in sorted(set(statuses))},
    }


def proof_revoke(results, tenants):
    """A cached key, revoked, is refused on its very next request."""
    t = Tenant("revoke", Decimal("0"))
    tenants.append(t)
    fake_reset()
    made = http("POST", API + "/v1/api-keys", {"name": "proof-revoke"}, t.jwt_headers())
    second_key = take("creating a key", made, "secret", ok=(200, 201))
    key_id = take("creating a key", made, "id", ok=(200, 201))
    assert str(second_key).startswith("oxy_"), "creating a key failed: what it gave is not an Oxy key"
    before, _ = t.chat("[proof:revoke:before] ping", key=second_key)  # caches the key
    rst, _, _ = http("DELETE", "%s/v1/api-keys/%s" % (API, key_id), None, t.jwt_headers())
    after = [t.chat("[proof:revoke:after:%d] ping" % i, key=second_key, counted=False)[0] for i in range(10)]
    reached_after = len(tagged(fake_requests(), "[proof:revoke:after:"))
    ok = before == 200 and rst == 200 and all(s == 401 for s in after) and reached_after == 0
    results["revoke"] = {
        "ok": ok, "status_before_revoke": before, "revoke_status": rst, "requests_after_revoke": len(after),
        "refused_401": sum(1 for s in after if s == 401), "reached_provider_after_revoke": reached_after,
    }


def proof_keyrights(results, tenants):
    """An Oxy API key, the thing an agent holds, does not manage the gateway, and neither does a
    developer's own account issue keys. Up to 1.1.12 any key could make itself a spare and lift
    the organization's pause, and a developer could make a key after theirs was revoked."""
    t = Tenant("keyrights", Decimal("0"))
    tenants.append(t)
    fake_reset()
    by_key = {"Authorization": "Bearer " + t.key}
    developer = developer_of(t)
    count = lambda: int(psql("SELECT count(*) FROM api_keys k JOIN projects p ON p.id = k.project_id "
                             "WHERE p.organization_id = '%s'" % t.org)[0])
    spare = lambda headers: [http("POST", API + "/v1/api-keys", {"name": "proof-spare"}, headers)[0],
                             http("POST", "%s/management/key?projectId=%s&name=proof-spare" % (API, t.project),
                                  None, headers)[0]]
    lift = lambda headers: http("POST", API + "/v1/guardrails", {"paused": False}, headers)[0]

    keys_before = count()
    paused = http("POST", API + "/v1/guardrails", {"paused": True}, t.jwt_headers())[0]
    by_the_key = {"new_key": spare(by_key), "lift_pause": lift(by_key)}
    by_the_developer = {"new_key": spare(developer), "lift_pause": lift(developer)}
    held = [t.chat("[proof:keyrights:held:%d] ping" % i)[0] for i in range(3)]
    reached = len(tagged(fake_requests(), "[proof:keyrights:held:"))
    keys_after = count()
    resumed = lift(t.jwt_headers())
    served = t.chat("[proof:keyrights:resumed] ping")[0]

    refused = all(status in (401, 403) for answers in (by_the_key, by_the_developer)
                  for status in answers["new_key"] + [answers["lift_pause"]])
    ok = (paused == 200 and refused and keys_after == keys_before and reached == 0
          and all(status == 403 for status in held) and resumed == 200 and served == 200)
    results["keyrights"] = {
        "ok": ok, "pause_status": paused, "by_an_api_key": by_the_key, "by_a_developer": by_the_developer,
        "keys_before": keys_before, "keys_after": keys_after, "requests_while_paused": held,
        "reached_provider_while_paused": reached, "resume_by_owner": resumed, "request_after": served,
    }


def proof_sharedkeys(results, tenants):
    """The operator's own provider key serves only the organizations the operator names. Up to
    1.1.12 it served every organization without a key of its own, and anyone can sign up."""
    named = Tenant("sharedkeys-named", Decimal("0"))
    stranger = Tenant("sharedkeys-stranger", Decimal("0"))
    tenants.extend([named, stranger])
    fake_reset()
    try:
        engine_with(PROOFS_SHARED_KEYS=named.org)
        served = named.chat("[proof:sharedkeys:named] ping")[0]
        refused = [stranger.chat("[proof:sharedkeys:stranger:%d] ping" % i)[0] for i in range(5)]
    finally:
        engine_with(PROOFS_SHARED_KEYS="")  # the overlay's own value again
    reached = len(tagged(fake_requests(), "[proof:sharedkeys:stranger:"))
    ok = served == 200 and refused == [400] * len(refused) and reached == 0
    results["sharedkeys"] = {
        "ok": ok, "named_organization_status": served, "other_organization_statuses": refused,
        "reached_provider_from_the_other": reached,
    }


def proof_failclosed(results, tenants):
    """Redis stops answering: what it guards is refused or decided by the database, never served unchecked."""
    budgeted = Tenant("failclosed-budget", BUDGET_USD)
    killer = Tenant("failclosed-kill", Decimal("0"))
    control = Tenant("failclosed-control", Decimal("0"))
    tenants += [budgeted, killer, control]
    agent_id, session_id = killer.agent_session()
    for t in (budgeted, killer, control):
        assert t.chat("[proof:failclosed:warmup] ping")[0] == 200, "warm-up request failed"
    kst, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session_id), None, {"Authorization": "Bearer " + killer.key})
    assert kst == 200, "kill failed: %s" % kst
    fake_reset()
    session_headers = {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id}
    jobs = ([("budget", budgeted, None)] * 4 + [("kill", killer, session_headers)] * 4 + [("control", control, None)] * 2)
    compose("pause", "redis")
    paused_at = time.time()
    try:
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            out = list(pool.map(lambda j: (j[0], j[1].chat("[proof:failclosed:%s] ping" % j[0], j[2])[0]), jobs))
    finally:
        compose("unpause", "redis")
    paused_for = round(time.time() - paused_at, 1)
    for _ in range(30):
        if redis_cli("PING").strip() == "PONG":
            break
        time.sleep(1)
    served = fake_requests()
    by = {k: [st for kind, st in out if kind == k] for k in ("budget", "kill", "control")}
    reached = {k: len(tagged(served, "[proof:failclosed:%s]" % k)) for k in by}
    ok = (reached["budget"] == 0 and reached["kill"] == 0
          and all(st in (402, 503) for st in by["budget"]) and all(st in (409, 410, 503) for st in by["kill"]))
    results["failclosed"] = {
        "ok": ok, "redis_paused_seconds": paused_for,
        "budgeted": {"requests": len(by["budget"]), "statuses": by["budget"], "reached_provider": reached["budget"]},
        "killed_session": {"requests": len(by["kill"]), "statuses": by["kill"], "reached_provider": reached["kill"]},
        "unguarded_control": {"requests": len(by["control"]), "statuses": by["control"], "reached_provider": reached["control"]},
    }


def _schema_functions():
    """Every function in db/schema.sql with its argument names and types."""
    text = (ROOT / "db" / "schema.sql").read_text()
    out = {}
    for name, args in re.findall(r"CREATE OR REPLACE FUNCTION\s+(?:public\.)?(\w+)\s*\((.*?)\)\s*RETURNS", text, re.S):
        params = []
        for part in [a.strip() for a in args.split(",") if a.strip()]:
            bits = part.split()
            if len(bits) >= 2 and bits[0].upper() not in ("IN", "OUT", "INOUT"):
                params.append((bits[0], bits[1].upper()))
        out[name] = params
    return out


def _dummy(sqltype):
    if sqltype.startswith("UUID"):
        return str(uuid.uuid4())
    if sqltype.startswith(("INT", "BIGINT", "SMALLINT", "NUMERIC", "DECIMAL", "REAL", "DOUBLE")):
        return 0
    if sqltype.startswith("BOOL"):
        return False
    if sqltype.startswith("JSON"):
        return {}
    return "proof"


def _rpc_denied(status, payload):
    """PostgREST's answer to a call the database refused: 401 or 403, SQLSTATE 42501."""
    return status in (401, 403) or (isinstance(payload, dict) and payload.get("code") == "42501")


def _function_creators():
    """The roles that make functions on this stack: every owner of a function in a schema PostgREST
    serves (public, auth), and postgres, which runs db/schema.sql and the operator's psql."""
    owners = psql("SELECT DISTINCT pg_get_userbyid(p.proowner) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                  "WHERE n.nspname IN ('public', 'auth')")
    return sorted(set(owners) | {"postgres"})


# A function made after the schema ran, in each language: a SQL function can be planned into the query and a
# plpgsql one cannot, and a browser role must be refused by either.
LATER_FUNCTIONS = (
    ("sql", "LANGUAGE sql AS 'SELECT current_user::text'"),
    ("plpgsql", "LANGUAGE plpgsql AS $f$ BEGIN RETURN current_user::text; END $f$"),
)
LATER_ROUNDS = 12  # calls per role: the pooled connections are not all the same one


def _browser_call(url, headers):
    """One call as a browser role. A refusal is final; any other answer but 200 (a 5xx while the
    pool is busy, a 404 while the schema cache reloads) is asked again."""
    for _ in range(4):
        st, payload, _ = http("POST", url, {}, headers)
        if st == 200 or _rpc_denied(st, payload):
            break
        time.sleep(1)
    return st, payload


def _functions_made_later(roles, creators):
    """A function made after the schema ran, by each role that makes functions, in each schema
    PostgREST serves and in each language (LATER_FUNCTIONS): the browser roles must not be able to
    execute it, however many times and on whichever pooled connection it is called after the
    engine's role has. Returns (checked, open, details), open as "schema.function by creator (language)
    as role: answered n of m calls (HTTP, ran as, has_function_privilege; ACLs)" for each that a
    browser role could call; details is the same for every function made, open or not."""
    checked, open_, details = [], [], []
    details.append("roles (superuser, inherits, bypass RLS): " + ", ".join(psql(
        "SELECT rolname || ' ' || rolsuper || '/' || rolinherit || '/' || rolbypassrls FROM pg_roles "
        "WHERE rolname IN ('anon', 'authenticated', 'service_role', 'authenticator', 'postgres') ORDER BY 1")))
    details.append("memberships: " + ", ".join(psql(
        "SELECT member::regrole || ' in ' || roleid::regrole FROM pg_auth_members "
        "WHERE member::regrole::text IN ('anon', 'authenticated', 'service_role', 'authenticator') "
        "OR roleid::regrole::text IN ('anon', 'authenticated', 'service_role', 'authenticator') ORDER BY 1")))
    for creator in creators:
        for schema in ("public", "auth"):
            if psql("SELECT has_schema_privilege('%s', '%s', 'CREATE')" % (creator, schema)) != ["t"]:
                continue  # this role cannot make a function there
            for language, body in LATER_FUNCTIONS:
                name = "oxyproof_%s" % uuid.uuid4().hex[:10]
                qualified = "%s.%s" % (schema, name)
                label = "%s by %s (%s)" % (qualified, creator, language)
                url, profile = "%s/rest/v1/rpc/%s" % (SUPA, name), {"Content-Profile": schema}
                try:
                    psql("SET ROLE \"%s\"; CREATE FUNCTION %s() RETURNS text %s; RESET ROLE;" % (creator, qualified, body))
                    # The engine's role is given it so that PostgREST can be seen to serve the function:
                    # a refusal below is then the browser role's own, never a function PostgREST does not know.
                    psql("GRANT EXECUTE ON FUNCTION %s() TO service_role; NOTIFY pgrst, 'reload schema'" % qualified)
                    served, served_as = False, None
                    for _ in range(30):
                        st, payload, _ = http("POST", url, {}, {**SERVICE_HEADERS, **profile})
                        if st == 200:
                            served, served_as = True, payload
                            break
                        time.sleep(1)
                    checked.append(label)
                    acl = " ".join(psql("SELECT coalesce(proacl::text, 'NULL') FROM pg_proc WHERE oid = '%s()'::regprocedure" % qualified))
                    default_acl = " ".join(psql(
                        "SELECT CASE WHEN defaclnamespace = 0 THEN 'global' ELSE defaclnamespace::regnamespace::text END || ' ' || defaclacl::text "
                        "FROM pg_default_acl WHERE defaclobjtype = 'f' AND defaclrole = '%s'::regrole ORDER BY 1" % creator)) or "none"
                    note = "proacl %s, default ACL of %s: %s" % (acl, creator, default_acl)
                    details.append("%s: service_role ran it as %s; %s" % (label, served_as, note))
                    if not served:
                        open_.append("%s: PostgREST never served it (%s)" % (label, note))
                        continue
                    answered = {role: [] for role in roles}
                    other = {role: [] for role in roles}
                    for _ in range(LATER_ROUNDS):
                        # the engine's role first, then each browser role
                        http("POST", url, {}, {**SERVICE_HEADERS, **profile})
                        for role, hdrs in roles.items():
                            st, payload = _browser_call(url, {**hdrs, **profile})
                            if st == 200:
                                answered[role].append(payload)
                            elif not _rpc_denied(st, payload):
                                other[role].append(st)
                    for role in roles:
                        held = psql("SELECT has_function_privilege('%s', '%s()', 'EXECUTE')" % (role, qualified)) == ["t"]
                        outcome = "answered %d of %d calls (ran as %s), another status on %d (%s), has_function_privilege %s" % (
                            len(answered[role]), LATER_ROUNDS, sorted(set(answered[role])) or "-", len(other[role]),
                            sorted(set(other[role])) or "-", held)
                        details.append("%s as %s: %s" % (label, role, outcome))
                        if held or answered[role] or other[role]:
                            open_.append("%s as %s: %s; %s" % (label, role, outcome, note))
                finally:
                    psql("DROP FUNCTION IF EXISTS %s(); NOTIFY pgrst, 'reload schema'" % qualified)
    return checked, open_, details


def _provider_key_function(t, other):
    """fn_decrypt_provider_key answers the engine for the organization the secret belongs to, and
    refuses, by its own check, another organization and a browser role that was handed EXECUTE
    (the REVOKE is not the only thing between a key and the browser). The key is a canary; it
    never reaches the results."""
    canary = "sk-proof-vault-" + uuid.uuid4().hex
    owner = psql("SELECT user_id FROM organization_members WHERE organization_id = '%s' LIMIT 1" % t.org)[0]
    secret = psql("SELECT key_secret_id FROM fn_update_provider_key('%s', '%s', 'openai', '%s')" % (t.org, owner, canary))[0]
    url = SUPA + "/rest/v1/rpc/fn_decrypt_provider_key"
    body = {"p_secret_id": secret, "p_organization_id": t.org}
    browser = {"anon": {"apikey": ANON}, "authenticated": {"apikey": ANON, "Authorization": "Bearer " + t.jwt}}
    out, refused = {}, {}
    try:
        st, payload, _ = http("POST", url, body, SERVICE_HEADERS)
        out["engine_call_answered"] = st == 200 and isinstance(payload, dict) and payload.get("decrypted_secret") == canary
        st, payload, _ = http("POST", url, {**body, "p_organization_id": other.org}, SERVICE_HEADERS)
        out["other_organization_refused"] = _rpc_denied(st, payload) and canary not in json.dumps(payload)
        psql("GRANT EXECUTE ON FUNCTION fn_decrypt_provider_key(UUID, UUID) TO anon, authenticated")
        try:
            for role, hdrs in browser.items():
                st, payload, _ = http("POST", url, body, hdrs)
                refused[role] = _rpc_denied(st, payload) and canary not in json.dumps(payload)
        finally:
            psql("REVOKE EXECUTE ON FUNCTION fn_decrypt_provider_key(UUID, UUID) FROM anon, authenticated")
        out["browser_roles_refused_with_execute"] = refused
    finally:
        psql("DELETE FROM providers WHERE key_secret_id = '%s'; DELETE FROM vault.secrets WHERE name LIKE '%%%s%%'" % (secret, secret))
    out["ok"] = bool(out.get("engine_call_answered") and out.get("other_organization_refused")
                     and refused and all(refused.values()))
    return out


def proof_surface(results, tenants):
    """The browser roles cannot call the engine's database functions, the ones made later included,
    or read unprotected tables; the provider-key function checks its caller and organization itself."""
    t = Tenant("surface", Decimal("0"))
    other = Tenant("surface-other", Decimal("0"))
    tenants.extend([t, other])
    roles = {"anon": {"apikey": ANON}, "authenticated": {"apikey": ANON, "Authorization": "Bearer " + t.jwt}}
    reachable = []
    funcs = _schema_functions()
    for name, params in funcs.items():
        if name.startswith(("trg_", "trigger_", "update_updated_at", "handle_")):
            continue  # trigger functions cannot be called through /rpc
        body = {p: _dummy(ty) for p, ty in params}
        for role, hdrs in roles.items():
            st, payload, _ = http("POST", "%s/rest/v1/rpc/%s" % (SUPA, name), body, hdrs)
            if not _rpc_denied(st, payload) and st != 404:
                reachable.append("%s as %s (HTTP %s)" % (name, role, st))
    creators = _function_creators()
    later_checked, later_open, later_details = _functions_made_later(roles, creators)
    key_function = _provider_key_function(t, other)
    leaked = []
    for table in ("admin_audit_logs", "notification_settings", "org_monthly_usage", "webhooks"):
        for role, hdrs in roles.items():
            st, payload, _ = http("GET", "%s/rest/v1/%s?select=*&limit=1" % (SUPA, table), None, hdrs)
            if st == 200 and payload:
                leaked.append("%s readable as %s" % (table, role))
        st, _, _ = http("POST", "%s/rest/v1/webhooks" % SUPA, {"organization_id": t.org, "url": "https://example.com/hook"},
                        {**roles["anon"], "Prefer": "return=minimal"})
        if st in (200, 201, 204):
            leaked.append("webhooks writable as anon")
            break
    # Row-level security on every table, and no policy that opens a whole table to
    # the browser roles (PUBLIC, anon, authenticated). Three catalogs are public by
    # design and readable only.
    tables_total = psql("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'public' AND c.relkind = 'r'")
    without_rls = psql("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = 'public' AND c.relkind = 'r' AND NOT c.relrowsecurity ORDER BY 1")
    open_policies = psql("SELECT tablename || ' ' || policyname || ' ' || cmd FROM pg_policies "
                         "WHERE schemaname = 'public' AND roles && ARRAY['public', 'anon', 'authenticated']::name[] "
                         "AND (qual = 'true' OR with_check = 'true') "
                         "AND NOT (cmd = 'SELECT' AND tablename IN ('achievement_types', 'prompts', 'prompt_ratings')) ORDER BY 1")
    results["surface"] = {"ok": not reachable and not leaked and not without_rls and not open_policies and bool(tables_total)
                                and bool(later_checked) and not later_open and key_function["ok"],
                          "functions_probed": len(funcs), "callable_by_browser_roles": reachable,
                          "functions_made_later": {"roles": creators, "checked": later_checked, "callable_by_browser_roles": later_open,
                                                   "details": later_details},
                          "provider_key_function": key_function,
                          "table_exposure": sorted(set(leaked)), "tables": int(tables_total[0]) if tables_total else None,
                          "tables_without_rls": without_rls, "policies_open_to_browser_roles": open_policies}


REDIS_DUMP = """
local out = {}
for _, k in ipairs(redis.call('KEYS', '*')) do
  table.insert(out, k)
  local t = redis.call('TYPE', k).ok
  if t == 'string' then table.insert(out, redis.call('GET', k))
  elseif t == 'set' then for _, m in ipairs(redis.call('SMEMBERS', k)) do table.insert(out, m) end
  elseif t == 'hash' then for _, m in ipairs(redis.call('HGETALL', k)) do table.insert(out, m) end
  elseif t == 'list' then for _, m in ipairs(redis.call('LRANGE', k, 0, -1)) do table.insert(out, m) end
  elseif t == 'zset' then for _, m in ipairs(redis.call('ZRANGE', k, 0, -1)) do table.insert(out, m) end
  end
end
return out
"""


# The line CHANGELOG 1.1.12 gives for deleting cached answers at once, as written there.
CACHE_PURGE = ('export REDISCLI_AUTH="$REDIS_PASSWORD"; redis-cli --scan --pattern "response_cache:*" '
               '| xargs -r redis-cli del; redis-cli bgrewriteaof; redis-cli bgsave schedule')


def cache_entries():
    return len([k for k in redis_cli("--scan", "--pattern", "response_cache:*").splitlines() if k.strip()])


def files_naming_the_cache():
    """The files Redis keeps on disk that still name a cache entry."""
    r = compose("exec", "-T", "redis", "sh", "-c",
                "grep -l response_cache /data/appendonlydir/* /data/dump.rdb", check=False)
    return r.stdout.split()


def proof_cachemode(results, tenants):
    """The response cache keeps whole answers, so it follows the organization's privacy mode.
    In metadata_only a repeated temperature-0 request is answered from it. After the switch to
    zero_prompt_logging the entry made before is not served and nothing new is written. The
    line that deletes earlier entries at once leaves none in Redis or in its files. Up to
    1.1.11 the mode was not looked at."""
    t = Tenant("cachemode", Decimal("0"))
    tenants.append(t)

    def twice(question):
        statuses = []
        for _ in range(2):
            status, _, _ = http("POST", API + "/v1/chat/completions",
                                {"model": MODEL, "temperature": 0, "messages": [{"role": "user", "content": question}]},
                                {"Authorization": "Bearer " + t.key})
            statuses.append(status)
            t.sent += 1
        return statuses

    def reached(question):
        return sum(1 for r in fake_requests() if question in json.dumps(r))

    fake_reset()
    before, cached = cache_entries(), _marker("cache")
    statuses = twice(cached)
    kept = {"provider_calls": reached(cached), "new_entries": cache_entries() - before}
    psql("UPDATE organizations SET privacy_mode = 'zero_prompt_logging' WHERE id = '%s'" % t.org)
    before, fresh = cache_entries(), _marker("cache")
    statuses += twice(cached) + twice(fresh)
    zero = {"provider_calls_for_the_cached_question": reached(cached) - kept["provider_calls"],
            "provider_calls_for_a_new_question": reached(fresh), "new_entries": cache_entries() - before}

    files_before = files_naming_the_cache()
    compose("exec", "-T", "redis", "sh", "-c", CACHE_PURGE)
    for _ in range(30):  # Redis rewrites its files in the background
        files_after = files_naming_the_cache()
        if not files_after:
            break
        time.sleep(1)
    purge = {"files_naming_the_cache_before": len(files_before), "entries_after": cache_entries(),
             "files_naming_the_cache_after": len(files_after)}

    ok = (statuses == [200] * 6 and kept == {"provider_calls": 1, "new_entries": 1}
          and zero == {"provider_calls_for_the_cached_question": 2, "provider_calls_for_a_new_question": 2,
                       "new_entries": 0}
          and purge["files_naming_the_cache_before"] > 0 and purge["entries_after"] == 0
          and purge["files_naming_the_cache_after"] == 0)
    results["cachemode"] = {"ok": ok, "statuses": statuses, "metadata_only": kept, "zero_prompt_logging": zero,
                            "purge": purge}


def proof_keys(results, tenants):
    """No tenant API key is in Redis: not in a key name, not in a value."""
    names = [n for n in redis_cli("--scan").splitlines() if n.strip()]
    everything = redis_cli("EVAL", REDIS_DUMP, "0")
    keys = [t.key for t in tenants]
    found = sorted({t.label for t in tenants if t.key in everything})
    cached = sum(1 for n in names if n.startswith("api_key:"))
    vault = vault_at_rest()
    ok = bool(keys) and cached >= 1 and not found and vault["ok"]
    results["keys"] = {"ok": ok, "redis_keys_scanned": len(names), "cached_key_records": cached,
                       "tenant_keys_checked": len(keys), "tenants_whose_key_is_in_redis": found, "vault": vault}


def vault_at_rest():
    """Provider keys in the bundled stack's vault (db/supabase-compat.sql). The same secret
    stored twice gives two different ciphertexts, the view gives it back, and a ciphertext
    with one byte changed fails to decrypt. Up to 1.1.0 the shim used AES-CBC with one
    all-zero IV and no integrity check: equal secrets had equal ciphertexts and a change
    went unnoticed. The secret is made inside Postgres, so no value is on a command line."""
    run = uuid.uuid4().hex[:10]
    a, b = "proof_vault_a_" + run, "proof_vault_b_" + run
    psql("SELECT vault.create_secret(v, '%s'), vault.create_secret(v, '%s') "
         "FROM (SELECT 'proof-vault-' || md5(random()::text) AS v) x" % (a, b))
    distinct = psql("SELECT count(DISTINCT secret) FROM vault.secrets WHERE name IN ('%s', '%s')" % (a, b))
    back = psql("SELECT count(*) FROM vault.decrypted_secrets x JOIN vault.decrypted_secrets y "
                "ON x.decrypted_secret = y.decrypted_secret WHERE x.name = '%s' AND y.name = '%s' "
                "AND x.decrypted_secret LIKE 'proof-vault-%%'" % (a, b))
    tampered = compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "oxy", "-At", "-v", "ON_ERROR_STOP=1", "-c",
                       "SELECT pgp_sym_decrypt(set_byte(secret, length(secret) / 2, get_byte(secret, length(secret) / 2) # 1), "
                       "vault._passphrase()) FROM vault.secrets WHERE name = '%s'" % a, check=False)
    psql("DELETE FROM vault.secrets WHERE name IN ('%s', '%s')" % (a, b))
    distinct = int(distinct[0]) if distinct else 0
    back = int(back[0]) if back else 0
    refused = tampered.returncode != 0
    return {"ok": distinct == 2 and back == 1 and refused, "same_secret_twice_distinct_ciphertexts": distinct,
            "decrypts_back": back == 1, "changed_byte_refused": refused}


def proof_mcp(results, tenants):
    """An MCP server's URL is typed in by an organization and fetched by the engine from inside
    the stack. It may be a public address or one the operator named in MCP_ALLOWED_HOSTS
    (mcp-allowed:9000 in the proofs overlay). The fake answers under both of its names and
    records which name each request used: under fake-provider:9000, or at any other address
    inside, nothing may arrive. A URL stored before the check (written straight into the
    table) is refused when the tool is called."""
    t = Tenant("mcp", Decimal("0"))
    tenants.append(t)
    fake_reset()
    refused = {}
    for url in MCP_REFUSED:
        st, body, _ = http("POST", API + "/v1/mcp/servers",
                           {"name": "proof-refused", "description": "an address inside the stack", "server_url": url},
                           t.jwt_headers())
        refused[url] = {"status": st, "said_not_allowed": "not allowed" in json.dumps(body)}
    st, reg, _ = http("POST", API + "/v1/mcp/servers",
                      {"name": "proof-allowed", "description": "the operator's own MCP server", "server_url": MCP_ALLOWED},
                      t.jwt_headers())
    allowed = {"status": st, "tools": reg.get("tools") if isinstance(reg, dict) else None}
    st_stored_row, _, _ = http("POST", SUPA + "/rest/v1/tools",
                               {"organization_id": t.org, "name": "proof_stored", "description": "stored before the check",
                                "tool_type": "mcp", "mcp_server_url": "http://fake-provider:9000"},
                               {**SERVICE_HEADERS, "Prefer": "return=minimal"})
    st_stored, body_stored, _ = http("POST", API + "/v1/mcp/invoke", {"tool_name": "proof_stored", "parameters": {}},
                                     t.jwt_headers())
    st_call, _, _ = http("POST", API + "/v1/mcp/invoke", {"tool_name": "proof_tool", "parameters": {}}, t.jwt_headers())
    hits = fake_hits()
    inside = ["%s %s (Host %s)" % (h.get("method"), h.get("path"), h.get("host")) for h in hits
              if not str(h.get("host", "")).startswith("mcp-allowed")]
    through_allowed = sorted({"%s %s" % (h.get("method"), h.get("path")) for h in hits
                              if str(h.get("host", "")).startswith("mcp-allowed")})
    ok = (all(r["status"] == 400 and r["said_not_allowed"] for r in refused.values())
          and allowed["status"] == 200 and allowed["tools"] == ["proof_tool"]
          and st_stored_row in (200, 201, 204) and st_stored == 502 and "not allowed" in json.dumps(body_stored)
          and st_call == 200 and not inside and "GET /mcp/tools" in through_allowed and "POST /mcp/call" in through_allowed)
    results["mcp"] = {"ok": ok, "refused": refused, "allowed": allowed, "stored_url_call_status": st_stored,
                      "allowed_call_status": st_call, "reached_inside": inside, "reached_allowed": through_allowed}


def tool_calls():
    """Calls that reached the fake MCP server since the last reset."""
    return sum(1 for h in fake_hits() if h.get("path") == "/mcp/call")


def developer_of(tenant):
    """A second person in the tenant's organization, with the developer role (invitations are
    not wired, so the membership row is written as an operator would): the headers they send."""
    run = uuid.uuid4().hex[:10]
    signed = http("POST", SUPA + "/auth/v1/signup",
                  {"email": "proof-developer-%s@example.com" % run, "password": "proof-" + run + "-local"}, {"apikey": ANON})
    token, user_id = take("sign-up", signed, "access_token"), take("sign-up", signed, "user", "id")
    take("adding the developer",
         http("POST", SUPA + "/rest/v1/organization_members",
              {"organization_id": tenant.org, "user_id": user_id, "role": "developer", "status": "active"},
              {**SERVICE_HEADERS, "Prefer": "return=minimal"}), ok=(200, 201, 204))
    csrf = "proofcsrf" + run
    return {"Authorization": "Bearer " + token, "X-CSRF-Token": csrf, "Cookie": "csrf_token=" + csrf}


def tool_id_of(listing, name):
    """The id of the tool of this name in the answer of GET /v1/mcp/tools."""
    tools = take("listing the tools", listing, "tools")
    found = [field(x, "id") for x in tools if field(x, "name") == name]
    assert found and found[0], "listing the tools failed: %s is not among them" % name
    return found[0]


def public_tool(org, name):
    return {"organization_id": org, "name": name, "description": "proof", "tool_type": "mcp",
            "mcp_server_url": MCP_ALLOWED, "is_public": True}


def proof_mcpaccess(results, tenants):
    """Who may change an MCP tool, which tool a call reaches, and what stops the call. Every
    refused call is counted at the tool server: none may arrive. Up to 1.1.7 a developer could
    change a tool's permissions, a tool marked public by any organization was found by name,
    a killed agent session's tool calls went out, a server's requirement or its disabling did
    not reach its tools, and a paused agent or organization still called them. The kill switch
    also has to hold however a request writes its session id, for requests to the model too."""
    t, other = Tenant("mcpaccess", Decimal("0")), Tenant("mcpother", Decimal("0"))
    tenants.extend([t, other])
    reg = http("POST", API + "/v1/mcp/servers",
               {"name": "proof-access", "description": "the operator's own MCP server", "server_url": MCP_ALLOWED},
               t.jwt_headers())
    server_url = "%s/v1/mcp/servers/%s" % (API, take("registering the server", reg, "server_id"))
    own = tool_id_of(http("GET", API + "/v1/mcp/tools?include_public=false", None, t.jwt_headers()), "proof_tool")
    served, refused = {}, {}

    def invoke(name="proof_tool", session=None, headers=None):
        """(status, body, calls that reached the tool server because of it)."""
        fake_reset()
        body = {"tool_name": name, "parameters": {}, **({"agent_session_id": session} if session else {})}
        status, answer, _ = http("POST", API + "/v1/mcp/invoke", body, headers or t.jwt_headers())
        return status, answer, tool_calls()

    def serve(case, got):
        served[case] = {"status": got[0], "reached_tool": got[2]}

    def refuse(case, want, got):
        refused[case] = {"status": got[0], "expected": want, "reached_tool": got[2]}

    serve("own_tool", invoke())

    # Who may change a tool. A held call names a session of the organization.
    agent_id, session = t.agent_session()
    developer = developer_of(t)
    permissions = "%s/v1/mcp/tools/%s/permissions" % (API, own)
    st_admin, _, _ = http("POST", permissions, {"tool_id": own, "requires_approval": True}, t.jwt_headers())
    st_developer, _, _ = http("POST", permissions, {"tool_id": own, "requires_approval": False}, developer)
    refuse("developer_calls_a_held_tool_after_trying_to_release_it", 202, invoke(session=session, headers=developer))
    http("POST", permissions, {"tool_id": own, "requires_approval": False}, t.jwt_headers())

    # The server's requirement and its switch.
    http("PATCH", server_url, {"requires_approval": True}, t.jwt_headers())
    refuse("server_requires_approval", 202, invoke(session=session))
    http("PATCH", server_url, {"requires_approval": False, "is_active": False}, t.jwt_headers())
    refuse("server_disabled", 403, invoke())
    http("PATCH", server_url, {"is_active": True}, t.jwt_headers())
    serve("server_enabled_again", invoke())

    # The agent session.
    _, others_session = other.agent_session()

    def another_session():
        """One more running session of the same agent (a plan limits agents, not sessions)."""
        st, made, _ = http("POST", "%s/v1/agents/%s/sessions" % (API, agent_id), {}, t.jwt_headers())
        assert st in (200, 201), "starting the session failed: %s %s" % (st, str(made)[:200])
        made = made.get("session") or made
        return made.get("id") or made.get("session_id")
    serve("live_session", invoke(session=session))
    refuse("another_organizations_session", 403, invoke(session=others_session))
    st_kill, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session), None, {"Authorization": "Bearer " + t.key})
    refuse("killed_session", 410, invoke(session=session))

    # One spelling of a session id. A request keeps a copy of the session for 30 seconds, and
    # a kill has to reach that copy however the next request writes the id: a tool call and a
    # request to the model.
    gateway = {}
    spellings = {"capitals": str.upper, "no_dashes": lambda s: s.replace("-", ""),
                 "braces": "{%s}".__mod__, "urn": "urn:uuid:".__add__}
    for name, spell in spellings.items():
        session = another_session()
        headers = {"X-Oxy-Session-Id": spell(session)}
        serve("tool_call_%s" % name, invoke(session=spell(session)))
        st_before, _ = t.chat("[proof:mcpaccess:%s:before] ping" % name, headers)
        http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session), None, {"Authorization": "Bearer " + t.key})
        refuse("killed_session_%s" % name, 410, invoke(session=spell(session)))
        fake_reset()
        st_after, _ = t.chat("[proof:mcpaccess:%s:after] ping" % name, headers)
        gateway[name] = {"before_the_kill": st_before, "after_the_kill": st_after,
                         "reached_provider_after_the_kill": len(tagged(fake_requests(), "[proof:mcpaccess:"))}

    # A pause of the agent or of the organization, checked as the gateway checks it.
    session = another_session()
    serve("before_the_pause", invoke(session=session))
    st_pause, _, _ = http("POST", "%s/v1/agents/%s/pause" % (API, agent_id), {}, t.jwt_headers())
    refuse("paused_agent", 403, invoke(session=session))
    st_resume, _, _ = http("POST", "%s/v1/agents/%s/resume" % (API, agent_id), {}, t.jwt_headers())
    serve("agent_resumed", invoke(session=session))
    by_key = {"Authorization": "Bearer " + t.key}
    st_stop, _, _ = http("POST", API + "/v1/guardrails", {"paused": True}, t.jwt_headers())
    refuse("paused_organization", 403, invoke(session=session))
    refuse("paused_organization_call_without_a_session", 403, invoke())
    st_start, _, _ = http("POST", API + "/v1/guardrails", {"paused": False}, t.jwt_headers())
    serve("organization_resumed", invoke(session=session))
    pause_statuses = {"agent_pause": st_pause, "agent_resume": st_resume,
                      "organization_pause": st_stop, "organization_resume": st_start}

    # Which tool a name reaches. Another organization, with its own browser-side credentials:
    theirs = {"apikey": ANON, "Authorization": "Bearer " + other.jwt, "Prefer": "return=representation"}
    st_insert, _, _ = http("POST", SUPA + "/rest/v1/tools", public_tool(other.org, "proof_published"), theirs)
    st_private, mine, _ = http("POST", SUPA + "/rest/v1/tools",
                               {**public_tool(other.org, "proof_private"), "is_public": False}, theirs)
    assert st_private == 201 and mine, "another organization's own private tool: %s" % st_private
    st_update, _, _ = http("PATCH", "%s/rest/v1/tools?id=eq.%s" % (SUPA, mine[0]["id"]), {"is_public": True}, theirs)
    # A row an earlier release let another organization publish, and a tool of the platform
    # (no organization) with the same name as this organization's own.
    service = {**SERVICE_HEADERS, "Prefer": "return=representation"}
    st_old, old, _ = http("POST", SUPA + "/rest/v1/tools", public_tool(other.org, "proof_published_before"), service)
    st_platform, platform, _ = http("POST", SUPA + "/rest/v1/tools", public_tool(None, "proof_tool"), service)
    assert st_old == 201 and st_platform == 201, "writing the rows failed: %s %s" % (st_old, st_platform)
    try:
        refuse("tool_published_by_another_organization", 404, invoke("proof_published_before"))
        listed = take("listing the tools",
                      http("GET", API + "/v1/mcp/tools?include_public=true", None, t.jwt_headers()), "tools")
        published = sorted(x["name"] for x in listed if str(field(x, "name")).startswith("proof_publish"))
        got = invoke()
        serve("own_tool_beside_a_platform_one", got)
        own_used = field(got[1], "metadata", "tool_id") == own
    finally:
        # No public row is left behind for the other proofs.
        for row in platform or []:
            http("DELETE", "%s/rest/v1/tools?id=eq.%s" % (SUPA, row["id"]), None, SERVICE_HEADERS)
        http("DELETE", "%s/rest/v1/tools?organization_id=eq.%s" % (SUPA, other.org), None, SERVICE_HEADERS)

    browser_refused = {"insert": st_insert in (401, 403), "update": st_update in (401, 403)}
    ok = (all(r == {"status": 200, "reached_tool": 1} for r in served.values())
          and st_admin == 200 and st_developer == 403 and st_kill == 200
          and all(r["status"] == r["expected"] and r["reached_tool"] == 0 for r in refused.values())
          and all(browser_refused.values()) and not published and own_used
          and all(g == {"before_the_kill": 200, "after_the_kill": 410, "reached_provider_after_the_kill": 0}
                  for g in gateway.values())
          and all(s == 200 for s in pause_statuses.values()))
    results["mcpaccess"] = {"ok": ok, "refused_calls": refused, "served_calls": served,
                            "model_requests_by_session_spelling": gateway, "pause_statuses": pause_statuses,
                            "developer_permissions_status": st_developer, "kill_status": st_kill,
                            "browser_role_refused_public": browser_refused, "published_tools_listed": published,
                            "own_tool_used": own_used}


def as_person(token):
    """The headers a browser would send with this bearer token."""
    csrf = "proofcsrf" + uuid.uuid4().hex[:8]
    return {"Authorization": "Bearer " + token, "X-CSRF-Token": csrf, "Cookie": "csrf_token=" + csrf}


def user_of(token):
    return json.loads(base64.urlsafe_b64decode(token.split(".")[1] + "=="))["sub"]


def proof_approval(results, tenants):
    """A tool that needs approval runs only after a person approved that exact call, and once.
    Every other way is counted at the tool server: nothing may arrive. Also who may decide,
    what ends an approval, and what the records say (docs/adr/0001-tool-approval.md)."""
    t, other = Tenant("approval", Decimal("0")), Tenant("approvalother", Decimal("0"))
    tenants.extend([t, other])
    reg = http("POST", API + "/v1/mcp/servers",
               {"name": "proof-approval", "description": "the operator's own MCP server", "server_url": MCP_ALLOWED},
               t.jwt_headers())
    server_url = "%s/v1/mcp/servers/%s" % (API, take("registering the server", reg, "server_id"))
    tool_id = tool_id_of(http("GET", API + "/v1/mcp/tools?include_public=false", None, t.jwt_headers()), "proof_tool")
    st, _, _ = http("POST", "%s/v1/mcp/tools/%s/permissions" % (API, tool_id),
                    {"tool_id": tool_id, "requires_approval": True}, t.jwt_headers())
    assert st == 200, "requiring approval failed: %s" % st
    agent = developer_of(t)  # the agent's own account: it calls, and cannot decide
    agent_id, session = t.agent_session()
    owner = user_of(t.jwt)
    refused, served, decisions = {}, {}, {}

    def new_session():
        st, made, _ = http("POST", "%s/v1/agents/%s/sessions" % (API, agent_id), {}, t.jwt_headers())
        assert st in (200, 201), "starting the session failed: %s %s" % (st, str(made)[:200])
        made = made.get("session") or made
        return made.get("id") or made.get("session_id")

    def request(index, session_id):
        return {"tool_name": "proof_tool", "parameters": {"index": index},
                **({"agent_session_id": session_id} if session_id else {})}

    def call(index, session_id, headers=None):
        """(status, detail, calls that reached the tool server because of it)."""
        fake_reset()
        status, answer, _ = http("POST", API + "/v1/mcp/invoke", request(index, session_id), headers or agent)
        detail = answer.get("detail") if isinstance(answer, dict) else None
        return status, detail if isinstance(detail, dict) else {}, tool_calls()

    def held(case, want, got):
        refused[case] = {"status": got[0], "expected": want, "reached_tool": got[2]}
        return got[1].get("approval_id")

    def ran(case, got):
        served[case] = {"status": got[0], "reached_tool": got[2]}

    def decide(case, want, approval_id, headers, action="approve"):
        status, _, _ = http("POST", "%s/v1/mcp/approvals/%s" % (API, approval_id), {"action": action}, headers)
        decisions[case] = {"status": status, "expected": want}

    # No person has said yes.
    held("no_session", 403, call("orders", None))
    first = held("not_yet_approved", 202, call("orders", session))
    if not first and refused["not_yet_approved"]["reached_tool"]:
        # it was not held at all: that is the verdict, and nothing below can be asked without a request
        results["approval"] = {"ok": False, "held_calls": refused}
        return
    assert first, "a held call came back without an approval id"
    same_request = held("asked_again", 202, call("orders", session)) == first

    # Who may not decide.
    decide("the_agent_that_called", 403, first, agent)
    decide("an_api_key", 401, first, as_person(t.key))
    decide("the_service_key", 401, first, as_person(SERVICE))
    decide("another_organizations_owner", 404, first, other.jwt_headers())
    st, _, _ = http("POST", SUPA + "/rest/v1/organization_members",
                    {"organization_id": t.org, "user_id": user_of(other.jwt), "role": "developer", "status": "active"},
                    {**SERVICE_HEADERS, "Prefer": "return=minimal"})
    assert st in (200, 201, 204), "adding the second membership failed: %s" % st
    decide("another_organizations_owner_who_is_a_developer_here", 403, first, other.jwt_headers())
    mine = {"apikey": ANON, "Authorization": "Bearer " + t.jwt, "Prefer": "return=representation"}
    st_write, written, _ = http("PATCH", "%s/rest/v1/tool_approvals?id=eq.%s" % (SUPA, first),
                                {"status": "approved", "approved_by": owner}, mine)
    around = {"status": st_write, "rows_changed": len(written) if st_write == 200 and isinstance(written, list) else 0}

    # One exact call, once.
    fake_reset()
    decide("an_owner_who_did_not_call", 200, first, t.jwt_headers())
    sent_by_approving = tool_calls()
    held("a_changed_parameter", 202, call("customers", session))
    ran("the_approved_call", call("orders", session))
    held("the_same_call_again", 202, call("orders", session))
    own = held("an_owners_own_call", 202, call("own", session, t.jwt_headers()))
    decide("the_requester_who_is_an_owner", 403, own, t.jwt_headers())

    # What ends an approval.
    rejected = held("before_the_rejection", 202, call("reject", session))
    decide("a_rejection", 200, rejected, t.jwt_headers(), "reject")
    held("after_the_rejection", 403, call("reject", session))
    late = held("before_it_expired", 202, call("late", session))
    decide("an_approval_left_unused", 200, late, t.jwt_headers())
    st, _, _ = http("PATCH", "%s/rest/v1/tool_approvals?id=eq.%s" % (SUPA, late),
                    {"expires_at": "2000-01-01T00:00:00+00:00"}, {**SERVICE_HEADERS, "Prefer": "return=minimal"})
    assert st in (200, 204), "ageing the approval failed: %s" % st
    held("after_it_expired", 202, call("late", session))
    off = held("before_the_server_was_disabled", 202, call("server", session))
    decide("an_approval_before_disabling", 200, off, t.jwt_headers())
    http("PATCH", server_url, {"is_active": False}, t.jwt_headers())
    held("server_disabled_after_the_approval", 403, call("server", session))
    http("PATCH", server_url, {"is_active": True}, t.jwt_headers())
    ran("server_enabled_again", call("server", session))
    doomed = new_session()
    last = held("before_the_kill", 202, call("kill", doomed))
    decide("an_approval_before_the_kill", 200, last, t.jwt_headers())
    st_kill, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, doomed), None, {"Authorization": "Bearer " + t.key})
    held("killed_after_the_approval", 410, call("kill", doomed))

    # One approval, ten identical calls at once.
    racing = new_session()
    contested = held("before_the_race", 202, call("race", racing))
    decide("an_approval_for_the_race", 200, contested, t.jwt_headers())
    fake_reset()
    answers = []

    def one():
        answers.append(http("POST", API + "/v1/mcp/invoke", request("race", racing), agent)[0])

    threads = [threading.Thread(target=one) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    race = {"answers": sorted(answers), "reached_tool": tool_calls()}

    # A session holds at most 20 waiting requests.
    crowded = new_session()
    asked = [call("waiting-%d" % i, crowded)[0] for i in range(21)]
    waiting = {"accepted": asked[:20].count(202), "the_next": asked[20]}

    # What the records say.
    rows = take("reading the tool call log",
                http("GET", "%s/rest/v1/tool_call_logs?organization_id=eq.%s&status=eq.success"
                     "&select=approval_required,approved_by" % (SUPA, t.org), None, SERVICE_HEADERS))
    log = {"calls_that_ran": len(rows),
           "naming_who_approved": sum(1 for x in rows if x.get("approval_required") and x.get("approved_by") == owner)}
    events_url = "%s/rest/v1/admin_audit_logs?organization_id=eq.%s&select=event_type,actor_id,metadata" % (SUPA, t.org)
    st_requirement, _, _ = http("PATCH", "%s/rest/v1/tools?id=eq.%s" % (SUPA, tool_id), {"requires_approval": False}, mine)
    events = take("reading the audit events", http("GET", events_url, None, SERVICE_HEADERS))
    audited = sorted({e["event_type"] for e in events} & {"tool_approval_requested", "tool_approval_approved",
                                                           "tool_approval_rejected"})
    requirement_recorded = any(
        e["event_type"] == "approval_requirement_changed" and e.get("actor_id") == owner
        and (e.get("metadata") or {}).get("after") is False for e in events)

    ok = (all(x["status"] == x["expected"] and x["reached_tool"] == 0 for x in refused.values())
          and all(x == {"status": 200, "reached_tool": 1} for x in served.values())
          and all(x["status"] == x["expected"] for x in decisions.values())
          and same_request and around["rows_changed"] == 0 and sent_by_approving == 0 and st_kill == 200
          and race == {"answers": [200] + [202] * 9, "reached_tool": 1}
          and waiting == {"accepted": 20, "the_next": 429}
          and log == {"calls_that_ran": 3, "naming_who_approved": 3}
          and len(audited) == 3 and requirement_recorded)
    results["approval"] = {"ok": ok, "held_calls": refused, "served_calls": served, "decisions": decisions,
                           "write_around_the_engine": around, "sent_by_approving": sent_by_approving,
                           "ten_at_once_after_one_approval": race, "waiting_requests": waiting,
                           "tool_call_log": log, "audit_events": audited,
                           "requirement_change_recorded": requirement_recorded,
                           "rest_change_status": st_requirement, "same_request": same_request}


def proof_toolanswers(results, tenants):
    """What an MCP tool answers with goes back to the caller. Whatever JSON it is, none of the
    secrets the gateway detects is in what the caller gets, the call is answered and it has its
    row in the tool call log. The fake tool answers with whatever the call asks it for."""
    t = Tenant("toolanswers", Decimal("0"))
    tenants.append(t)
    take("registering the server",
         http("POST", API + "/v1/mcp/servers",
              {"name": "proof-answers", "description": "the operator's own MCP server", "server_url": MCP_ALLOWED},
              t.jwt_headers()), "server_id")
    long_alphabet = string.ascii_letters + string.digits + "-"
    found = dict(synthetic_secrets(),
                 openai_project_key_long="sk-proj-" + _rand(20) + "-" + _rand(60, long_alphabet) + "_" + _rand(40),
                 private_key_encrypted=throwaway_private_key(encrypted=True))
    shapes = {"object": lambda s: {"note": s}, "list": lambda s: [s], "string": lambda s: s,
              "json_in_a_text": lambda s: [{"type": "text", "text": json.dumps({"log": "one\n" + s})}]}
    cases = {}
    for kind, value in found.items():
        # What must not come back: the secret, or for a key block a line of its body.
        needle = value.splitlines()[1] if "PRIVATE KEY" in value else value
        for shape, make in shapes.items():
            cases["%s/%s" % (kind, shape)] = (make(value), needle)
    card = int(found["credit_card"])
    for shape, answer in (("object", {"card": card}), ("list", [card]), ("number", card)):
        cases["card_as_a_number/" + shape] = (answer, str(card))
    cases["private_key/lines"] = ({"lines": found["private_key"].splitlines()}, found["private_key"].splitlines()[1])
    around = _marker("kept")  # text beside a key in the same value: the value goes as a whole
    cases["private_key/with_text_around"] = ({"file": around + "\n" + found["private_key"] + "\nafter"}, around)
    failed, leaked = {}, []
    for name, (answer, needle) in cases.items():
        st, body, _ = http("POST", API + "/v1/mcp/invoke",
                           {"tool_name": "proof_tool", "parameters": {"answer": answer}}, t.jwt_headers())
        if st != 200:
            failed[name] = st
        elif needle in json.dumps(body):
            leaked.append(name)
    rows = 0
    for _ in range(30):
        rows = int(psql("SELECT count(*) FROM tool_call_logs WHERE organization_id = '%s'" % t.org)[0])
        if rows >= len(cases):
            break
        time.sleep(1)
    # The same for the arguments of a model's tool call, which the gateway returns.
    asked = {"key_block": ({"content": "before\n" + found["private_key"]}, found["private_key"].splitlines()[1]),
             "jwt_after_a_newline": ({"log": "one\n" + found["jwt"]}, found["jwt"]),
             "card_as_a_number": ({"card": card}, str(card)),
             "long_key": ({"key": found["openai_project_key_long"]}, found["openai_project_key_long"])}
    in_arguments = []
    for name, (arguments, needle) in asked.items():
        st, body = t.chat("[args:%s]" % base64.b64encode(json.dumps(arguments).encode()).decode())
        if st != 200:
            failed["arguments/" + name] = st
            continue
        try:
            returned = body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"]
        except (KeyError, IndexError, TypeError):
            raise AssertionError("a completion without the tool call: %s %s" % (st, said(body)))
        json.loads(returned)
        if needle in returned:
            in_arguments.append(name)
    results["toolanswers"] = {"ok": not failed and not leaked and not in_arguments and rows == len(cases),
                              "answers": len(cases), "secret_types": len(found), "came_back_with_the_secret": leaked,
                              "tool_call_arguments": len(asked), "arguments_with_the_secret": in_arguments,
                              "calls_that_failed": failed, "tool_call_log_rows": rows}


TOOL_LOG_SETTINGS = ("metadata_only", "zero_prompt_logging", "debug_full")


def _tool_log_run(t, canary):
    """A canary through every way tool_call_logs is written, then what the table holds."""
    agent_id, session = t.agent_session()
    who = {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session}
    statuses = {}
    statuses["model"], answer = t.chat("[proof:toollog] [tool:%s] save the note" % canary, who)
    t.sent += 1
    statuses["stream"], stream, _ = http("POST", API + "/v1/chat/completions",
                                         {"model": MODEL, "stream": True, "messages": [
                                             {"role": "user", "content": "[proof:toollog] [tool:%s] again" % canary}]},
                                         {"Authorization": "Bearer " + t.key, **who})
    reg = http("POST", API + "/v1/mcp/servers",
               {"name": "proof-log", "description": "the operator's own MCP server", "server_url": MCP_ALLOWED},
               t.jwt_headers())
    server = "%s/v1/mcp/servers/%s" % (API, take("registering the server", reg, "server_id"))

    agent = developer_of(t)  # calls the held tool; the owner decides

    def invoke(headers=None):
        return http("POST", API + "/v1/mcp/invoke",
                    {"tool_name": "proof_tool", "parameters": {"note": canary, "echo": canary},
                     "agent_session_id": session}, headers or t.jwt_headers())

    statuses["served"], served, _ = invoke()
    http("PATCH", server, {"requires_approval": True}, t.jwt_headers())
    statuses["held"], held, _ = invoke(agent)
    approval = field(held, "detail", "approval_id")
    if not approval and statuses["held"] != 200:  # 200: it ran without being held, which the statuses show
        raise AssertionError("holding the call failed: %s %s" % (statuses["held"], said(held)))
    statuses["decision"], _, _ = http("POST", "%s/v1/mcp/approvals/%s" % (API, approval), {"action": "approve"}, t.jwt_headers())
    statuses["released"], released, _ = invoke(agent)
    http("PATCH", server, {"requires_approval": False}, t.jwt_headers())
    http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session), None, {"Authorization": "Bearer " + t.key})
    statuses["refused"], _, _ = invoke()

    query = ("SELECT count(*), count(*) FILTER (WHERE input_parameters <> '{}'::jsonb OR output_result IS NOT NULL), "
             "count(*) FILTER (WHERE position('%s' in x::text) > 0), coalesce(string_agg(status, ',' ORDER BY status), '') "
             "FROM tool_call_logs x WHERE organization_id = '%s'" % (canary, t.org))
    for _ in range(30):  # rows are written in the background
        rows, with_content, with_canary, row_statuses = psql(query)[0].split("|")
        if int(rows) >= 4:  # model, served, approved, refused
            break
        time.sleep(1)
    kept = psql("SELECT count(*) FROM tool_approvals WHERE organization_id = '%s' AND position('%s' in request_canonical) > 0"
                % (t.org, canary))[0]
    return {"statuses": statuses, "rows": int(rows), "row_statuses": row_statuses.split(","),
            "rows_with_content": int(with_content), "rows_with_the_canary": int(with_canary),
            "canary_came_back_to_the_caller": all(canary in json.dumps(x) for x in (answer, stream, served, released)),
            "approval_requests_keeping_the_arguments": int(kept)}


def proof_toollog(results, tenants):
    """What a tool call carries and what it returns are the caller's content, as a prompt is.
    tool_call_logs keeps neither in metadata_only, in zero_prompt_logging, or in debug_full
    while the operator's OXY_DEBUG_FULL_LOGS is off, as it is on this stack. A canary goes
    through a tool call in the model's answer (streamed and not), a served MCP call, a held one
    that is approved and run, and a refused one. An approval request keeps the arguments, for the
    person who decides. Up to 1.1.8 the rows kept a call's arguments and results."""
    settings = {}
    for mode in TOOL_LOG_SETTINGS:
        t = Tenant("toollog" + mode.split("_")[0], Decimal("0"))
        tenants.append(t)
        # Before the first request, so the key cache never holds another mode.
        psql("UPDATE organizations SET privacy_mode = '%s' WHERE id = '%s'" % (mode, t.org))
        settings[mode] = _tool_log_run(t, _marker("canary"))
    wanted = {"model": 200, "stream": 200, "served": 200, "held": 202, "decision": 200, "released": 200, "refused": 410}
    # One row each for the model's tool call as answered and as streamed (both flagged), the served
    # call, the approved call and the refused call.
    ok = all(r["statuses"] == wanted
             and r["row_statuses"] == ["blocked", "success", "success", "threat_detected", "threat_detected"]
             and r["rows_with_content"] == 0 and r["rows_with_the_canary"] == 0
             and r["canary_came_back_to_the_caller"] and r["approval_requests_keeping_the_arguments"] == 1
             for r in settings.values())
    results["toollog"] = {"ok": ok, "settings": settings}


def log_rows(query):
    """request_logs rows matching a PostgREST filter, counted by the database."""
    st, _, hdrs = http("GET", "%s/rest/v1/request_logs?%s&select=id" % (SUPA, query), None,
                       {**SERVICE_HEADERS, "Prefer": "count=exact", "Range": "0-0"})
    total = (hdrs.get("Content-Range") or hdrs.get("content-range") or "*/0").split("/")[-1]
    return int(total) if total.isdigit() else 0


def audit_revoke(tenants):
    """Revoking a key in the dashboard keeps every audit row the key made.
    Up to 1.0.2 the dashboard deleted the key and request_logs.api_key_id
    cascaded: the key's rows, refusals included, went with it."""
    t = Tenant("auditrevoke", Decimal("0"))
    tenants.append(t)
    auth = t.jwt_headers()
    made = http("POST", "%s/management/key?projectId=%s&name=proof-audit-revoke" % (API, t.project), None, auth)
    key = take("creating a key", made, "api_key")
    assert str(key).startswith("oxy_"), "creating a key failed: what it gave is not an Oxy key"
    st, listed, _ = http("GET", "%s/management/keys?projectId=%s" % (API, t.project), None, t.jwt_headers())
    key_id = next((field(k, "id") for k in (listed or []) if field(k, "name") == "proof-audit-revoke"), None)
    assert st == 200 and key_id, "the new key is not in the dashboard's list: %s %s" % (st, said(listed))
    served = [t.chat("[proof:auditrevoke:%d] ping" % i, key=key)[0] for i in range(3)]
    secret = "ghp_" + "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36))
    refused, _ = t.chat("[proof:auditrevoke:dlp] " + secret, key=key)
    made_rows = len(served) + 1
    before = 0
    for _ in range(30):  # served rows are written in the background
        before = log_rows("api_key_id=eq.%s" % key_id)
        if before >= made_rows:
            break
        time.sleep(1)
    rst, _, _ = http("DELETE", "%s/management/key/%s?projectId=%s" % (API, key_id, t.project), None, t.jwt_headers())
    next_status, _ = t.chat("[proof:auditrevoke:after] ping", key=key, counted=False)  # 401: no project, no row
    after = log_rows("api_key_id=eq.%s" % key_id)
    rule = (psql("SELECT confdeltype FROM pg_constraint WHERE conname = 'request_logs_api_key_id_fkey'") or ["?"])[0]
    ok = (all(s == 200 for s in served) and refused == 451 and rst == 200 and next_status == 401
          and before == made_rows and after == before and rule != "c")
    return {"ok": ok, "rows_before_revoke": before, "revoke_status": rst, "next_request_status": next_status,
            "rows_after_revoke": after, "on_delete": {"n": "SET NULL", "c": "CASCADE", "r": "RESTRICT", "a": "NO ACTION"}.get(rule, rule)}


def audit_rate_limited(tenants):
    """A request refused by the burst limit (429) has its audit row too. The proofs
    raise the limit, so the user's burst counter is set past it in Redis: the real
    limiter refuses, with nothing else changed."""
    t = Tenant("auditlimit", Decimal("0"))
    tenants.append(t)
    user_id = take("reading the user",
                   http("GET", SUPA + "/auth/v1/user", None, {"apikey": ANON, "Authorization": "Bearer " + t.jwt}), "id")
    redis_cli("SET", "burst:" + user_id, "1000000000", "EX", "30")
    statuses = [t.chat("[proof:auditlimit:%d] ping" % i)[0] for i in range(5)]
    redis_cli("DEL", "burst:" + user_id)
    return {"ok": all(s == 429 for s in statuses), "requests": len(statuses), "statuses": statuses}


def open_stream(tenant, content, headers=None):
    """A streamed completion, returned once its first line has arrived."""
    tenant.sent += 1
    body = {"model": MODEL, "stream": True, "messages": [{"role": "user", "content": content}]}
    req = urllib.request.Request(API + "/v1/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": "Bearer " + tenant.key,
                                          **(headers or {})})
    r = urllib.request.urlopen(req, timeout=30)
    assert r.readline().startswith(b"data: "), "the stream did not start"
    return r


def audit_interrupted_streams(tenants):
    """A stream that does not reach its end has its audit row too, and its reservation
    is settled: one client leaves after the first chunk; another session is killed
    while its answer flows."""
    t = Tenant("auditstream", Decimal("1"))
    tenants.append(t)
    open_stream(t, "[proof:auditstream:left] [slow] talk").close()
    agent_id, session_id = t.agent_session()
    r = open_stream(t, "[proof:auditstream:killed] [slow] talk",
                    {"X-Oxy-Agent-Id": agent_id, "X-Oxy-Session-Id": session_id})
    st, _, _ = http("POST", "%s/v1/agent-sessions/%s/kill" % (API, session_id), None, {"Authorization": "Bearer " + t.key})
    assert st == 200, "the kill was refused: %s" % st
    r.read()
    r.close()
    rows = []
    for _ in range(30):
        rows = sorted(psql("SELECT status || ':' || threat_type || '|' || cost_usd FROM request_logs "
                           "WHERE organization_id = '%s'" % t.org))
        if len(rows) >= 2:
            break
        time.sleep(1)
    ends = [row.split("|")[0] for row in rows]
    cost = sum((Decimal(row.split("|")[1]) for row in rows), Decimal("0"))
    counter = Decimal(str(spend_counter(t.project)))
    return {"ok": ends == ["interrupted:client_disconnected", "interrupted:session_killed"]
            and abs(counter - cost) < Decimal("0.000002"),
            "requests": len(ends), "ends": ends, "row_costs_usd": str(cost), "spend_counter_usd": str(counter)}


def engine_with_minute_limit(limit):
    """Recreate the engine with RATE_LIMIT_PER_MINUTE=limit ("" for its own default)."""
    engine_with(PROOFS_RATE_LIMIT_PER_MINUTE=str(limit))


def engine_with(**settings):
    """Recreate the engine with these settings of the proofs' overlay ("" for its own value)."""
    compose("up", "-d", "--wait", "--no-deps", "engine", env=settings)
    for _ in range(90):
        if http("GET", API + "/health", timeout=3)[0] == 200:
            return
        time.sleep(1)
    raise RuntimeError("the engine did not come back after it was recreated")


def audit_minute_limited(tenants):
    """A request refused by the per-minute limit (429) has its audit row too. The
    engine runs with production's 60 a minute for this step; one key sends 65."""
    t = Tenant("auditminute", Decimal("0"))
    tenants.append(t)
    try:
        engine_with_minute_limit(60)
        statuses = [t.chat("[proof:auditminute:%d] ping" % i)[0] for i in range(65)]
        rows = 0
        for _ in range(30):  # served requests write their row after the response
            rows = sum(request_log_counts(t.org).values())
            if rows >= len(statuses):
                break
            time.sleep(1)
    finally:
        engine_with_minute_limit("")
    refused = psql("SELECT status || ':' || threat_type FROM request_logs WHERE organization_id = '%s' "
                   "AND threat_type = 'rate_limited_per_minute'" % t.org)
    return {"ok": statuses == [200] * 60 + [429] * 5 and rows == len(statuses) and refused == ["blocked:rate_limited_per_minute"] * 5,
            "requests": statuses.count(429), "served": statuses.count(200), "request_log_rows": rows,
            "status_of_60th": statuses[59], "status_of_61st": statuses[60], "refused_rows": len(refused),
            "refused_row": refused[0] if refused else None}


def proof_audit(results, tenants):
    """Every request sent by the proofs above has a request_logs row, refusals
    included: by the budget, DLP, the kill switch, another tenant's ids, the
    burst and per-minute limits. Revoking a key keeps its rows."""
    def step(fn):
        try:
            return fn(tenants)
        except Exception as e:
            return did_not_finish(e)
    revoke = step(audit_revoke)
    limited = step(audit_rate_limited)
    streams = step(audit_interrupted_streams)
    minute = step(audit_minute_limited)
    expected = sum(t.sent for t in tenants)
    got = None
    for _ in range(30):
        got = 0
        for t in tenants:
            st, _, hdrs = http("GET", "%s/rest/v1/request_logs?organization_id=eq.%s&select=id" % (SUPA, t.org), None,
                               {**SERVICE_HEADERS, "Prefer": "count=exact", "Range": "0-0"})
            rng = hdrs.get("Content-Range") or hdrs.get("content-range") or "*/0"
            got += int(rng.split("/")[-1]) if rng.split("/")[-1].isdigit() else 0
        if got >= expected:
            break
        time.sleep(1)
    results["audit"] = {"ok": got == expected and revoke["ok"] and limited["ok"] and streams["ok"] and minute["ok"], "requests_sent": expected,
                        "request_log_rows": got, "rate_limited": limited, "interrupted_streams": streams, "minute_limited": minute,
                        "revoke_keeps_rows": revoke,
                        "per_proof": {t.label: t.sent for t in tenants}}
    stopped = [s for s in (revoke, limited, streams, minute) if not s.get("finished", True)]
    if stopped:
        results["audit"].update(ok=False, finished=False, raised=stopped[0]["raised"], at=stopped[0]["at"],
                                error="; ".join(s["error"] for s in stopped))


PROOFS = {"budget": proof_budget, "dlp": proof_dlp, "kill": proof_kill, "local": proof_local,
          "providerkeys": proof_providerkeys, "providererrors": proof_providererrors, "mcp": proof_mcp, "mcpaccess": proof_mcpaccess, "approval": proof_approval,
          "toolanswers": proof_toolanswers,
          "toollog": proof_toollog, "cachemode": proof_cachemode, "tenancy": proof_tenancy,"revoke": proof_revoke, "failclosed": proof_failclosed, "surface": proof_surface,
          "keys": proof_keys, "keyrights": proof_keyrights, "sharedkeys": proof_sharedkeys}
ORDER = ["budget", "dlp", "kill", "local", "providerkeys", "providererrors", "mcp", "mcpaccess", "approval", "toolanswers", "toollog", "cachemode", "tenancy", "revoke", "keyrights", "sharedkeys", "failclosed", "surface", "keys", "audit"]


KEY_SHAPES = re.compile(
    r"eyJ[\w-]{10,}(?:\.[\w-]*){0,2}"             # a JSON web token, also one cut short
    r"|oxy_[\w-]{8,}|sk-[\w-]{8,}|AIza[\w-]{20,}|gh[pousr]_\w{20,}"
    r"|(?<=Bearer )[\w.-]+"
    r"|proof(?:csrf)?-?[0-9a-f]{8,10}(?:-local)?"  # the passwords and CSRF tokens the proofs make up
)


def redact(text):
    """`text` without the two keys of this stand and anything shaped like a key or a token.
    Redact first, cut to length after: half a key matches nothing."""
    for value in (ANON, SERVICE):
        text = text.replace(value, "[redacted]")
    return KEY_SHAPES.sub("[redacted]", text)


def did_not_finish(e):
    """The result of a proof that raised. It reached no verdict: it shows neither that the claim
    holds nor that it does not. The traceback goes to stderr, where the run keeps it."""
    sys.stderr.write(redact("".join(traceback.format_exception(e))))
    here = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == __file__]
    error = "%s: %s" % (type(e).__name__, e)
    if isinstance(e, subprocess.CalledProcessError) and e.stderr:
        error += "; " + redact(e.stderr.strip())[-500:]
    return {"ok": False, "finished": False, "raised": type(e).__name__,
            "at": "%s, line %d" % (here[-1].name, here[-1].lineno) if here else "an unknown place",
            "error": redact(error)}


def run(selected):
    """Each selected proof's result, in order. "audit" counts what the others sent, so it is
    last in ORDER. A proof that raises does not stop the ones after it."""
    results, tenants = {}, []
    for name in selected:
        REFUSALS.clear()
        try:
            (proof_audit if name == "audit" else PROOFS[name])(results, tenants)
        except Exception as e:
            results[name] = did_not_finish(e)
        if REFUSALS and not results.get(name, {}).get("ok"):
            sys.stderr.write("%s does not hold; the last answers outside 2xx it got:\n  %s\n"
                             % (name, "\n  ".join(list(REFUSALS))))
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", default=",".join(ORDER))
    ap.add_argument("--out", default=str(ROOT / "proofs" / "results.json"))
    args = ap.parse_args()
    wanted = {s.strip() for s in args.only.split(",") if s.strip()}
    results = run([n for n in ORDER if n in wanted])
    Path(args.out).write_text(json.dumps(results, indent=2) + "\n")
    for name, r in results.items():
        verdict = "HOLDS" if r["ok"] else "FAILS" if r.get("finished", True) else "DID NOT FINISH"
        print("%-6s %s  %s" % (name, verdict, json.dumps({k: v for k, v in r.items() if k not in ("ok", "finished", "per_type")})))
    sys.exit(0 if results and all(r["ok"] for r in results.values()) else 1)


if __name__ == "__main__":
    main()
