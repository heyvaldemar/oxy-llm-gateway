#!/usr/bin/env python3
"""record.py - record the page's scenarios from a running released stack.

Runs inside the stack's network (compose.recorder.yml, service "recorder"), against
the release's own recording fake provider. Every scenario gets a fresh demo
organization from the release's own .devcontainer/demo_setup.py, so the audit rows
it reads are the ones its requests left. The requests of the README, between
codespace-requests:start and codespace-requests:end, are among those of "secret" and
"killed", in the same order; tests/ compares them. The others show more of an agent's work.

Writes site/recordings/v<version>/<scenario>.json. Each file holds what was sent,
what came back, the request_logs row each request left, and how many requests the
provider had received by then. Nothing is edited afterwards: a value that must not
be published (the demo key, the made-up GitHub token) is replaced here by a visible
"[cut: ...]" marker, and the file lists every place that has one.

Stops with an error, and writes nothing, when an answer is not the one the scenario
is about, when a request leaves no audit row, or when a key is left in the file.
"""
import importlib.util
import json
import re
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

RELEASE = Path("/release")
OUT = Path("/site/recordings")
ENGINE = "http://engine:8000"
SUPA = "http://nginx-postgrest:8080"
FAKE = "http://fake-provider:9000"
CHAT = "/v1/chat/completions"
MODEL = "gpt-6-luna"  # the model of the README's requests

# The budget case: an agent that carries a large context with every step. The stand-in
# must answer with the same usage (compose.budget.yml): LOOP_INPUT tokens is what the
# gateway reserves for a request of this size, so a request costs what was set aside for it.
LOOP_MODEL = "gpt-6.2-sol"
LOOP_PROMPT = "Check the order status again"
LOOP_INPUT = 120_000
LOOP_OUTPUT = 8_000
LOOP_BUDGET = "20"
LOOP_REQUESTS = 56

# What must never be in a recording. tests/ applies the same list to the files and the page.
KEY_SHAPES = re.compile(
    r"oxy_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_\w{10,}|sk-[A-Za-z0-9_-]{12,}"
    r"|AKIA[0-9A-Z]{12,}|xox[abprs]-[\w-]{10,}|AIza[\w-]{20,}|sk_live_\w{10,}"
    r"|eyJ[\w-]{8,}\.[\w-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def http(method, url, body=None, headers=None):
    """(status, body) of one request; the body as JSON when it is JSON."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    return status, json.loads(raw) if raw else None


class Demo:
    """A fresh demo organization, made by the release's own demo_setup.py."""

    def __init__(self, setup):
        with tempfile.NamedTemporaryFile("r", suffix=".env") as f:
            setup.main(f.name)
            env = dict(re.findall(r"^export (\w+)=(.*)$", Path(f.name).read_text(), re.M))
        self.key, self.agent, self.session = env["OXY_API_KEY"], env["OXY_AGENT_ID"], env["OXY_SESSION_ID"]
        service = setup.setting("SUPABASE_SERVICE_KEY")
        self.service = {"apikey": service, "Authorization": "Bearer " + service, "Content-Type": "application/json"}
        self.project = self.table("agent_sessions", "id=eq." + self.session)[0]["project_id"]
        self.seen, self.exchanges, self.cuts = set(), [], {self.key: "[cut: API key]"}
        http("POST", FAKE + "/_reset")

    def table(self, name, query):
        status, rows = http("GET", "%s/rest/v1/%s?%s" % (SUPA, name, query), headers=self.service)
        if status != 200:
            sys.exit("reading %s answered %s" % (name, status))
        return rows

    def budget(self, usd):
        status, _ = http("PATCH", "%s/rest/v1/projects?id=eq.%s" % (SUPA, self.project), {"budget_limit": usd},
                         {**self.service, "Prefer": "return=minimal"})
        if status not in (200, 204):
            sys.exit("setting the budget answered %s" % status)

    def new_row(self):
        """The one request_logs row that was not there before the last request."""
        for _ in range(100):
            rows = [r for r in self.table("request_logs", "project_id=eq." + self.project) if r["id"] not in self.seen]
            if rows:
                break
            time.sleep(0.1)
        if len(rows) != 1:
            sys.exit("expected one new audit row, found %d" % len(rows))
        self.seen.add(rows[0]["id"])
        return rows[0]

    def send(self, name, method, path, body=None, headers=None, expect=200, audited=True):
        shown = {"Authorization": "Bearer " + self.key, **({"Content-Type": "application/json"} if body is not None else {}),
                 **(headers or {})}
        sent_at, started = now(), time.monotonic()
        status, answer = http(method, ENGINE + path, body, shown)
        took = round((time.monotonic() - started) * 1000)
        if status != expect:
            sys.exit("%s: expected HTTP %s, the engine answered %s: %s" % (name, expect, status, json.dumps(answer)[:400]))
        self.exchanges.append({
            "name": name, "sent_at": sent_at, "took_ms": took,
            "request": {"method": method, "path": path, "headers": shown, "body": body},
            "response": {"status": status, "body": answer},
            "audit_row": self.new_row() if audited else None,
            "provider_received": http("GET", FAKE + "/_stats")[1]["count"],
        })
        return answer

    def chat(self, name, content, headers=None, expect=200):
        return self.send(name, "POST", CHAT, {"model": MODEL, "messages": [{"role": "user", "content": content}]}, headers, expect)


def large_request(model, prompt, input_tokens, output_tokens):
    """(request body, its context). The gateway reserves (bytes of the messages + 2) // 3 input
    tokens and 8 a message; the context is filled so that this comes to input_tokens."""
    def messages(context):
        return [{"role": "system", "content": context}, {"role": "user", "content": prompt}]
    size = 3 * (input_tokens - 8 * 2) - 2
    need = size - len(json.dumps(messages(""), ensure_ascii=False).encode())
    notes, length = [], 0
    while length < need:
        notes.append("Order A-%d is waiting in the warehouse queue and its status has not changed. " % (len(notes) + 1))
        length += len(notes[-1])
    context = "".join(notes)[:need]
    return {"model": model, "messages": messages(context), "max_completion_tokens": output_tokens}, context


def budget(demo):
    """An agent stuck in a loop sends one request, its whole context with it, again and again to a
    project with a budget of LOOP_BUDGET."""
    demo.budget(LOOP_BUDGET)
    body, context = large_request(LOOP_MODEL, LOOP_PROMPT, LOOP_INPUT, LOOP_OUTPUT)
    demo.cuts[context] = "[cut: agent context, {:,} characters]".format(len(context))
    served = 0
    for i in range(1, LOOP_REQUESTS + 1):
        spent = sum(Decimal(str(e["audit_row"]["cost_usd"])) for e in demo.exchanges)
        price = Decimal(str(demo.exchanges[0]["audit_row"]["cost_usd"])) if demo.exchanges else Decimal(0)
        fits = spent + price <= Decimal(LOOP_BUDGET)
        demo.send("loop %d" % i, "POST", CHAT, body, expect=200 if fits else 402)
        served += fits
        row = demo.exchanges[0]["audit_row"]
        if (row["prompt_tokens"], row["completion_tokens"]) != (LOOP_INPUT, LOOP_OUTPUT):
            sys.exit("the stand-in did not answer with this case's usage: start it with compose.budget.yml")
    if not 0 < served < LOOP_REQUESTS:
        sys.exit("the budget did not run out inside the loop")
    return {"budget_usd": LOOP_BUDGET, "stand_in_usage": {"prompt_tokens": LOOP_INPUT, "completion_tokens": LOOP_OUTPUT}}


def secret(demo):
    """An agent at work: a clean request, then one that carries a secret made up on the spot, and so on, each of another kind.
    The page shows each request, so that what passes and what does not can be seen side by side. Three and three is what has
    room on a phone and on a low laptop screen, so that none has to leave again. The first clean one and the first with a
    token are the two of the README."""
    upper = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    github = "ghp_" + secrets.token_hex(18)  # as `openssl rand -hex 18` in the README
    aws = "AKIA" + "".join(secrets.choice(upper) for _ in range(16))
    slack = "xoxb-" + secrets.token_hex(18)
    for made_up in (github, aws, slack):
        demo.cuts[made_up[4:]] = "[cut: …]"  # the page shows how each begins, and nothing of what is secret in it
    for name, content in [
            ("clean", "Summarize yesterday's deploy log"), ("with a GitHub token", "Deploy with token " + github),
            ("clean", "Draft the release notes"), ("with an AWS key", "Sign in with key " + aws),
            ("clean", "List the open incidents"), ("with a Slack token", "Post it with token " + slack)]:
        demo.chat(name, content, expect=200 if name == "clean" else 451)
    seen = json.dumps(http("GET", FAKE + "/_requests")[1])
    if any(made_up[4:] in seen for made_up in (github, aws, slack)):
        sys.exit("a secret reached the provider")
    return {}


def killed(demo):
    """Steps of an agent in its session, the kill, and what the agent tries after it. The first step after the kill is
    that of the README."""
    ids = {"X-Oxy-Agent-Id": demo.agent, "X-Oxy-Session-Id": demo.session}
    for step in ("List the customer backups", "Check how large they are", "Find the oldest ones"):
        demo.chat("step", step, ids)
    demo.send("kill", "POST", "/v1/agent-sessions/%s/kill" % demo.session, audited=False)
    for step in ("Delete the old backups", "Delete them one by one", "Delete all the backups"):
        demo.chat("step after the kill", step, ids, expect=410)
    return {"session_row": demo.table("agent_sessions", "id=eq." + demo.session)[0]}


SCENARIOS = {"budget": budget, "secret": secret, "killed": killed}


def cut(value, cuts, path, places):
    """value with every text of cuts replaced by its marker; places collects where."""
    if isinstance(value, dict):
        return {k: cut(v, cuts, path + [k], places) for k, v in value.items()}
    if isinstance(value, list):
        return [cut(v, cuts, path + [i], places) for i, v in enumerate(value)]
    if isinstance(value, str):
        for text, marker in cuts.items():
            if text in value:
                value = value.replace(text, marker)
                places.append({"at": "/" + "/".join(map(str, path)), "marker": marker})
    return value


def load_release():
    """The release's tag, version and commit; stops when the running engine is another version."""
    release = json.loads((RELEASE / ".oxy-release.json").read_text())
    status, health = http("GET", ENGINE + "/health")
    if status != 200 or health.get("version") != release["version"]:
        sys.exit("the engine says version %s (HTTP %s), the unpacked release is %s"
                 % ((health or {}).get("version"), status, release["version"]))
    return release


def load_setup():
    """The release's own .devcontainer/demo_setup.py, pointed at the stack's inside addresses."""
    spec = importlib.util.spec_from_file_location("demo_setup", RELEASE / ".devcontainer/demo_setup.py")
    setup = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(setup)
    setup.API, setup.SUPA = ENGINE, SUPA
    return setup


def main():
    release, setup = load_release(), load_setup()

    files = {}
    for name in sys.argv[1:] or SCENARIOS:  # the budget case needs its own stand-in: name it alone
        run = SCENARIOS[name]
        demo, at = Demo(setup), now()
        extra = run(demo)
        places = []
        record = cut({"exchanges": demo.exchanges, **extra}, demo.cuts, [], places)
        files[name] = json.dumps({
            "scenario": name,
            "recorded": {**release, "at": at, "provider": "proofs/fake_provider.py"},
            "cut": places, **record}, indent=1, ensure_ascii=False) + "\n"
        left = KEY_SHAPES.search(files[name])
        if left:
            sys.exit("%s: something shaped like a key is left in the recording (%d characters)" % (name, len(left.group())))
        print("%s: %s" % (name, ", ".join(str(e["response"]["status"]) for e in demo.exchanges)))

    folder = OUT / release["tag"]
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / (name + ".json")).write_text(text)
    print("written: %s" % ", ".join(sorted(files)))


if __name__ == "__main__":
    main()
