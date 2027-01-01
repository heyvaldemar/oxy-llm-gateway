#!/usr/bin/env python3
"""build.py - build the oxy.dev page into site/dist. Python's standard library only.

    python3 site/build.py                      # status.json and models.json from the status branch
    python3 site/build.py --status FILE        # status.json from a file
    python3 site/build.py --models FILE        # models.json from a file
    python3 site/build.py --draft              # without the still picture, to make it

Three sources, and no figure on the page comes from anywhere else:

    recordings/<tag>/   what a released Oxy answered, written by recorder/
    status.json         what CI's last proof run on main measured
    models.json         what the checks of Oxy on real models found. While there is no such
                        file, the page has no part about them

stills/<tag>/ holds the picture that goes with a link to the page. It is a picture of the
page itself, and tests/browser.py makes it.

The build stops, and leaves no dist behind, when status.json cannot be read, when a
field the page uses is absent from it or from models.json, when a proof does not hold, when a recording is not
what its text on the page says, when a still picture is missing, or when something
shaped like a key would be published.
"""
import argparse
import html
import json
import math
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from http import HTTPStatus
from itertools import groupby
from pathlib import Path
from string import Template

SITE = Path(__file__).resolve().parent
ADDRESS = "https://oxy.dev/"
REPO = "https://github.com/heyvaldemar/oxy-llm-gateway"
STATUS_URL = "https://raw.githubusercontent.com/heyvaldemar/oxy-llm-gateway/status/status.json"
MODELS_URL = "https://raw.githubusercontent.com/heyvaldemar/oxy-llm-gateway/status/models.json"
STALE_RUN, STALE_MODEL = 2, 14  # days after which the page says that a run is old
LICENCE = "https://www.apache.org/licenses/LICENSE-2.0"

# What a search engine and a shared link show of the page: its title, what Oxy is in one sentence, and the words under the
# picture of a link. The title and the first sentence name the kind of thing Oxy is, in the words people search for.
TITLE = "Oxy: open-source, self-hosted LLM gateway for AI agents"
ABOUT = ("Oxy is an open-source, self-hosted LLM gateway for AI agents: a check for secrets in prompts, a budget limit per project, "
         "a kill switch and an audit log.")
SHARED = "A check for secrets, a budget and a kill switch for AI agents, on your own servers. Watch it refuse three recorded requests, then run it yourself."
# the letter that the page offers to send on: its subject, and the question it opens with
FORWARD, ASKS = "Oxy: a gateway that can tell our AI agents no", "Could we look at this for our AI agents?"
# The proofs run on main, and the recording is of a release. Where the code of a release has a run of its own in which the
# proofs held, the page links to it. Look at the run before you add a line; a release without one gets no sentence.
RELEASE_RUNS = {"v1.1.12": 53009109816, "v1.1.13": 53079735790}
# The two makers, in the order of the page. "id" is the name each of them has in the data of their own site, so that a search
# engine takes the three pages for the same person. Every address in "same" stands on the page as a link; a test holds them together.
MAKERS = [
    {"name": "Vladimir Mikhalev", "id": "https://heyvaldemar.com/vladimir-mikhalev/#about", "url": "https://heyvaldemar.com/vladimir-mikhalev/",
     "same": ["https://github.com/heyvaldemar", "https://www.docker.com/contributors/vladimir-mikhalev/", "https://www.cncf.io/people/ambassadors/?p=vladimir-mikhalev",
              "https://builder.aws.com/community/@heyvaldemar"]},  # a badge is a credential and no page of the person, so it is a link on the page only
    {"name": "Tatiana Mikhaleva", "id": "https://devops.pink/tatiana-mikhaleva/#about", "url": "https://devops.pink/tatiana-mikhaleva/",
     "same": ["https://www.youtube.com/@devopspink", "https://www.docker.com/contributors/tatiana-mikhaleva/", "https://www.cncf.io/people/ambassadors/?p=tatiana-mikhaleva",
              "https://builder.aws.com/community/@devopspink"]},
]

# The same list as in recorder/record.py; tests/ holds the two together.
KEY_SHAPES = re.compile(
    r"oxy_[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{16,}|github_pat_\w{10,}|sk-[A-Za-z0-9_-]{12,}"
    r"|AKIA[0-9A-Z]{12,}|xox[abprs]-[\w-]{10,}|AIza[\w-]{20,}|sk_live_\w{10,}"
    r"|eyJ[\w-]{8,}\.[\w-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY")

LOG_FIELDS = ("created_at", "status", "threat_type", "total_tokens", "cost_usd")
NARROW = ("created_at", "total_tokens")  # the columns a narrow log leaves out
ROW_FIELDS = ("status", "threat_type", "provider", "total_tokens", "cost_usd", "latency_ms", "created_at")
SESSION_FIELDS = ("status", "kill_reason", "kill_requested_by", "kill_requested_at")
# Where an exchange ended: at the receiver, refused by Oxy, answered by Oxy itself, or
# no request of the agent at all but a call that steers Oxy (it leaves no audit row).
PASSED, REFUSED, ANSWERED, CONTROL = "passed", "refused", "answered", "control"


class Stop(Exception):
    """The page cannot be built from what is there."""


def esc(value):
    return html.escape(str(value))


def number(value):
    return "{:,}".format(value)


def usd(value):
    """A dollar amount with every digit it was recorded with."""
    text = format(Decimal(str(value)).normalize(), "f")
    return "$" + text


def counted(value):
    """An amount that counts up before the reader's eyes: with two digits after the point at least, so that $19 comes as
    $19.00 between $18.62 and $19.38 and the figure does not change its width."""
    amount = Decimal(str(value)).normalize()
    return "$" + format(amount if amount.as_tuple().exponent <= -2 else amount.quantize(Decimal("0.01")), "f")


def as_json(value):
    return json.dumps(value, indent=2, ensure_ascii=False)


def code(text):
    """Text of a pre element; what the recorder cut out is marked."""
    return re.sub(r"\[cut: [^\]]+\]", lambda m: "<mark>%s</mark>" % m.group(0), html.escape(text, quote=False))


def when(stamp):
    """A moment in UTC, which is the only time the page writes, whatever clock the source was written by."""
    try:
        t = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as e:
        raise Stop("'%s' is not a time: %s" % (stamp, e)) from e
    if t.tzinfo is None:
        raise Stop("'%s' does not say by which clock it was written" % stamp)
    return t.astimezone(timezone.utc)


def day(stamp):
    t = when(stamp)
    return "%d %s" % (t.day, t.strftime("%B %Y"))


def clock(stamp):
    t = when(stamp)
    return "%s.%03d" % (t.strftime("%H:%M:%S"), t.microsecond // 1000)


def time_tag(stamp):
    return '<time datetime="%s">%s, %s UTC</time>' % (esc(stamp), day(stamp), when(stamp).strftime("%H:%M"))


def day_tag(stamp):
    """A day in words, which a machine can read as a date too."""
    return '<time datetime="%s">%s</time>' % (when(stamp).date().isoformat(), day(stamp))


def stale(tag, stamp, days, says):
    """Words that show only once the run is older than so many days. page.js looks again when the page is read, so a
    page that is no longer rebuilt says so itself."""
    old = datetime.now(timezone.utc) - when(stamp) > timedelta(days=days)
    return '<%s class="stale" data-at="%s" data-days="%d"%s>%s</%s>' % (tag, esc(stamp), days, "" if old else " hidden", says, tag)


# ---------------------------------------------------------------- the scenarios

def lanes_of(record):
    """Per exchange: where it ended, and the running totals after it."""
    sent = refused = received = 0
    spent = Decimal(0)
    start = when(record["exchanges"][0]["sent_at"])
    lanes = []
    for n, e in enumerate(record["exchanges"], 1):
        status = e["response"]["status"]
        passed = e["provider_received"] > received
        received = e["provider_received"]
        kind = CONTROL if e["audit_row"] is None else PASSED if passed else REFUSED if status >= 400 else ANSWERED
        sent += kind != CONTROL
        refused += kind == REFUSED
        if e["audit_row"]:
            spent += Decimal(str(e["audit_row"]["cost_usd"]))
        lanes.append({"n": n, "name": e["name"], "status": status, "kind": kind, "sent": sent, "refused": refused,
                      "received": received, "spent": spent,
                      "at": round((when(e["sent_at"]) - start).total_seconds() * 1000)})
    return lanes


def need(condition, scenario, what):
    if not condition:
        raise Stop("the recording of '%s' is not what the page says: %s" % (scenario, what))


def budget_text(record, lanes):
    limit, last = Decimal(record["budget_usd"]), lanes[-1]
    first = next((lane for lane in lanes if lane["kind"] == REFUSED), None)
    need(first and first["n"] > 1, "budget", "no request was served and then refused")
    need(all(x["status"] == 402 for x in lanes[first["n"] - 1:]), "budget", "a request after the first refusal was not refused with 402")
    need(all(x["kind"] == PASSED for x in lanes[:first["n"] - 1]), "budget", "a request before the first refusal did not reach the provider")
    prices = {e["audit_row"]["cost_usd"] for e in record["exchanges"][:first["n"] - 1]}
    need(len(prices) == 1, "budget", "the served requests did not all cost the same")
    over = max(Decimal(0), last["spent"] - limit)
    return {
        "intro": "An agent is stuck in a loop and sends the same request %d times. For this recording its project may spend %s, "
                 "and one request costs %s." % (len(lanes), usd(limit), usd(prices.pop())),
        "result": "%d requests reached the provider. Request %d no longer fitted into the budget and got HTTP %d, "
                  "and so did every request after it. The project %s."
                  % (last["received"], first["n"], first["status"], "went %s over its budget" % usd(over) if over else "stayed within its budget"),
        "limit": limit}


# the kinds of secrets in the recording, as its audit rows name them, and the page's words for them
SECRETS = {"github_token": "a GitHub token", "aws_key": "an AWS key", "slack_token": "a Slack token"}


def secret_text(record, lanes):
    need({x["kind"] for x in lanes} == {PASSED, REFUSED} and lanes[0]["kind"] == PASSED, "secret", "not clean prompts that passed, and others that were refused")
    held = [(lane, e) for lane, e in zip(lanes, record["exchanges"], strict=True) if lane["kind"] == REFUSED]
    need({lane["status"] for lane, _ in held} == {451}, "secret", "a prompt with a secret was not refused with 451")
    kinds = list(dict.fromkeys(e["audit_row"]["threat_type"] for _, e in held))
    need(set(kinds) <= set(SECRETS) and kinds[0] == "github_token", "secret", "an audit row names a kind of secret that the page has no words for")
    named = [SECRETS[kind] for kind in kinds]
    return {
        "intro": "An agent sends %d prompts. %d of them carry a secret, made up for this recording: %s."
                 % (len(lanes), len(held), named[0] if len(named) == 1 else ", ".join(named[:-1]) + " or " + named[-1]),
        "result": "The clean prompts reached the provider. Each one with a secret got HTTP 451, and the provider "
                  "never received it. The audit row names the kind of secret, not the secret."}


def killed_text(record, lanes):
    kinds = [x["kind"] for x in lanes]
    steps, tries = kinds.count(PASSED), kinds.count(REFUSED)
    need(steps and tries and kinds == [PASSED] * steps + [CONTROL] + [REFUSED] * tries, "killed", "not steps, a kill and refused steps after it")
    need({x["status"] for x in lanes[steps + 1:]} == {410}, "killed", "a step after the kill was not refused with 410")
    need(record["session_row"]["status"] == "killed", "killed", "the session's row does not say killed")
    return {
        "intro": "An agent takes %d steps. A person stops its session with one call, and the agent tries to go on %d times." % (steps, tries),
        "result": "Every step after the stop got HTTP 410 and did not reach the provider. The session’s row keeps who stopped it, "
                  "when and why."}


def approval_text(record, lanes):
    need(lanes[0]["kind"] == ANSWERED and lanes[-1]["kind"] == PASSED, "approval", "the call did not wait first and run last")
    return {
        "intro": "An agent calls a tool that needs a person’s approval. A person approves that exact call, and the "
                 "agent sends it again.",
        "result": "The first call got HTTP %d and did not reach the tool. After the approval the same call got HTTP %d "
                  "and ran once." % (lanes[0]["status"], lanes[-1]["status"])}


# "since": the first release that has the behaviour. A recording of an older release
# leaves the scenario off the page; from that release on, a missing file stops the build.
# "clause" is the reason of the refusal: under the ring when Oxy says no, and in llms.txt.
# "invite" is what the button says while the page plays, and "acts" what it says when the visitor sends the requests: a label
# for each kind of request, and for a loop the labels to start it, to pause it and to go on.
# "kept" stands under "The model provider" when Oxy has refused: what the provider did not get, in the plainest words,
# so that a glance at the scene says what Oxy was good for. Each "text" checks that the recording shows it. A loop has
# its count there instead.
# The order is the order of the page: the secret first, because a secret that has left cannot be called back, and its case
# is the one a reader takes in at a glance.
SCENARIOS = [
    {"id": "secret", "clause": "the prompt holds a secret", "title": "A secret in the prompt", "since": (1, 1, 11), "text": secret_text,
     "invite": "Be the agent: send a prompt", "acts": {PASSED: "Send a clean prompt", REFUSED: "Send one with a secret"}, "kept": "never got a secret"},
    {"id": "budget", "clause": "the budget is spent", "title": "The budget runs out", "since": (1, 1, 11), "text": budget_text,
     "invite": "Be the agent: start the loop", "acts": ["Start the loop", "Pause the loop", "Go on with the loop"], "kept": ""},
    {"id": "killed", "clause": "you have stopped the session", "title": "The session is stopped", "since": (1, 1, 11), "text": killed_text,
     "invite": "Be the agent: take a step", "acts": {PASSED: "Take a step", CONTROL: "Operator: stop the session", REFUSED: "As the agent: next step"}, "kept": "got nothing after the stop"},
    {"id": "approval", "clause": "a person has not approved the tool call", "title": "A tool call waits for a person", "since": (1, 2, 0), "text": approval_text,
     "invite": "Be the agent: call a tool", "acts": {ANSWERED: "Send the call", PASSED: "Send it again"}, "kept": "did not get the call"},
]
# what the picture that goes with a link shows: the end of the first case
CARD_ALT = "Requests of an AI agent at the ring of Oxy. Those with a secret, “{words}” among them, are red and stand before it. {status} stands in the ring. The clean ones are behind it, at the model provider."


def version_of(tag):
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise Stop("'%s' is not a release tag" % tag)
    return tuple(map(int, tag[1:].split(".")))


def newest(recordings):
    tags = [p.name for p in recordings.iterdir() if re.fullmatch(r"v\d+\.\d+\.\d+", p.name)]
    if not tags:
        raise Stop("no recording in %s" % recordings)
    return max(tags, key=version_of)


def load_recording(folder, name):
    path = folder / (name + ".json")
    if not path.is_file():
        raise Stop("%s has no recording of '%s'" % (folder.name, name))
    record = json.loads(path.read_text())
    if record["recorded"]["tag"] != folder.name:
        raise Stop("%s says it was recorded on %s" % (path.name, record["recorded"]["tag"]))
    return record


# ---------------------------------------------------------------- html fragments

def raw(row, name):
    """A field as it stands in the row."""
    return code(json.dumps(row[name], ensure_ascii=False).strip('"'))


def fields(row, names):
    """The named fields. A long value breaks where it reads best: a timestamp after its date, an id after a hyphen."""
    def breaks(text):
        if re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", text):
            return text.replace("-", "-<wbr>")
        return re.sub(r"^(\d{4}-\d\d-\d\dT)", r"\1<wbr>", text)
    return "<dl>%s</dl>" % "".join("<div><dt>%s</dt><dd>%s</dd></div>" % (esc(name), breaks(raw(row, name))) for name in names)


def json_html(value):
    """JSON with its names quieter than its values."""
    return re.sub(r'(?m)^(\s*)("[^"\n]+":)', r"\1<i>\2</i>", code(as_json(value)))


def lines(markup):
    """The lines of a pre element, so that a long one goes on under its own beginning."""
    parts = ['<span class="line in%d">%s' % (len(line) - len(line.lstrip(" ")), line) for line in markup.split("\n")]
    return "\n</span>".join(parts) + "</span>"


def prompt_of(exchange):
    messages = (exchange["request"]["body"] or {}).get("messages")
    return messages[-1]["content"] if messages else ""


def case_of(scenario, record):
    """One recorded case, with the exchange it is about: the first one Oxy did not let through."""
    lanes = lanes_of(record)
    text = scenario["text"](record, lanes)
    key = next(x for x in lanes if x["kind"] in (REFUSED, ANSWERED))
    exchange = record["exchanges"][key["n"] - 1]
    body = exchange["response"]["body"]
    error = body.get("error") or (body.get("detail") or {}).get("error") or {}
    said, hint = error.get("message") or HTTPStatus(key["status"]).phrase, error.get("hint", "")
    if not hint and ". " in said:
        said, hint = said.split(". ", 1)
        said += "."
    return {**{name: scenario[name] for name in ("id", "title", "clause", "invite", "acts", "kept")}, "record": record, "lanes": lanes,
            "n": key["n"], "name": request_name(key, lanes), "status": key["status"], "exchange": exchange, "said": said, "hint": hint,
            "limit": None, **text}


def request_name(lane, lanes):
    """Only the agent's own requests are counted. A call that steers Oxy comes from a person."""
    return "sent one call" if lane["kind"] == CONTROL else "Request %d of %d" % (lane["sent"], lanes[-1]["sent"])


def film_of(c):
    """Every exchange of the case, from the first to the last: live.js plays them by itself, and the visitor can send them. "got"
    and "no" are the counts after each exchange: how many requests the provider has received, and how many Oxy has refused."""
    acts = c["acts"] if c["limit"] else [c["acts"][lane["kind"]] for lane in c["lanes"]]  # a label for every press; a loop has its three
    ends = {PASSED: "passed", REFUSED: "Refused: " + c["clause"], ANSWERED: "answered by Oxy", CONTROL: "you stopped the session"}
    steps = [{"n": lane["n"], "kind": lane["kind"], "status": lane["status"], "request": request_name(lane, c["lanes"]), "end": ends[lane["kind"]],
              "money": "%s of %s spent" % (counted(lane["spent"]), usd(c["limit"])) if c["limit"] else "",
              "share": float(lane["spent"] / c["limit"]) if c["limit"] else 0, "got": lane["received"], "no": lane["refused"], "prompt": prompt_of(e)}
             for lane, e in zip(c["lanes"], c["record"]["exchanges"], strict=True)]
    last = c["lanes"][-1]
    return {"id": c["id"], "loop": bool(c["limit"]), "invite": c["invite"], "acts": acts, "kept": c["kept"],
            "tally": "%d of %d refused" % (last["refused"], last["sent"]), "steps": steps}


def log_html(c):
    narrow = {name: ' class="opt"' if name in NARROW else "" for name in LOG_FIELDS}
    rows = []
    for lane, e in zip(c["lanes"], c["record"]["exchanges"], strict=True):
        row = e["audit_row"]
        if row is None:  # a call that steers Oxy asks no model, so it leaves no row among the requests
            rows.append('<tr class="call"><td class="opt"></td><td colspan="4">session stopped</td></tr>')
            continue
        cells = "".join("<td%s>%s</td>" % (narrow[k], clock(row[k]) if k == "created_at" else raw(row, k)) for k in LOG_FIELDS)
        rows.append("<tr%s>%s</tr>" % (' class="no"' if lane["kind"] == REFUSED else "", cells))
    head = "".join('<th scope="col"%s>%s</th>' % (narrow[k], k + ", UTC" if k == "created_at" else k) for k in LOG_FIELDS)
    return '<table aria-label="Audit rows"><thead><tr>%s</tr></thead><tbody>%s</tbody></table>' % (head, "".join(rows))


def size_of(picture):
    """The size of a still picture is in its name: card-1200x630.jpg."""
    return 'width="%s" height="%s"' % tuple(picture.stem.rsplit("-", 1)[1].split("x"))


def tab_html(c):
    return '<a href="#%s">%s</a>' % (c["id"], esc(c["title"]))


def case_html(c, first):
    """The case on the first screen, in one or two sentences that stand still. live.js plays it above them. The request, the answer and the log row stand once on the page, whole, under "The requests, word
    for word", and each case links to its own."""
    return Template("""
      <section class="case$on" id="$id" aria-labelledby="$id-title" data-film="$film">
        <h2 id="$id-title">$title</h2>
        <p class="intro">$intro</p>
        <p class="small"><a href="#$id-record">See the request, the answer and the log, word for word<span class="told-aloud">: $title</span></a></p>
      </section>""").substitute(
        on=" on" if first else "", id=c["id"], title=esc(c["title"]), film=esc(json.dumps(film_of(c), separators=(",", ":"))),
        intro=esc(c["intro"]))


def exchange_html(c):
    """The request a case is about, its answer and its audit row, whole, folded under its number. One case is open at a time,
    and the browser sees to that: the details elements share a name."""
    e, record = c["exchange"], c["record"]
    request, row = e["request"], e["audit_row"]
    head = "%s %s\n%s" % (request["method"], request["path"], "\n".join("%s: %s" % kv for kv in request["headers"].items()))
    body = "\n\n" + json_html(request["body"]) if request["body"] is not None else ""
    session = "<div><h4>Session row</h4>%s</div>" % fields(record["session_row"], SESSION_FIELDS) if "session_row" in record else ""
    claimed = (" The ids of the agent and the session come from the headers of the refused request and are not verified, so the row keeps them as claimed, "
               "inside <code>cost_tags</code>, and leaves <code>agent_id</code> and <code>session_id</code> empty."
               if row["session_id"] is None and (row["cost_tags"] or {}).get("claimed_session_id") else "")
    # a call that steered Oxy, word for word too: the page says "one call stops a session", so here is that call
    named = " The agent’s request names it in the header <code>X-Oxy-Session-Id</code>." if "X-Oxy-Session-Id" in request["headers"] else ""
    calls = "".join(
        '<div class="call"><h4>The call that stopped the session</h4><pre class="sent">%s</pre><p class="back">HTTP %d</p><pre class="back">%s</pre>'
        '<p class="means">One call, with no body. The session is named in its address.%s</p></div>'
        % (lines(code("%s %s\n%s" % (x["request"]["method"], x["request"]["path"], "\n".join("%s: %s" % kv for kv in x["request"]["headers"].items())))),
           x["response"]["status"], lines(json_html(x["response"]["body"])), named)
        for lane, x in zip(c["lanes"], record["exchanges"], strict=True) if lane["kind"] == CONTROL and x["request"]["body"] is None)
    return Template("""
  <article class="exchange" id="$id-record" aria-labelledby="$id-record-title">
    <h3 class="told-aloud" id="$id-record-title">$status: $title</h3>
    <details class="raw" name="record">
      <summary><span class="head"><b class="number">$status</b> <span>$title</span></span></summary>
      <p class="result">$result</p>
      <div class="pane" data-nosnippet>
        <div><h4>$name</h4><pre class="request">$request</pre></div>
        <div><h4>Answer</h4><p class="http">HTTP $status</p><pre class="answer">$answer</pre></div>$calls
        <div class="kept"><div class="rows"><div><h4>Audit row</h4>$fields</div>$session</div><p class="means"><code>threat_type</code> holds the reason of a refusal; <code>threat_detected</code> is true only when a secret was found.$claimed</p>
          <details><summary>The whole audit row, $many fields</summary><pre class="row">$row</pre></details>
          <details><summary>The audit log of this case, from its first request to its last</summary><div class="log" tabindex="0" role="region" aria-label="Audit log, $title">$log</div></details></div>
      </div>
      <p class="file"><a href="recordings/$tag/$id.json" download>Download this case as recorded (JSON)</a></p>
    </details>
  </article>""").substitute(
        id=c["id"], title=esc(c["title"]), status=c["status"], result=esc(c["result"]), tag=record["recorded"]["tag"], name=c["name"], claimed=claimed, calls=calls,
        request=lines(code(head) + body), answer=lines(json_html(e["response"]["body"])), fields=fields(row, ROW_FIELDS), session=session,
        many=len(row), row=lines(json_html(row)), log=log_html(c))


def refusals(cases):
    """The reasons of the refusals, each with the HTTP status that the recording holds for it."""
    parts = ["%s (%d)" % (c["clause"], c["status"]) for c in cases]
    return "%s, or %s" % (", ".join(parts[:-1]), parts[-1])


# ---------------------------------------------------------------- the proofs

# What was tried, the figure that came of it, what it counts, and what else to know. Every
# {name} is a field of status.json's proofs.<key>; ":," writes it with a thousands separator.
PROOFS = [
    ("budget", "{requests:,} requests, {concurrent:,} at a time, against a budget of ${budget_usd}",
     "${overspend_usd}", "over budget", "{served_by_provider:,} were served, and the budget pays for {max_affordable:,}."),
    ("dlp", "{secret_types:,} types of secrets, sent in prompts", "{reached_provider:,}", "reached the provider", ""),
    ("kill", "{requests_after_kill:,} requests after a session was stopped",
     "{reached_provider_after_kill:,}", "reached the provider", "The first refusal came after {first_blocked_response_ms:,} ms."),
    ("revoke", "{requests_after_revoke:,} requests with a key just revoked", "{reached_provider:,}", "reached the provider", "{refused:,} were refused."),
    ("tenancy", "{foreign_requests:,} requests naming another organization’s agent", "{reached_provider:,}", "reached the provider", "{refused:,} were refused."),
    ("failclosed", "{guarded_requests:,} requests that need a check, while Redis was paused for {redis_paused_seconds} s",
     "{reached_provider:,}", "reached the provider", ""),
    ("audit", "{requests_sent:,} requests with an accepted key, refused ones included", "{request_log_rows:,}", "rows in the audit log", ""),
]


# What goes wrong with AI agents, what Oxy does about it, and the figure of the proof. Each {name} is a field
# of the same proof as in PROOFS, so a tile and its row in the table cannot say different things. A new line starts a
# new paragraph, and [words](#place) is a link. The words beside the figure say out of how many it is, so the text below
# need not tell the proof again: the table does.
RISKS = [  # each: what Oxy does, and in a paragraph of its own where that ends. In the order of the cases at the top of the page
    ("dlp", "A prompt leaks an API key or a token",
     "Oxy scans each prompt for the kinds of secrets it knows. A request that holds one is refused before it leaves your servers. By default the audit row names the kind of secret, never the secret.\n"
     "The check looks for the patterns of API keys, tokens, private keys and card numbers: it is a heuristic, not a guarantee. An email address alone is not blocked.",
     "{reached_provider:,}", "of {secret_types:,} types of secrets reached the provider"),
    ("budget", "An agent in a loop spends the LLM budget",
     "Each project has a budget limit on its total spend, and Oxy refuses the first request that no longer fits within it. Nothing resets a budget.\n"
     "The reserve for a request is an estimate: a request that costs more than its reserve can take the project past the limit, and the next one is refused.",
     "${overspend_usd}", "over budget after {requests:,} requests, {concurrent:,} at a time"),
    ("kill", "An agent has to be stopped now",
     "The kill switch stops the agent’s session with one call, and every later request in that session is refused.\n"
     "The stop is for a session, not for the API key: the key keeps working, also for requests that name no session. "
     "To cut the agent off completely, [revoke its key](#proof-revoke): the next request with it is refused.",
     "{reached_provider_after_kill:,}", "of {requests_after_kill:,} later requests reached the provider"),
    ("audit", "Nobody can say afterwards what happened",
     "Every request with an accepted key leaves a row in the audit log, refused ones included. The rows stay when the key is revoked.\n"
     "By default a row keeps metadata, and no prompt or answer text. The log records what happened but cannot undo it: Oxy reverses nothing.",
     "{request_log_rows:,}", "rows in the log for {requests_sent:,} requests"),
]


# What else the same run measured, a sentence each: the checks that answer the first questions of a careful reader. They
# stand under the table. Each {name} is a field of status.json's proofs.<key>, as in PROOFS.
ALSO = [
    ("providerkeys", "Each organization’s requests leave with its own provider key: of {requests:,} requests from {organizations:,} organizations, "
                     "{concurrent:,} at a time, {with_the_other_organizations_key:,} left with the other organization’s key."),
    ("keys", "No key is kept in the clear: {tenant_keys_checked:,} keys were looked for in every name and value that Redis holds, and {found_in_redis:,} were found."),
    ("providererrors", "A request that the provider fails to answer is audited too: {failed_requests:,} such requests left {audit_rows_error:,} rows with the status error."),
    ("surface", "A browser cannot reach the data: of {functions_probed:,} database functions, {callable_by_browser_roles:,} could be called from one, "
                "and {tables_without_rls:,} of {tables:,} tables stand without row-level security."),
]


def also_html(status):
    """The other checks of the run, and how the proofs did over the last weeks, the days they did not hold included."""
    items = []
    for key, text in ALSO:
        if field(status, "proofs.%s.holds" % key) is not True:
            raise Stop("status.json says that the proof '%s' does not hold" % key)
        values = {name: field(status, "proofs.%s.%s" % (key, name)) for name in re.findall(r"\{(\w+)", text)}
        items.append('<li data-proof="%s">%s</li>' % (key, esc(text.format(**values))))
    checks, days, ran, held = (field(status, name) for name in ("latest.checks_passed", "window_days", "days_with_runs", "green_days"))
    if field(status, "latest.checks_failed") != 0 or checks < 1 or not 0 <= held <= ran <= days:
        raise Stop("status.json's latest run or its last days are not what the page says")
    if field(status, "latest.url") != run_of(status):  # the proofs come from an older run when the latest one left none
        raise Stop("status.json's latest run is not the run that its proofs come from, so its checks are not those of the proofs")
    return ('<details class="deeper also"><summary>What else that run measured</summary><ul>%s</ul>'
            '<p>All %d checks of that run passed. In the last %d days the proofs ran on %d days and held on %d of them. <a href="%s">See the run</a>.</p></details>'
            % ("".join(items), checks, days, ran, held, esc(run_of(status))))


def read(source):
    if str(source).startswith("https://"):
        with urllib.request.urlopen(source, timeout=30) as r:
            return r.read().decode()
    return Path(source).read_text()


def parsed(text, name):
    try:
        return json.loads(text)
    except ValueError as e:
        raise Stop("%s is not JSON: %s" % (name, e)) from e


def load_status(source):
    try:
        text = read(source)
    except OSError as e:
        raise Stop("status.json cannot be read, so the page has no proof numbers: %s" % e) from e
    return text, parsed(text, "status.json")


def load_models(source):
    """The text of models.json and what is in it, or twice nothing while the status branch has no such file."""
    if not source:
        return None, None
    try:
        text = read(source)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None
        raise Stop("models.json cannot be read: %s" % e) from e
    except OSError as e:
        raise Stop("models.json cannot be read: %s" % e) from e
    return text, parsed(text, "models.json")


def field(tree, path, name="status.json"):
    for step in path.split("."):
        if not isinstance(tree, dict) or tree.get(step) is None:
            raise Stop("%s has no field '%s'" % (name, path))
        tree = tree[step]
    return tree


def run_of(tree, at="proofs.", name="status.json"):
    """The address of the CI run that the numbers come from."""
    url, run = field(tree, at + "run_url", name), field(tree, at + "run_id", name)
    if url != "%s/actions/runs/%s" % (REPO, run):
        raise Stop("%s's run_url is not a run of %s" % (name, REPO))
    return url


def commit_of(status):
    """The commit that the proofs ran on. An empty one would be the beginning of every other, and the page would name the release."""
    commit = field(status, "proofs.commit")
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(commit)):
        raise Stop("status.json's proofs.commit is not a commit")
    return commit


def one_release(records):
    """Every recording says which code it was made on, and the page says it once for all of them."""
    if len({(r["recorded"]["version"], r["recorded"]["commit"]) for r in records}) != 1:
        raise Stop("the recordings of %s were not all made on the same version and commit" % records[0]["recorded"]["tag"])


def measured_on(commit, recorded):
    """The sentence that says when the proofs ran and on what, next to the release that the recording shows. %s is where the time goes."""
    if recorded["commit"].startswith(commit):
        return "The latest run was on %%s, on the commit of release %s." % esc(recorded["version"])
    # "the latest run on the main branch": the release's own run may be the later one. It is named in the next sentence, when the page
    # knows it, and without one the page says what the numbers are not of
    return "The latest run on the main branch was on %%s, at commit %s%s." % (esc(commit), "" if recorded["tag"] in RELEASE_RUNS else ", not on release %s" % esc(recorded["version"]))


def tests_of(commit, recorded):
    """Whose tests caught the planted bugs, for the line beside the cases: the release's own only when the run was on its commit."""
    return "Its tests" if recorded["commit"].startswith(commit) else "Tests on the main branch"


def release_run(commit, recorded):
    """The run that the code of the recorded release has of its own, for a reader who has just read that the numbers are not from it."""
    run = RELEASE_RUNS.get(recorded["tag"])
    if run is None or recorded["commit"].startswith(commit):
        return ""
    return '<p>The code of release %s has <a href="%s/actions/runs/%d">a run of its own</a>, and its proofs held.</p>' % (esc(recorded["version"]), REPO, run)


def price_of(row):
    """Words for a model so new that Oxy counted it at an assumed price, or nothing."""
    if row.get("price") not in (None, "assumed"):
        raise Stop("models.json has a price '%s' that the page has no words for" % row["price"])
    return "price not confirmed yet" if row.get("price") else ""


def models_html(models):
    """Oxy, checked on real models: one row for each model, with its latest run. A check that did not hold stays on the page."""
    if models is None:
        return ""
    rows = []
    for m in field(models, "models", "models.json"):
        model, provider, answered_as, at, commit, checks = (
            field(m, name, "models.json") for name in ("model", "provider", "answered_as", "at", "commit", "checks"))
        results = [(field(c, "name", "models.json"), field(c, "holds", "models.json")) for c in checks]
        if not results or any(not isinstance(held, bool) for _, held in results):
            raise Stop("models.json has no results for '%s'" % model)
        if "cost_usd" not in m:  # null is an answer: the cost is not known
            raise Stop("models.json has no field 'cost_usd'")
        cost = m["cost_usd"]
        if cost is not None and (isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 <= cost < math.inf):
            raise Stop("models.json's cost_usd for '%s' is not an amount" % model)
        about = [esc(provider) + ("" if answered_as == model else ", answered as " + esc(answered_as)),
                 "%s, Oxy at commit %s" % (time_tag(at), esc(commit))]
        paid = ", ".join(filter(None, ["" if cost is None else "The checks cost " + usd(cost), price_of(m)]))
        about += [paid[0].upper() + paid[1:]] if paid else []
        rows.append('<tr role="row" data-model="%s"><th scope="row" role="rowheader">%s%s%s</th><td role="cell"><ul class="checks">%s</ul></td>'
                    '<td role="cell"><a href="%s">See the run</a></td></tr>' % (
                        esc(model), esc(model), "".join(" <small>%s</small>" % line for line in about),
                        stale("small", at, STALE_MODEL, "Not checked for more than %d days" % STALE_MODEL),
                        "".join('<li%s>%s: <b>%s</b></li>' % ("" if held else ' class="no"', esc(name), "held" if held else "did not hold") for name, held in results),
                        esc(run_of(m, "", "models.json"))))
    if not rows:
        raise Stop("models.json names no model")
    return """
<section class="band" id="models" aria-labelledby="models-title">
  <div class="opening">
    <h2 id="models-title">Checked with real models</h2>
    <p>The same Oxy, with a real model behind it. This is a check of Oxy on each model, not a ranking of the models.</p>
  </div>
  <table class="proofs models" role="table" aria-labelledby="models-title">
    <thead role="rowgroup"><tr role="row"><th scope="col" role="columnheader">Model</th><th scope="col" role="columnheader">What was checked</th><th scope="col" role="columnheader">Where to check</th></tr></thead>
    <tbody role="rowgroup">
%s
    </tbody>
  </table>
  <p class="source">The rows were read from <a href="models.json">models.json</a> when this page was built.</p>
</section>
""" % "\n".join(rows)


def proofs_html(status):
    if field(status, "proofs.all_hold") is not True:
        raise Stop("status.json says that not all proofs hold; nothing to publish until they do")
    url, proofs = run_of(status), []
    for key, *texts in PROOFS:
        if field(status, "proofs.%s.holds" % key) is not True:
            raise Stop("status.json says that the proof '%s' does not hold" % key)
        names = re.findall(r"\{(\w+)", " ".join(texts))
        values = {name: field(status, "proofs.%s.%s" % (key, name)) for name in names}
        # the types of secrets by name, from the run that names them: an older status.json does not, and then the page does not either
        kinds = status["proofs"][key].get("secret_type_names") if key == "dlp" else None
        if kinds is not None:
            if not isinstance(kinds, list) or len(kinds) != values["secret_types"] or not all(isinstance(kind, str) and re.fullmatch(r"[a-z][a-z0-9_]*", kind) for kind in kinds):
                raise Stop("status.json does not name %s types of secrets, each by a plain name" % values["secret_types"])
            texts[-1] = "The types, as Oxy names them: %s." % ", ".join(kinds)
        proofs.append((key, *(esc(text.format(**values)) for text in texts)))
    rows = []
    # proofs in a row that came to the same figure share it: one large zero, and beside it everything that did not get through
    for (figure, counts), group in groupby(proofs, key=lambda proof: proof[2:4]):
        group = list(group)
        for i, (key, tried, _, _, also) in enumerate(group):
            # the roles keep it a table for a screen reader where a narrow page lays it out as blocks
            came = '<td role="cell" class="came%s" rowspan="%d" aria-rowspan="%d"><b>%s</b> <span>%s</span></td>' % (" many" if len(group) > 1 else "", len(group), len(group), figure, counts)
            # the links read alike, so each also says which proof it stands beside, for a reader who hears a list of the links
            rows.append('<tr role="row" id="proof-%s" data-proof="%s">%s<th scope="row" role="rowheader">%s%s</th><td role="cell"><a href="%s">See the run<span class="told-aloud">: %s</span></a></td></tr>'
                        % (key, key, "" if i else came, tried, " <small>%s</small>" % also if also else "", esc(url), tried))
    return "\n".join(rows)


# The colours of the logo, there and back, so that each stands beside its neighbour all the way round a ring and no two ends
# meet. The ring of the proofs is made of them, and the light round the makers' portraits (--ribbon in src/style.css): a test
# compares the two. The five are in the picture of the logo itself, src/mark.webp and src/icon.png.
RIBBON = [(0, "2ab9ff"), (.14, "2f6bff"), (.3, "7a3cf8"), (.44, "ff3a86"), (.5, "ff8d58"), (.56, "ff3a86"), (.7, "7a3cf8"), (.86, "2f6bff"), (1, "2ab9ff")]


def barbs_svg(planted, caught):
    """The ring of the logo as a chart: one pearl for each planted bug, in colour when the proofs caught it and hollow when they
    did not, and under each pearl a petal of thin silk.

    A petal lies over some eight of its neighbours and lets their colours through, which makes the silk of the logo. All the
    petals are drawn first and their white edges on top of them all, so no petal is the first or the last, and the colours go
    there and back: the ring has no beginning. The more petals there are, the thinner each one is, so the silk keeps its depth.
    src/page.js moves a petal, its edge and its pearl together, round the middle of the ring: keep the three lists in one order."""
    thin = 1 - .08 ** (360 / (52 * planted))  # so that the petals that lie over one another let 8 % of the paper through

    def colour(t):
        (a, one), (b, two) = next(pair for pair in zip(RIBBON, RIBBON[1:]) if t <= pair[1][0])
        mix = [int(one[i:i + 2], 16) + (int(two[i:i + 2], 16) - int(one[i:i + 2], 16)) * (t - a) / (b - a) for i in (0, 2, 4)]
        return "#%02x%02x%02x" % tuple(map(round, mix))

    def spot(radius, degrees):
        a = math.radians(degrees)
        return "%.1f %.1f" % (100 + radius * math.cos(a), 100 + radius * math.sin(a))

    petals, edges, pearls = [], [], []
    for i in range(planted):
        at, held = 120 + 360 * i / planted, i < caught
        tint = colour(i / planted) if held else "#8b93b3"
        out = "M%sC%s %s %s" % (spot(61, at), spot(77, at - 3), spot(94, at + 18), spot(91, at + 52))  # from the root to the tip, along the outer edge
        petals.append('<path d="%sC%s %s %sZ" fill="%s"/>' % (out, spot(82, at + 41.5), spot(63, at + 31), spot(61, at), tint))
        edges.append('<path d="%s"/>' % out)
        x, y = spot(94.5, at + 52).split()
        pearls.append('<circle cx="%s" cy="%s" r="1.9" %s/>' % (x, y, 'fill="%s"' % tint if held else 'class="missed"'))
    return ('<svg class="barbs" viewBox="0 0 200 200" aria-hidden="true"><mask id="drawn"><circle class="faint" cx="100" cy="100" r="79"/><circle cx="100" cy="100" r="79" pathLength="1"/></mask>'
            '<g mask="url(#drawn)"><g class="petals" fill-opacity="%.3f">%s</g><g class="edges">%s</g><g class="pearls">%s</g></g></svg>'
            % (thin, "".join(petals), "".join(edges), "".join(pearls)))


def risks_html(status):
    tiles = []
    for key, *texts in RISKS:
        names = re.findall(r"\{(\w+)", " ".join(texts))
        values = {name: field(status, "proofs.%s.%s" % (key, name)) for name in names}
        risk, answer, figure, counts = (esc(text.format(**values)) for text in texts)
        answer = "".join("<p>%s</p>" % part for part in re.sub(r"\[([^\]]+)\]\((#[\w-]+)\)", r'<a href="\2">\1</a>', answer).split("\n"))
        # the four links read alike, so each also says which proof it leads to, for a reader who hears a list of the links
        tiles.append('<li data-proof="%s"><h3>%s</h3><p class="sum"><b>%s</b> %s</p><div>%s</div><a href="#proof-%s">See the proof<span class="told-aloud">: %s</span></a></li>'
                     % (key, risk, figure, counts, answer, key, risk))
    return "\n".join(tiles)


# ---------------------------------------------------------------- the page

# The one figure of this page that is not Oxy's own: the global average, from IBM's press release of 29 July 2026.
# The report comes out each July, so the figure and the address change together then.
BREACH = ("$4.99 million", "July 2026", "https://newsroom.ibm.com/2026-07-29-ibm-study-one-in-four-malicious-breaches-are-ai-enabled,-costing-companies-6-million-on-average")
# For each answer: what the AI did, in the list of the single requests and as a row of the table, and what was at stake when
# Oxy blocked it (whose loss, and which). "The AI" and not "the agent": this part is for readers who do not build agents. The
# order is that of the cases at the top of the page and of the four risks: the table says the same thing once more, in one look.
ANSWERS = {200: ("sent a prompt", "Sent a clean prompt", None),
           451: ("sent a prompt with a secret in it", "Put a secret in a prompt", ("Your company.", "A secret, once sent, cannot be taken back. A data breach costs %s on average." % BREACH[0])),
           402: ("asked for more than the budget had left", "Asked for more than the budget had left", ("Your money.", "The AI would have kept spending.")),
           410: ("sent a request in a stopped session", "Went on after you had stopped it", ("Your reputation.", "The AI would have kept acting in your name."))}


def recorded_requests(d):
    """The requests of the dashboard's recording, in their order, each with the tokens and the cost that its audit row had."""
    # a call that steers Oxy leaves no row among the requests
    requests = [{key: field(s, key, "dashboard.json") for key in ("status", "tokens", "cost_usd")} for s in d["sent"] if s["name"] != "kill"]
    costs = [Decimal(str(r["cost_usd"])) for r in requests]
    served = [cost for r, cost in zip(requests, costs) if r["status"] == 200]
    if not served or not sum(costs) <= Decimal(d["budget_usd"]) < sum(costs) + served[-1]:
        raise Stop("the requests of dashboard.json do not add up to its budget")
    return requests


def board_html(requests, budget_usd, name, source):
    """What the AI tried and what Oxy did, in one row for each answer that Oxy has: this one table says what Oxy is for. Below
    the rows stands the audit log as a line of marks, one for each request, in their order. It is complete as it stands.
    page.js lets the marks come in once, in under five seconds, and counts them up to the figures that are written here.
    source: what it is drawn from, and of which day. It stands on the sheet, so that nobody takes it for a system at work.
    Returns the sheet, and the list of the single requests, which is folded away below it."""
    budget, spent, rows, times = Decimal(str(budget_usd)), Decimal(0), [], dict.fromkeys(ANSWERS, 0)
    if not requests or budget <= 0:
        raise Stop("%s has no requests or no budget to draw the dashboard from" % name)
    real = "model" in requests[0]
    for n, r in enumerate(requests, 1):
        status, tokens, cost = (field(r, key, name) for key in ("status", "tokens", "cost_usd"))
        if status not in ANSWERS:
            raise Stop("%s has an answer %s that the page has no words for" % (name, status))
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not 0 <= x < math.inf for x in (tokens, cost)):
            raise Stop("%s has a request without a proper number of tokens or cost" % name)
        passed, price = status == 200, price_of(r)
        spent, times[status] = spent + Decimal(str(cost)), times[status] + 1
        did = ANSWERS[status][0]
        did = "<b>%s</b> %s" % (esc(field(r, "model", name)), did) if real else did[0].upper() + did[1:]
        rows.append('<tr role="row"%s data-kind="%d"><th scope="row" role="rowheader">%d</th><td role="cell">%s</td><td role="cell">%s, HTTP %d</td><td role="cell">%s</td></tr>' % (
            "" if passed else ' class="no"', status, n, did, "Passed" if passed else "Blocked", status,
            "%s for %s tokens%s" % (usd(cost), number(tokens), price and ", " + price) if passed else usd(cost)))

    def head(*names):
        return '<thead role="rowgroup"><tr role="row">%s</tr></thead>' % "".join('<th scope="col" role="columnheader">%s</th>' % name for name in names)

    lines = []
    for status, (_, did, stake) in ANSWERS.items():
        if not times[status]:
            continue
        passed = stake is None
        means = ("<b>Your budget: %s of %s spent.</b> Only what passes is paid for. A blocked request costs nothing.%s" % (counted(spent), usd(budget), '<svg class="used" viewBox="0 0 100 4" preserveAspectRatio="none" aria-hidden="true"><rect width="%.2f" height="4"/></svg>'
                 % min(spent / budget * 100, 100))) if passed else "<b>%s</b> %s" % stake
        lines.append('<tr role="row" class="%s" data-kind="%d"><th scope="row" role="rowheader">%s</th><td class="came" role="cell"><b data-count="%d">%d</b> %s</td><td class="means" role="cell">%s</td></tr>'
                     % ("yes" if passed else "no", status, did, status, times[status], "passed" if passed else "blocked", means))
    if sum(Decimal(str(r["cost_usd"])) for r in requests if r["status"] != 200):
        raise Stop("%s has a blocked request that cost something, and the page says that they cost nothing" % name)
    marks = "".join('<li%s data-kind="%d"></li>' % ("" if r["status"] == 200 else ' class="no"', r["status"]) for r in requests)
    board = """<div class="frame board">
    <div class="sheet">
      <table class="ledger" role="table" aria-labelledby="dashboard-title">%s<tbody role="rowgroup">%s</tbody></table>
      <div class="trail"><p><b>The audit log keeps all %d</b>, the blocked ones too, in the order they came.</p><ol class="marks" aria-hidden="true">%s</ol></div>
    </div>
    <p class="played">%s</p>
  </div>""" % (head("What the AI tried", "What Oxy did", "What was at stake"), "".join(lines), len(requests), marks, source)
    return board, '<div class="list" data-nosnippet><table role="table" aria-label="The requests, one by one">%s<tbody role="rowgroup">%s</tbody></table></div>' % (
        head("Request", "What the AI did", "What Oxy did", "Cost"), "".join(rows))


def breach_note(requests):
    """Where the cost of a breach comes from, when a row of the dashboard names it."""
    if all(r["status"] != 451 for r in requests):
        return ""
    return 'The %s is the global average in <a href="%s">IBM’s report of %s</a>, and not a figure of Oxy. ' % (BREACH[0], esc(BREACH[2]), BREACH[1])


def small_print(words):
    """What stands under the dashboard in small print, or nothing where there is nothing to say."""
    return '<p class="source">%s</p>' % words.strip() if words.strip() else ""


def folded(requests, singles, words):
    """What stands under the table: where the one foreign figure comes from, and, folded away, the single requests."""
    return small_print(breach_note(requests)) + '\n  <details class="deeper"><summary>All %d requests, one by one</summary>%s%s</details>' % (len(requests), singles, small_print(words))


def dashboard(folder, models):
    """The dashboard and the words above it: from the last check with real models when there is one, or from the recording of
    the release. The two pictures of Oxy's own dashboard are always those of the release."""
    d = load_recording(folder, "dashboard")
    values = {}
    for name, p in d["pictures"].items():
        if not (folder / ("dashboard-%s.png" % name)).is_file():
            raise Stop("%s has no picture '%s'" % (folder.name, name))
        values["%s_size" % name] = 'data-width="%d" data-height="%d"' % (p["width"], p["height"])
    if models and "board" in models:
        m = field(models, "board", "models.json")
        requests, budget, at, commit = (field(m, key, "models.json") for key in ("requests", "budget_usd", "at", "commit"))
        for r in requests:
            field(r, "model", "models.json")
        values["board_about"] = ("<p>These requests went to real models on %s, through Oxy at commit %s. The page draws the table from the audit log of <a href=\"%s\">that run</a>.</p>%s"
                                 % (time_tag(at), esc(commit), esc(run_of(m, "", "models.json")), stale("p", at, STALE_MODEL, "That run is more than %d days old." % STALE_MODEL)))
        board, singles = board_html(requests, budget, "models.json", "The run of %s" % day_tag(at))
        return {**values, "board": board, "board_note": folded(requests, singles, "")}
    # above the table: what it is. The single requests are for who wants to check it, and fold away below
    values["board_about"] = '<p>One run of an AI through Oxy, drawn from <a href="recordings/%s/dashboard.json">a recording</a>: what went through, what did not, and what was at stake.</p>' % folder.name
    source = "A recording of release %s, made on %s" % (esc(d["recorded"]["version"]), day_tag(d["recorded"]["at"]))
    requests = recorded_requests(d)
    board, singles = board_html(requests, d["budget_usd"], "dashboard.json", source)
    return {**values, "board": board, "board_note": folded(requests, singles, "The page draws the table from a recording. A stand-in for the model provider gave the answers. "
                                                           "For each request the recording holds the answer, the tokens and the cost.")}


def still(folder, name):
    return next(iter(sorted(folder.glob(name + "-*x*.jpg"))), None)


def card_place(picture):
    """Where the picture stands on the site. Its release is part of the address: the services that show links keep a picture by
    its address, so the one of a new release needs a new address to be seen."""
    return Path("stills") / picture.parent.name / picture.name


def card_html(picture, alt):
    """The picture that goes with a link to the page."""
    width, height = re.findall(r'"(\d+)"', size_of(picture))
    lines = [("property", "og:image", ADDRESS + card_place(picture).as_posix()), ("property", "og:image:type", "image/jpeg"), ("property", "og:image:width", width),
             ("property", "og:image:height", height), ("property", "og:image:alt", alt), ("name", "twitter:card", "summary_large_image")]
    return "\n".join('<meta %s="%s" content="%s">' % (kind, name, esc(value)) for kind, name, value in lines)


def search_data(version, picture):
    """What the page says, as data for search engines: the site and its name, the code, and the two people who make it. It
    names no price and no rating, so it asks a search engine for no stars; it only says what Oxy is and whose it is."""
    people = [{"@type": "Person", "@id": m["id"], "name": m["name"], "url": m["url"], "sameAs": m["same"]} for m in MAKERS]
    site = {"@type": "WebSite", "@id": ADDRESS + "#site", "url": ADDRESS, "name": "Oxy", "alternateName": ["Oxy LLM gateway", "oxy.dev"], "inLanguage": "en"}
    code = {"@type": "SoftwareSourceCode", "@id": ADDRESS + "#oxy", "name": "Oxy", "alternateName": "Oxy LLM gateway", "description": ABOUT, "url": ADDRESS,
            "codeRepository": REPO, "version": version, "license": LICENCE, "author": [{"@id": m["id"]} for m in MAKERS],
            "maintainer": [{"@id": m["id"]} for m in MAKERS], "isPartOf": {"@id": site["@id"]},
            "keywords": "LLM gateway, AI gateway, LLM proxy, AI agents, budget limit, kill switch, secret detection, audit log, self-hosted, open source"}
    if picture:
        code["image"] = ADDRESS + card_place(picture).as_posix()
    # "<" is written as an escape, so that nothing in the data can end the script element it stands in
    return json.dumps({"@context": "https://schema.org", "@graph": [site, code, *people]}, ensure_ascii=False).replace("<", "\\u003c")


def sitemap(*stamps):
    """One address, and the day of the newest thing on it: the last run of the proofs, or the recording when that is newer."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            "  <url><loc>%s</loc><lastmod>%s</lastmod></url>\n</urlset>\n" % (ADDRESS, max(map(when, stamps)).date().isoformat()))


def for_assistants(version, tag, said):
    """llms.txt: what Oxy is and where to go on, short and in Markdown, for an AI assistant that is asked about Oxy or told to
    set it up. It says nothing the page does not say."""
    return Template("""# Oxy

> $about

Oxy runs on your own servers, between your AI agents and the model provider: OpenAI, Anthropic, Gemini, or any OpenAI-compatible endpoint. It refuses a request when $said; the number is the HTTP status of that refusal. Agents call it through the OpenAI API and change two things: the base URL and the key. An agent that names its session in the request can be stopped with the kill switch. This kind of software is also called an AI gateway or an LLM proxy. It is under the Apache License 2.0. The page at $address shows recordings of release $version, not a live system.

Two people build and maintain it, with an equal share: $makers.

## Start

These commands start release $version on a machine that has git and Docker with Compose. No cloud account is needed.

```
git clone $repo.git
cd oxy-llm-gateway
git checkout -q $tag
docker compose up -d --build --wait
```

- [Quickstart]($repo#quickstart): when the stack is up, sign in to the dashboard, add the provider's key, create an Oxy key, and send the first request with the Oxy key
- [The lab]($repo/tree/main/docs/workshop): each refusal, step by step, without a model provider's key
- [Open in GitHub Codespaces](https://codespaces.new/heyvaldemar/oxy-llm-gateway?quickstart=1): the whole stack, with a stand-in for the model provider
- [Release $version]($repo/releases/tag/$tag)

## Evidence

- [Proofs](${address}#proofs): what the tests measured on their last run, with a link to that run
- [status.json](${address}status.json): the numbers of that run
- [The recorded cases](${address}#record): three refused requests, each with its answer and its audit row

## Limits

- [Scope and honest limitations]($repo#scope-and-honest-limitations): Oxy is a reference implementation, not a managed or certified service, and there is no service level agreement. The check for secrets matches patterns and is a heuristic, not a guarantee. A stop is for a session, not for the API key. With the default settings Oxy keeps the whole answer to some requests in a response cache for a limited time. A budget is a limit on a project's total spend, and nothing resets it. A request that costs more than Oxy reserved for it can take a project past its budget, and the next one is refused.

## Source

- [Repository]($repo)
- [Documentation]($repo/tree/main/docs)
- [Security policy]($repo/blob/main/SECURITY.md)
- [Licence]($repo/blob/main/LICENSE): Apache License 2.0
""").substitute(about=ABOUT, said=said, address=ADDRESS, repo=REPO, version=version, tag=tag, makers=" and ".join("[%s](%s)" % (m["name"], m["url"]) for m in MAKERS))


# What the recorder cuts out of a recording, by its marker, and the page's words for it. A marker without words here stops the
# build: nothing is left out of a recording without the page naming it.
CUTS = (
    (r"API key", "the API key"),
    (r"…", "all of each made-up secret but its first four characters"),
    (r"agent context, ([0-9,]+) characters", "the context that the agent in the loop sends with every request ({} characters, too long to show)"),
)


def cuts_text(cases):
    """The sentence that names everything the recorder cut out of the cases on the page."""
    markers = sorted({cut["marker"] for c in cases for cut in c["record"]["cut"]})
    named, known = [], set()
    for pattern, words in CUTS:
        found = [m for m in (re.fullmatch(r"\[cut: %s\]" % pattern, marker) for marker in markers) if m]
        if len(found) > 1:
            raise Stop("the recording cuts out two things that the page would name with the same words: %s" % ", ".join(m.group(0) for m in found))
        named += [words.format(*m.groups()) for m in found]
        known.update(m.group(0) for m in found)
    if not named or known != set(markers):
        raise Stop("the recording cuts out something the page has no words for: %s" % (", ".join(sorted(set(markers) - known)) or "nothing is marked"))
    listed = named[0] if len(named) == 1 else ", ".join(named[:-1]) + (", and " if len(named) > 2 else " and ") + named[-1]
    return "Cut out, each with a mark where it stood: %s. No other value is changed." % listed


def page(recordings, tag, status_source, stills=SITE / "stills", draft=False, models_source=None):
    """The page, the files it shows, and the two sources as they were read."""
    folder = recordings / tag
    shown = [s for s in SCENARIOS if version_of(tag) >= s["since"]]
    cases = [case_of(s, load_recording(folder, s["id"])) for s in shown]
    status_text, status = load_status(status_source)
    models_text, models = load_models(models_source)
    recorded = cases[0]["record"]["recorded"]
    one_release([c["record"] for c in cases] + [load_recording(folder, "dashboard")])
    proven = commit_of(status)
    card = still(stills / tag, "card")
    if not card and not draft:
        raise Stop("no still picture of the page for %s; tests/browser.py makes it from a --draft build" % tag)
    values = {
        "address": ADDRESS, "repo": REPO, "tag": tag, "version": esc(recorded["version"]),
        "title": esc(TITLE), "about": esc(ABOUT), "shared": esc(SHARED), "data": search_data(recorded["version"], card),
        "commit": recorded["commit"], "commit_short": recorded["commit"][:7],
        "recorded_day": day_tag(recorded["at"]),  # the cases are recorded one after another, so the page names the day and no time
        "cuts": esc(cuts_text(cases)),
        "card": card_html(card, CARD_ALT.format(words=prompt_of(cases[0]["exchange"]), status=cases[0]["status"])) if card else "",
        "tabs": "".join(map(tab_html, cases)),
        "cases": "".join(case_html(c, c is cases[0]) for c in cases),
        "exchanges": "".join(map(exchange_html, cases)), "invite": esc(cases[0]["invite"]),
        "proofs": proofs_html(status), "also": also_html(status), "risks": risks_html(status), "run_url": esc(run_of(status)),
        # a letter for a reader who would not run Oxy but knows who would: a question, what it is, and the page from its top
        "forward": esc("mailto:?subject=%s&body=%s" % (urllib.parse.quote(FORWARD), urllib.parse.quote("%s\n\n%s\n\n%s" % (ASKS, ABOUT, ADDRESS)))),
        "planted": "{:,}".format(field(status, "proofs.plants.planted")), "caught": "{:,}".format(field(status, "proofs.plants.caught")),
        "barbs": barbs_svg(field(status, "proofs.plants.planted"), field(status, "proofs.plants.caught")),
        "proof_commit": esc(proven),
        "proof_run": measured_on(proven, recorded) % time_tag(field(status, "proofs.at")), "own_run": release_run(proven, recorded), "tests_of": tests_of(proven, recorded),
        "proof_old": stale("p", field(status, "proofs.at"), STALE_RUN, "That run is more than two days old, so newer numbers may be missing here."),
        "models": models_html(models),
        **dashboard(folder, models)}
    files = {Path("recordings") / tag / name: folder / name for name in
             [s["id"] + ".json" for s in shown] + ["dashboard.json", "dashboard-overview.png", "dashboard-requests.png"]}
    if card:
        files[card_place(card)] = card
    sources = {"status.json": status_text, **({"models.json": models_text} if models else {}),
               "sitemap.xml": sitemap(field(status, "proofs.at"), recorded["at"]), "llms.txt": for_assistants(recorded["version"], tag, refusals(cases))}
    return Template((SITE / "src/index.html").read_text()).substitute(values), files, sources


def lean(css):
    """The style sheet without its comments and its empty lines. They are for whoever changes it, and a visitor pays for them."""
    return re.sub(r"\n\s*\n+", "\n", re.sub(r"/\*.*?\*/", "", css, flags=re.S)).strip() + "\n"


def build(recordings, tag, status_source, dist, draft=False, models_source=None):
    if dist.exists():
        shutil.rmtree(dist)
    text, files, sources = page(recordings, tag or newest(recordings), status_source, draft=draft, models_source=models_source)
    out = {Path("index.html"): text.encode(), **{Path(name): source.encode() for name, source in sources.items()}}
    for source in sorted((SITE / "src").rglob("*")):
        path = source.relative_to(SITE / "src")
        if source.is_file() and path != Path("index.html") and not any(part.startswith(".") for part in path.parts):
            out[path] = lean(source.read_text()).encode() if path.suffix == ".css" else source.read_bytes()
    out.update({path: source.read_bytes() for path, source in files.items()})
    for path, data in out.items():
        found = path.suffix not in (".png", ".jpg", ".webp", ".woff2") and KEY_SHAPES.search(data.decode())
        if found:
            raise Stop("%s would publish something shaped like a key (%d characters)" % (path, len(found.group())))
    for path, data in out.items():
        (dist / path).parent.mkdir(parents=True, exist_ok=True)
        (dist / path).write_bytes(data)
    return out


def main():
    p = argparse.ArgumentParser(description="Build the oxy.dev page into site/dist.")
    p.add_argument("--status", metavar="FILE", help="read status.json from FILE, not from the status branch")
    p.add_argument("--models", metavar="FILE", help="read models.json from FILE; without it the status branch is asked, unless --status names a file")
    p.add_argument("--recording", metavar="TAG", help="the release whose recording is shown (default: the newest)")
    p.add_argument("--recordings", metavar="DIR", type=Path, default=SITE / "recordings")
    p.add_argument("--out", metavar="DIR", type=Path, default=SITE / "dist")
    p.add_argument("--draft", action="store_true", help="build without the still pictures when there are none yet")
    a = p.parse_args()
    try:
        out = build(a.recordings, a.recording, a.status or STATUS_URL, a.out, a.draft, a.models or (None if a.status else MODELS_URL))
    except Stop as e:
        sys.exit("build stopped: %s" % e)
    print("built %d files into %s" % (len(out), a.out))


if __name__ == "__main__":
    main()
