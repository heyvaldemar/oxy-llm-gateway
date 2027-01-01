#!/usr/bin/env python3
"""camera.py - take the dashboard's pictures from a running released stack.

Service "camera" in compose.recorder.yml. Makes a fresh demo organization with the
release's own demo_setup.py, sends it a few requests of the kinds the page shows
(served, a secret, a killed session, a budget of BUDGET dollars that runs out; each
served request carries a large context, and compose.camera.yml gives the stand-in
the same usage), signs in through the
magic link the way a person does, and photographs one part of each page: the cards of
the overview (the list of API keys under them stays out, it shows how a key starts)
and the top of the request list. The dashboard shows sample data until an OpenAI key
is stored, so after the traffic, which went to the recording fake provider, the
engine's own test key is stored. The script stops when a page still shows sample data,
or when the budget card is not what the database holds.

Writes site/recordings/<tag>/dashboard-*.png and dashboard.json, which says what
was sent, with the tokens and the cost of each audit row, and which pages were
photographed.
"""
import json
import re
import secrets
import sys
import time
from decimal import Decimal
from pathlib import Path

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from record import CHAT, ENGINE, OUT, Demo, http, large_request, load_release, load_setup, now  # noqa: E402

ORIGIN = "http://localhost:3080"
MAILPIT = "http://mailpit:8025"
PAGES = {"overview": "/dashboard", "requests": "/dashboard/requests"}
VIEWPORT = {"width": 1280, "height": 800}
ROWS = 8  # how many rows of the request list are in the picture
BUDGET = "50"
MODEL = "gpt-6-astra"
# An agent that reads a large context to close one ticket. The stand-in must answer with
# the same usage (compose.camera.yml), so a request costs what was set aside for it.
INPUT, OUTPUT = 200_000, 10_000


def traffic(demo):
    """A bad hour of an agent. How many of these requests BUDGET dollars buy follows from
    the price of the first."""
    ids = {"X-Oxy-Agent-Id": demo.agent, "X-Oxy-Session-Id": demo.session}

    def ask(name, ticket, headers=None, expect=200):
        body, _ = large_request(MODEL, "Summarize ticket %d" % ticket, INPUT, OUTPUT)
        demo.send(name, "POST", CHAT, body, headers, expect)

    demo.budget(BUDGET)
    ask("served", 1)
    row = demo.exchanges[0]["audit_row"]
    if (row["prompt_tokens"], row["completion_tokens"]) != (INPUT, OUTPUT):
        sys.exit("the stand-in did not answer with this case's usage: start it with compose.camera.yml")
    paid = int(Decimal(BUDGET) / Decimal(str(row["cost_usd"])))
    for i in range(2, paid - 2):
        ask("served", i)
    demo.chat("secret", "Deploy with token ghp_" + secrets.token_hex(18), expect=451)
    ask("served", paid - 2, ids)
    demo.send("kill", "POST", "/v1/agent-sessions/%s/kill" % demo.session, audited=False)
    demo.chat("killed", "Delete the old backups", ids, expect=410)
    for i in (paid - 1, paid):
        ask("served", i)
    for _ in range(2):
        ask("budget", paid + 1, expect=402)


def settled(demo):
    """The project's row, once the worker has copied the whole spend to it."""
    spent = sum(Decimal(str(e["audit_row"]["cost_usd"])) for e in demo.exchanges if e["audit_row"])
    for _ in range(120):
        project = demo.table("projects", "id=eq." + demo.project)[0]
        if Decimal(str(project["current_spend"])) == spent:
            return project
        time.sleep(0.5)
    sys.exit("the stored spend is still not the sum of the audit rows, %s" % spent)


def overview(page, project):
    """The three cards; stops when the budget card is not what the database holds."""
    used = Decimal(str(project["current_spend"])) / Decimal(str(project["budget_limit"])) * 100
    page.get_by_text("%.1f%% used" % used).wait_for(timeout=20_000)
    cards = page.locator("div.grid").filter(has_text="Budget Usage").filter(has_text="Threats Blocked").last
    page.wait_for_timeout(2000)  # a frame taken at once came out dimmed
    return cards.bounding_box()


def requests(page, project):
    """The request list from its header to the end of row ROWS."""
    table = page.locator("table").first.bounding_box()
    last = page.locator("table tbody tr").nth(ROWS - 1).bounding_box()
    return {**table, "height": last["y"] + last["height"] - table["y"]}


def magic_link(email):
    for _ in range(60):
        _, found = http("GET", MAILPIT + "/api/v1/messages?limit=50")
        for m in found["messages"]:
            if any(to["Address"] == email for to in m["To"]):
                _, mail = http("GET", "%s/api/v1/message/%s" % (MAILPIT, m["ID"]))
                link = re.search(r"https?://[^\s\"<>)]*/auth/v1/verify[^\s\"<>)]*", mail["HTML"] or mail["Text"])
                if link:
                    return link.group(0).replace("&amp;", "&")
        time.sleep(0.5)
    sys.exit("no sign-in mail for the demo user")


def main():
    release, setup = load_release(), load_setup()
    session = {}
    plain_call = setup.call

    def call(method, url, body=None, headers=None):
        """demo_setup's own call; keeps the demo user's session for the provider step."""
        status, answer = plain_call(method, url, body, headers)
        if url.endswith("/signup"):
            session.update(token=answer["access_token"], email=body["email"])
        return status, answer

    setup.call = call
    demo, at = Demo(setup), now()
    traffic(demo)
    auth = {"Authorization": "Bearer " + session["token"], "Content-Type": "application/json",
            "X-CSRF-Token": "camera", "Cookie": "csrf_token=camera"}
    status, answer = http("POST", ENGINE + "/management/provider",
                          {"provider_name": "openai", "openai_key": "sk-test-placeholder"}, auth)
    if status != 200:
        sys.exit("storing the test key answered %s: %s" % (status, answer))
    project = settled(demo)

    folder = OUT / release["tag"]
    folder.mkdir(parents=True, exist_ok=True)
    pictures = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        page = browser.new_context(viewport=VIEWPORT, device_scale_factor=2, locale="en-US", timezone_id="UTC",
                                   reduced_motion="reduce", color_scheme="light").new_page()
        page.set_default_timeout(120_000)  # a dev server: each page compiles on its first visit
        page.goto(ORIGIN + "/login")
        page.evaluate("localStorage.setItem('cookie_consent_acknowledged', 'true')")
        page.fill("input[type=email]", session["email"])
        page.get_by_role("button", name=re.compile("magic link", re.I)).click()
        page.goto(magic_link(session["email"]))
        page.wait_for_url(re.compile("/dashboard"))
        for name, path in PAGES.items():
            page.goto(ORIGIN + path)
            page.wait_for_timeout(5000)  # the data loads and the counters count up
            text = page.inner_text("body")
            sample = re.search(r".*(demo data|demo mode|demo dashboard|sample data).*", text, re.I)
            if sample:
                sys.exit("%s shows the dashboard's sample data: %s" % (path, sample.group(0)[:200]))
            # The dev server's own badge is not part of the product.
            page.add_style_tag(content="nextjs-portal{display:none!important}")
            box = {"overview": overview, "requests": requests}[name](page, project)
            pad = 8 if name == "overview" else 0  # the cards' own shadow
            clip = {"x": box["x"] - pad, "y": box["y"] - pad,
                    "width": box["width"] + 2 * pad, "height": box["height"] + 2 * pad}
            page.screenshot(path=str(folder / ("dashboard-%s.png" % name)), full_page=True, clip=clip)
            pictures[name] = {"page": path, "width": round(clip["width"]), "height": round(clip["height"])}
            print("photographed %s" % path)
        browser.close()

    (folder / "dashboard.json").write_text(json.dumps({
        "scenario": "dashboard", "recorded": {**release, "at": at, "provider": "proofs/fake_provider.py"},
        "budget_usd": BUDGET, "pictures": pictures, "rows_shown": ROWS,
        "sent": [{"name": e["name"], "status": e["response"]["status"],
                  **({"tokens": e["audit_row"]["total_tokens"], "cost_usd": e["audit_row"]["cost_usd"]} if e["audit_row"] else {})}
                 for e in demo.exchanges]}, indent=1) + "\n")


if __name__ == "__main__":
    main()
