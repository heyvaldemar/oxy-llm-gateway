#!/usr/bin/env python3
"""test_site.py - what the page shows is what was recorded, and a bad source stops the build.

    python3 -m unittest discover site/tests

Standard library only and no network: status.json comes from tests/status.json, a copy
of the file on the status branch. browser.py next to this file tests the page in a browser.
"""
import copy
import json
import math
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SITE))
import build  # noqa: E402

STATUS = SITE / "tests/status.json"
TAG = build.newest(SITE / "recordings")
FOLDER = SITE / "recordings" / TAG
VOID = {"meta", "link", "img", "input", "br", "wbr"}


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent, self.children = tag, dict(attrs), parent, []

    def all(self, tag=None, cls=None):
        for c in self.children:
            if isinstance(c, Node):
                if (tag is None or c.tag == tag) and (cls is None or cls in c.attrs.get("class", "").split()):
                    yield c
                yield from c.all(tag, cls)

    def one(self, tag=None, cls=None):
        found = list(self.all(tag, cls))
        assert len(found) == 1, "%d of %s.%s" % (len(found), tag, cls)
        return found[0]

    @property
    def text(self):
        return "".join(c.text if isinstance(c, Node) else c for c in self.children)


class Tree(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.root = self.at = Node("root", [], None)
        self.feed(text)
        assert self.at is self.root, "unclosed <%s>" % self.at.tag

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.at)
        self.at.children.append(node)
        if tag not in VOID:
            self.at = node

    def handle_endtag(self, tag):
        assert self.at.tag == tag, "</%s> closes <%s>" % (tag, self.at.tag)
        self.at = self.at.parent

    def handle_data(self, data):
        self.at.children.append(data)


def run(*args):
    return subprocess.run([sys.executable, str(SITE / "build.py"), *map(str, args)], capture_output=True, text=True)


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dist = Path(cls.tmp.name) / "dist"
        done = run("--status", STATUS, "--out", cls.dist)
        assert done.returncode == 0, done.stderr
        cls.html = (cls.dist / "index.html").read_text()
        cls.root = Tree(cls.html).root
        cls.cases = {c.attrs["id"]: c for c in cls.root.all("section", "case")}
        cls.whole = {a.attrs["id"].removesuffix("-record"): a for a in cls.root.all("article", "exchange")}
        cls.records = {name: json.loads((FOLDER / (name + ".json")).read_text()) for name in cls.cases}

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def refused(self, name):
        """The first request of a case that Oxy refused: its number and its exchange."""
        return next((n, e) for n, e in enumerate(self.records[name]["exchanges"], 1) if e["response"]["status"] >= 400)

    def name_of(self, name, n):
        """What the page calls an exchange. The agent's own requests are counted; the call that stops a session comes from a person."""
        exchanges = self.records[name]["exchanges"]
        if exchanges[n - 1]["audit_row"] is None:
            return "sent one call"
        own = [i for i, e in enumerate(exchanges, 1) if e["audit_row"] is not None]
        return "Request %d of %d" % (own.index(n) + 1, len(own))

    def test_the_refused_request_of_every_case_is_there_whole(self):
        self.assertEqual(list(self.cases), ["secret", "budget", "killed"])  # the secret first: the loss that cannot be called back
        self.assertEqual(list(self.whole), list(self.cases))
        for name, article in self.whole.items():
            with self.subTest(case=name):
                record, (n, e) = self.records[name], self.refused(name)
                self.assertEqual(next(article.all("h4")).text, self.name_of(name, n))
                head, _, body = article.one("pre", "request").text.partition("\n\n")
                first, *headers = head.split("\n")
                self.assertEqual(first, "%s %s" % (e["request"]["method"], e["request"]["path"]))
                self.assertEqual(dict(h.split(": ", 1) for h in headers), e["request"]["headers"])
                self.assertEqual(json.loads(body), e["request"]["body"])
                self.assertEqual(article.one("p", "http").text, "HTTP %d" % e["response"]["status"])
                self.assertEqual(article.one("b", "number").text, str(e["response"]["status"]))
                self.assertEqual(json.loads(article.one("pre", "answer").text), e["response"]["body"])
                self.assertEqual(json.loads(article.one("pre", "row").text), e["audit_row"])
                self.assertIn("The whole audit row, %d fields" % len(e["audit_row"]), [s.text for s in article.all("summary")])
                rows = [e["audit_row"]] + ([record["session_row"]] if "session_row" in record else [])
                shown = list(article.all("dl"))
                self.assertEqual(len(shown), len(rows))
                for part, row in zip(shown, rows):
                    for item in part.all("div"):
                        value = row[item.one("dt").text]
                        self.assertEqual(item.one("dd").text, value if isinstance(value, str) else json.dumps(value))
                # where the request named a session, and session_id is empty all the same, the page says why
                self.assertEqual("the row keeps them as claimed" in article.text, name == "killed")

    def test_the_log_has_a_row_for_every_recorded_exchange(self):
        for name, article in self.whole.items():
            exchanges = self.records[name]["exchanges"]
            names = [th.text.removesuffix(", UTC") for th in article.one("thead").all("th")]
            rows = list(article.one("tbody").all("tr"))
            self.assertEqual(len(rows), len(exchanges))
            for tr, e in zip(rows, exchanges):
                cells = [td.text for td in tr.all("td")]
                if e["audit_row"] is None:
                    self.assertEqual((tr.attrs.get("class"), cells), ("call", ["", "session stopped"]))
                    continue
                self.assertEqual("no" == tr.attrs.get("class"), e["response"]["status"] >= 400)
                for field, cell in zip(names, cells, strict=True):
                    value = e["audit_row"][field]
                    self.assertEqual(cell, value[11:23] if field == "created_at" else value if isinstance(value, str) else json.dumps(value))

    def test_the_film_is_the_recording(self):
        """What live.js has: every exchange, for the visitor to send, and the first one it plays by itself: the first refusal,
        or the call of a person that came right before it. Of a loop it plays the last few that passed too."""
        reasons, told = {s["id"]: s["clause"] for s in build.SCENARIOS}, (self.dist / "llms.txt").read_text()
        for name, case in self.cases.items():
            record, film = self.records[name], json.loads(case.attrs["data-film"])
            exchanges, steps, counts = record["exchanges"], film["steps"], name == "budget"
            self.assertEqual(len(steps), len(exchanges))
            received, refused, spent = 0, 0, Decimal(0)
            for n, (step, e) in enumerate(zip(steps, exchanges), 1):
                passed, received = e["provider_received"] > received, e["provider_received"]
                spent += Decimal(str((e["audit_row"] or {}).get("cost_usd", 0)))
                kind = "control" if e["audit_row"] is None else "passed" if passed else "refused"
                refused += kind == "refused"
                with self.subTest(case=name, request=n):
                    self.assertEqual((step["n"], step["kind"], step["status"], step["got"]), (n, kind, e["response"]["status"], received))
                    self.assertEqual(step["no"], refused, "how many Oxy has refused so far")
                    if kind == "refused":  # the reason of this case, in the same words as in llms.txt
                        self.assertEqual(step["end"], "Refused: " + reasons[name])
                        self.assertIn("%s (%d)" % (reasons[name], step["status"]), told)
                    else:
                        self.assertEqual(step["end"], {"passed": "passed", "control": "you stopped the session"}[kind])
                    self.assertEqual(step["request"], self.name_of(name, n))
                    self.assertEqual(step["prompt"], e["request"]["body"]["messages"][-1]["content"] if e["request"]["body"] else "")
                    self.assertEqual(step["money"], "%s of %s spent" % (build.counted(spent), build.usd(record["budget_usd"])) if counts else "")
                    self.assertAlmostEqual(step["share"], float(spent / Decimal(record["budget_usd"])) if counts else 0)
            self.assertEqual(steps[0]["kind"], "passed", "the film begins with an empty stage and a request that passes")
            own = [s for s in steps if s["kind"] != "control"]
            self.assertEqual(film["tally"], "%d of %d refused" % (refused, len(own)))
            self.assertEqual(film["loop"], counts)
            self.assertEqual(len(film["acts"]), 3 if counts else len(steps), "a label for every press; for a loop: start it, pause it, go on")
            if not counts:
                tried = [s["prompt"] for s in own if s["kind"] == "refused"]
                self.assertEqual(len(set(tried)), len(tried), "each refused request is another example")
                self.assertGreaterEqual(len(own) - len(tried), 3, "enough passes to see that good work goes on")

    def test_the_kinds_of_secrets_are_those_of_the_audit_rows(self):
        """The case names each kind of secret that Oxy found, and shows how each begins and nothing of what is secret in it."""
        held = [e for e in self.records["secret"]["exchanges"] if e["response"]["status"] >= 400]
        said = self.cases["secret"].one("p", "intro").text
        for e in held:
            self.assertIn(build.SECRETS[e["audit_row"]["threat_type"]], said)
            self.assertRegex(e["request"]["body"]["messages"][-1]["content"], r" (ghp_|AKIA|AIza|xoxb)\[cut: …\]$")
        self.assertEqual([int(n) for n in re.findall(r"\d+", said)], [len(self.records["secret"]["exchanges"]), len(held)])

    def test_the_sums_in_the_text_are_those_of_the_recording(self):
        exchanges = self.records["budget"]["exchanges"]
        spent = sum(Decimal(str(e["audit_row"]["cost_usd"])) for e in exchanges)
        limit, (n, e) = Decimal(self.records["budget"]["budget_usd"]), self.refused("budget")
        figures, said = [exchanges[-1]["provider_received"], n, e["response"]["status"]], self.whole["budget"].one("p", "result").text
        figures += [spent - limit] if spent > limit else []
        self.assertEqual(re.findall(r"\d+(?:\.\d+)?", said), list(map(str, figures)))
        self.assertTrue(said.endswith("The project went %s over its budget." % build.usd(spent - limit) if spent > limit else "The project stayed within its budget."), said)
        self.assertEqual(re.findall(r"\d+(?:\.\d+)?", self.cases["budget"].one("p", "intro").text),
                         [str(len(exchanges)), str(limit), str(exchanges[0]["audit_row"]["cost_usd"])])

    def test_an_amount_that_counts_up_keeps_its_width(self):
        """Two digits after the point at least, and never fewer than were recorded: nothing is rounded."""
        self.assertEqual([build.counted(Decimal(x)) for x in ("0", "19", "1.9", "19.76", "0.0021", "20")], ["$0.00", "$19.00", "$1.90", "$19.76", "$0.0021", "$20.00"])

    def test_the_script_knows_no_figure_of_a_recording(self):
        script = (SITE / "src/live.js").read_text()
        found = [figure for figure in ("402", "451", "410", "$0", ' spent"', "Request ") if figure in script]
        self.assertEqual(found, [])

    def test_the_scene_has_room_for_the_requests_and_says_what_is_drawn(self):
        """The room is empty in the page: live.js fills it from the film. What the recording cut keeps its marker there: the script
        wraps it and never drops it. And the page says what of the scene is no recording: the knocking between two tries."""
        stage = self.root.one("div", "stage")
        self.assertEqual((stage.attrs["aria-hidden"], stage.one("div", "crowd").text), ("true", ""))
        self.assertIn('document.createElement("mark")', (SITE / "src/live.js").read_text())
        self.assertIn("A refused request keeps knocking at the ring: that is a drawing, and only recorded requests are counted.", self.root.one("p", "pace").text)

    def test_the_published_files_are_the_recordings(self):
        for name in ("budget.json", "secret.json", "killed.json", "dashboard.json", "dashboard-overview.png", "dashboard-requests.png"):
            self.assertEqual((self.dist / "recordings" / TAG / name).read_bytes(), (FOLDER / name).read_bytes())
        self.assertEqual((self.dist / "status.json").read_bytes(), STATUS.read_bytes())
        self.assertEqual({p.name for p in (self.dist / "stills" / TAG).iterdir()}, {p.name for p in (SITE / "stills" / TAG).glob("*.jpg")})

    def test_the_picture_of_a_link_is_published(self):
        meta = {n.attrs["property"]: n.attrs["content"] for n in self.root.all("meta") if "property" in n.attrs}
        self.assertTrue(meta["og:image"].startswith(build.ADDRESS))
        self.assertIn("/%s/" % TAG, meta["og:image"], "a new release has a new address for its picture, or an old copy of it goes on being shown")
        self.assertTrue((self.dist / meta["og:image"].removeprefix(build.ADDRESS)).is_file(), meta["og:image"])

    def test_the_logo_says_the_name_and_is_the_icon(self):
        brand = self.root.one("a", "brand")
        self.assertEqual(" ".join([i.attrs["alt"] for i in brand.all("img")] + [brand.text]).split(), ["Oxy"])
        icons = {n.attrs["rel"]: n.attrs["href"] for n in self.root.all("link") if "icon" in n.attrs["rel"]}
        self.assertEqual(icons, {"icon": brand.one("img").attrs["src"], "apple-touch-icon": "icon-180.png"})
        self.assertEqual((self.dist / "icon-180.png").read_bytes()[16:24], bytes([0, 0, 0, 180] * 2))

    def test_every_font_comes_with_its_licence(self):
        fonts = list((self.dist / "fonts").glob("*.woff2"))
        self.assertEqual(len(fonts), 2)
        for font in fonts:
            self.assertIn("SIL OPEN FONT LICENSE", (font.parent / (font.stem + "-LICENSE.txt")).read_text().upper())

    def test_the_page_says_it_is_a_recording_and_of_what(self):
        recorded = self.records[next(iter(self.cases))]["recorded"]  # the time is that of the first case; the cases were recorded seconds apart
        text = " ".join(self.root.one("p", "recorded").text.split())
        self.assertIn("This is a recording, not a live system.", text)
        self.assertIn(recorded["version"], text)
        self.assertIn(recorded["commit"][:7], text)
        self.assertIn(self.root.one("p", "recorded").one("time").attrs["datetime"], recorded["at"])
        first_screen = self.root.one("p", "note").text
        self.assertIn("A recording of release %s, made on %s. Not a live system." % (recorded["version"], build.day(recorded["at"])), first_screen)
        self.assertIn("No real model was asked", first_screen)

    def test_the_proofs_say_when_and_on_what_they_ran(self):
        """In plain sight, and not folded away: the day of the run, the stand-in, and that it was not the recorded release."""
        proofs, recorded = json.loads(STATUS.read_text())["proofs"], self.records["budget"]["recorded"]
        opening = next(s for s in self.root.all("section") if s.attrs.get("id") == "proofs").one("div", "opening")
        text = " ".join(opening.text.split())
        self.assertIn("a stand-in for the model provider counts what reaches it", text)
        self.assertEqual(next(opening.all("time")).attrs["datetime"], proofs["at"])
        self.assertFalse(recorded["commit"].startswith(proofs["commit"]))
        # "the latest run on the main branch": the release's own run, named in the next sentence, may be the later of the two
        self.assertRegex(text, r"The latest run on the main branch was on [^.]+ UTC, at commit %s\. " % proofs["commit"])
        self.assertEqual(build.measured_on(recorded["commit"][:7], recorded) % "T", "The latest run was on T, on the commit of release %s." % recorded["version"])
        self.assertEqual(build.measured_on(proofs["commit"], {**recorded, "tag": "v0.0.0"}) % "T",
                         "The latest run on the main branch was on T, at commit %s, not on release %s." % (proofs["commit"], recorded["version"]), "a release whose own run the page does not know")
        # the planted bugs beside the cases are those of the same run, so the line names the release as their owner only when the run was on its commit
        made = " ".join(self.root.one("p", "made").text.split())
        self.assertEqual(made, "Recorded with release %s. Tests on the main branch caught %d of %d planted bugs." % (recorded["version"], proofs["plants"]["caught"], proofs["plants"]["planted"]))
        self.assertEqual(build.tests_of(recorded["commit"][:7], recorded), "Its tests")
        # the release has a run of its own only where somebody has looked at it and noted it, and it is named only beside a run of another commit
        run = build.RELEASE_RUNS.get(TAG)
        self.assertEqual("%s/actions/runs/%s" % (build.REPO, run) in [a.attrs["href"] for a in opening.all("a")], run is not None)
        self.assertEqual("The code of release %s has a run of its own, and its proofs held." % recorded["version"] in text, run is not None)
        self.assertEqual(build.release_run(recorded["commit"][:7], recorded), "")
        self.assertEqual(build.release_run(proofs["commit"], {**recorded, "tag": "v0.0.0"}), "")
        old = opening.one("p", "stale")
        self.assertEqual((old.attrs["data-at"], old.attrs["data-days"]), (proofs["at"], str(build.STALE_RUN)))

    def test_a_run_is_called_old_once_it_is(self):
        now = datetime.now(timezone.utc)
        for hours, hidden in ((1, True), (47, True), (49, False)):
            at = (now - timedelta(hours=hours)).isoformat()
            self.assertEqual(" hidden>" in build.stale("p", at, 2, "old"), hidden, hours)

    def test_without_models_json_the_page_says_nothing_about_it(self):
        self.assertNotIn("models", {s.attrs.get("id") for s in self.root.all("section")})
        self.assertNotRegex(self.root.text, r"(?i)models\.json|real models")
        self.assertFalse((self.dist / "models.json").exists())

    def proven(self):
        """The rows of the proofs, each with the cell of its figure. Proofs that came to the same figure share that cell."""
        came, left = None, 0
        for row in self.root.all("tr"):
            if "data-proof" in row.attrs:
                own = list(row.all("td", "came"))
                self.assertEqual(len(own), int(left == 0), "a row without a figure, or with two")
                if own:
                    came, left = own[0], int(own[0].attrs["rowspan"])
                    self.assertEqual(own[0].attrs["aria-rowspan"], own[0].attrs["rowspan"])
                left -= 1
                yield row.attrs["data-proof"], row, came
        self.assertEqual(left, 0)

    def test_every_proof_is_from_status_json_and_links_to_its_run(self):
        proofs = json.loads(STATUS.read_text())["proofs"]
        rows = list(self.proven())
        self.assertEqual([key for key, _, _ in rows], [key for key, *_ in build.PROOFS])
        for (key, row, came), (_, _, figure, counts, _) in zip(rows, build.PROOFS, strict=True):
            self.assertEqual(row.one("a").attrs["href"], proofs["run_url"])
            self.assertEqual(came.text, "%s %s" % (figure.format(**proofs[key]), counts), key)  # its own figure, also in a shared cell
            measured = {str(v).replace(",", "") for v in proofs[key].values()}
            for number in re.findall(r"\d[\d,]*(?:\.\d+)?", row.one("th").text + " " + came.text):
                self.assertIn(number.replace(",", ""), measured, key)
        planted = self.root.one("p", "tested")
        self.assertEqual(planted.one("b").text, "%(caught)d of %(planted)d" % proofs["plants"])
        self.assertEqual(planted.one("a").attrs["href"], proofs["run_url"])

    def test_the_other_checks_of_the_run_are_from_status_json(self):
        """Under the table: a sentence for each of the checks a careful reader asks about first, and the days the proofs did not hold."""
        status = json.loads(STATUS.read_text())
        part = self.root.one("details", "also")
        items = list(part.all("li"))
        self.assertEqual([item.attrs["data-proof"] for item in items], [key for key, _ in build.ALSO])
        for item in items:
            measured = {str(v) for v in status["proofs"][item.attrs["data-proof"]].values()}
            numbers = re.findall(r"\d[\d,]*", item.text)
            self.assertTrue(numbers, item.text)
            for number in numbers:
                self.assertIn(number.replace(",", ""), measured, item.text)
        self.assertIn("All %d checks of that run passed. In the last %d days the proofs ran on %d days and held on %d of them." % (
            status["latest"]["checks_passed"], status["window_days"], status["days_with_runs"], status["green_days"]), part.one("p").text)
        self.assertEqual(part.one("a").attrs["href"], status["proofs"]["run_url"])
        self.assertLessEqual(len(build.PROOFS) + len(build.ALSO), status["latest"]["checks_passed"])
        self.assertFalse({key for key, _ in build.ALSO} & {key for key, *_ in build.PROOFS}, "a check is told once")

    def test_the_call_that_stops_a_session_is_there_word_for_word(self):
        """The page says that one call stops a session. Here it is, with its answer, where the session was stopped."""
        calls = {name: list(article.all("div", "call")) for name, article in self.whole.items()}
        self.assertEqual({name: len(found) for name, found in calls.items()}, {"budget": 0, "secret": 0, "killed": 1})
        e, call = next(x for x in self.records["killed"]["exchanges"] if x["audit_row"] is None), calls["killed"][0]
        first, *headers = call.one("pre", "sent").text.split("\n")
        self.assertEqual(first, "%s %s" % (e["request"]["method"], e["request"]["path"]))
        self.assertEqual(dict(h.split(": ", 1) for h in headers), e["request"]["headers"])
        self.assertEqual(call.one("p", "back").text, "HTTP %d" % e["response"]["status"])
        self.assertEqual(json.loads(call.one("pre", "back").text), e["response"]["body"])
        self.assertIn("X-Oxy-Session-Id", self.refused("killed")[1]["request"]["headers"], "the header the page names")
        self.assertIn("X-Oxy-Session-Id", call.text)

    def test_only_links_to_other_sites_open_a_new_tab(self):
        """The page stays open behind them, and a screen reader says what will happen. A link inside the page stays in its tab."""
        self.assertEqual([n.text for n in self.root.all() if n.attrs.get("id") == "new-tab"], ["Opens in a new tab"])
        new_tab = {"target": "_blank", "rel": "noopener", "aria-describedby": "new-tab"}
        links = self.root.all("a")
        outside = [a for a in links if a.attrs["href"].startswith("http") and not a.attrs["href"].startswith(build.ADDRESS)]
        self.assertTrue(outside)
        for a in links:
            self.assertEqual({k: a.attrs.get(k) for k in new_tab}, new_tab if a in outside else dict.fromkeys(new_tab), a.attrs["href"])

    def test_no_link_opens_a_letter(self):
        """Cloudflare hides e-mail addresses in the pages of oxy.dev. It rewrites every `mailto:` link, one without an address too, and
        the script that would put the link back is not allowed to run on this page: the link would be dead."""
        self.assertEqual([a.attrs["href"] for a in self.root.all("a") if a.attrs["href"].startswith("mailto:")], [])

    def test_the_commands_start_the_release_that_was_recorded(self):
        """main goes on after a release, so whoever copies the commands gets the code the page shows."""
        commands = self.root.one("pre", "commands").text.split("\n")
        self.assertEqual(commands, ["git clone %s.git" % build.REPO, "cd " + build.REPO.rsplit("/", 1)[1], "git checkout -q " + TAG, "docker compose up -d --build --wait"])

    def test_the_page_says_where_a_budget_ends(self):
        """The README of Oxy says that a reserve is an estimate and not a bound. The page says it where it explains the reserve, among the limits, and in llms.txt."""
        facts, limits = " ".join(self.root.one("dl", "facts").text.split()), " ".join(self.root.one("p", "limits").text.split())
        self.assertIn("The reserve is an estimate: a request that costs more than its reserve can take the project past its budget, and the next one is refused.", facts)
        for said in (limits, (self.dist / "llms.txt").read_text()):
            self.assertRegex(said, r"[Aa] request that costs more than Oxy reserved for it can take a project past its budget")

    def test_the_parts_stand_in_the_order_of_a_readers_questions(self):
        """What it is, what can go wrong, what was at stake, where it sits, the proofs, the regulators, the raw requests, who makes it, and at the end how to try it."""
        parts = [s.attrs["id"] for s in self.root.one("main").all("section") if "band" in s.attrs.get("class", "").split()]
        self.assertEqual(parts, ["risks", "dashboard", "fits", "proofs", "rules", "record", "makers", "try"])
        menu = [a.attrs["href"] for a in self.root.one("header").all("a")]
        self.assertEqual(menu, ["#demo", "#fits", "#proofs", "#record", "#makers", build.REPO, "#try"])
        self.assertEqual(next(h.text for h in self.root.all("h2") if h.attrs.get("id") == "try-title"), "Run Oxy yourself",
                         "the last part has the name of the links that lead to it")
        ways = [a.text for a in self.root.one("main").all("a") if a.attrs.get("href") == "#try"]
        self.assertEqual(ways.count("Run Oxy yourself"), 2, "after the cases and after the proofs")

    def test_no_figure_is_typed_into_the_template(self):
        text = Tree((SITE / "src/index.html").read_text()).root.one("body").text
        text = re.sub(r"Copyright \d{4}-\d{4} ", "", text.replace("Apache License 2.0", ""))  # the years are those of the NOTICE file
        text = re.sub(r"\(Article \d+(\(\d+\)\(\w\))?\)", "", text)  # the number of an article of a law is a reference, not a measurement
        self.assertEqual(re.findall(r"\d[\d.,]*", text), [])

    def test_nothing_shaped_like_a_key(self):
        for path in [*self.dist.rglob("*"), *(SITE / "recordings").rglob("*.json")]:
            if path.is_file() and path.suffix not in (".png", ".jpg", ".webp", ".woff2"):
                self.assertIsNone(build.KEY_SHAPES.search(path.read_text()), path.name)

    def test_every_cut_is_marked_and_listed(self):
        for name in self.cases:
            record = json.loads((FOLDER / (name + ".json")).read_text())
            listed = {(c["at"], c["marker"]) for c in record.pop("cut")}
            found = set()

            def walk(value, path):
                if isinstance(value, dict):
                    for k, v in value.items():
                        walk(v, path + [k])
                elif isinstance(value, list):
                    for i, v in enumerate(value):
                        walk(v, path + [i])
                elif isinstance(value, str):
                    found.update(("/" + "/".join(map(str, path)), m) for m in re.findall(r"\[cut: [^\]]+\]", value))

            walk(record, [])
            self.assertEqual(found, listed, name)
            for part in (self.whole[name], self.cases[name]):
                marked = [m.text for m in part.all("mark")]
                self.assertEqual(marked, re.findall(r"\[cut: [^\]]+\]", part.text))
            self.assertTrue(list(self.whole[name].all("mark")))

    def test_the_page_names_everything_that_is_cut_out(self):
        """One sentence names every kind of cut of the recording, with the size the marker gives. A marker that the page has
        no words for stops the build."""
        markers = {c["marker"] for record in self.records.values() for c in record["cut"]}
        said = " ".join(self.root.one("p", "recorded").text.split())
        self.assertIn("Cut out, each with a mark where it stood: ", said)
        self.assertIn("No other value is changed.", said)
        for marker in markers:
            for pattern, words in build.CUTS:
                found = re.fullmatch(r"\[cut: %s\]" % pattern, marker)
                if found:
                    self.assertIn(words.format(*found.groups()), said, marker)
                    break
            else:
                self.fail("no words for %s" % marker)
        self.assertEqual(sum(words.split(" (")[0] in said for _, words in build.CUTS), len(markers), "the sentence names a cut that the recording does not have")

    def test_nothing_inline_and_nothing_from_elsewhere(self):
        scripts = list(self.root.all("script"))
        self.assertEqual([(s.attrs["src"], s.text) for s in scripts if "type" not in s.attrs], [("live.js", ""), ("page.js", "")])  # the first screen is not kept waiting for the rest
        self.assertEqual([s.attrs["type"] for s in scripts if "type" in s.attrs], ["application/ld+json"])  # data for search engines, which no browser runs
        for node in self.root.all():
            self.assertNotEqual(node.tag, "style")
            self.assertFalse([a for a in node.attrs if a == "style" or a.startswith("on")], node.tag)
            for a in ("src", "srcset"):
                self.assertNotIn("//", node.attrs.get(a, ""))
            if node.tag == "link" and node.attrs["rel"] != "canonical":
                self.assertNotIn("//", node.attrs["href"])
        css = (self.dist / "style.css").read_text()
        self.assertNotIn("@import", css)
        for address in re.findall(r"url\(\"?([^\")]*)", css):
            self.assertTrue((self.dist / address).is_file(), address)
        for script in ("page.js", "live.js"):
            self.assertNotRegex((self.dist / script).read_text(), r"https?:|\bimport\b|fetch\(|XMLHttpRequest|innerHTML|\beval\b")

    def test_the_data_for_search_engines_says_what_the_page_says(self):
        """The site and its name, the code, and the two makers: nothing in it that the page itself does not say or link to."""
        graph = json.loads(next(s.text for s in self.root.all("script") if "type" in s.attrs))["@graph"]
        of = {kind: [node for node in graph if node["@type"] == kind] for kind in ("WebSite", "SoftwareSourceCode", "Person")}
        self.assertEqual(sum(map(len, of.values())), len(graph))
        (site,), (code,), people = of["WebSite"], of["SoftwareSourceCode"], of["Person"]
        self.assertEqual((site["name"], site["url"]), ("Oxy", build.ADDRESS))
        self.assertEqual((code["name"], code["url"], code["codeRepository"]), ("Oxy", build.ADDRESS, build.REPO))
        self.assertEqual(code["version"], self.records["budget"]["recorded"]["version"])
        meta = {n.attrs.get("name") or n.attrs.get("property"): n.attrs["content"] for n in self.root.all("meta") if "content" in n.attrs}
        self.assertEqual(code["description"], meta["description"])
        self.assertEqual(code["image"], meta["og:image"])
        self.assertEqual([person["name"] for person in people], list(self.MAKERS))
        self.assertEqual([ref["@id"] for ref in code["author"]], [person["@id"] for person in people])
        self.assertEqual(code["maintainer"], code["author"])
        links = {a.attrs["href"] for a in self.root.all("a")}
        for person in people:
            self.assertTrue({person["url"], *person["sameAs"]} <= links, person["name"])
            self.assertTrue(person["@id"].startswith(person["url"]), "the name the person has in the data of their own site")
        # a price or a rating would ask a search engine for stars that Oxy has no reviews for
        self.assertNotRegex(json.dumps(graph), r"(?i)offers|price|rating|review")

    def test_the_head_says_what_oxy_is(self):
        """What a search engine and a shared link show: the kind of thing Oxy is, in the words people search for, and short enough to be shown whole."""
        meta = {n.attrs.get("name") or n.attrs.get("property"): n.attrs["content"] for n in self.root.all("meta") if "content" in n.attrs}
        title = self.root.one("title").text
        self.assertEqual((title, meta["og:title"], meta["og:site_name"]), (build.TITLE, build.TITLE, "Oxy"))
        self.assertLessEqual(len(title), 60)
        self.assertLessEqual(len(meta["description"]), 160)
        self.assertLessEqual(len(meta["og:description"]), 160)
        for words in ("open-source", "self-hosted", "LLM gateway", "AI agent"):
            self.assertIn(words, title + " " + meta["description"])
        body = " ".join(self.root.one("main").text.split())
        for words in ("LLM gateway", "self-hosted", "OpenAI-compatible", "kill switch", "audit log", "Apache License"):
            self.assertIn(words, body + self.root.one("footer").text, "the page itself says it too, and not only its head")
        self.assertEqual(meta["robots"], "max-image-preview:large")

    def test_one_short_line_stands_under_the_headline(self):
        """What Oxy is and what it blocks, and then the scene (his word of 1 January 2027: shorten it). The reasons of a refusal are in the scene."""
        line = self.root.one("p", "lede").text
        self.assertLessEqual(len(line), 75)
        self.assertEqual(line.count("."), 1, "one sentence")
        for words in ("open-source", "LLM gateway", "secrets", "overspending"):
            self.assertIn(words, line)

    def test_the_page_calls_a_thing_by_one_name(self):
        text = " ".join(self.root.text.split())
        for other in ("request log", "valid key"):
            self.assertNotIn(other, text)

    def test_the_files_for_crawlers_and_assistants(self):
        proofs = json.loads(STATUS.read_text())["proofs"]
        self.assertEqual((self.dist / "sitemap.xml").read_text().count("<url>"), 1)
        newest = max(proofs["at"][:10], self.records["budget"]["recorded"]["at"][:10])
        self.assertIn("<loc>%s</loc><lastmod>%s</lastmod>" % (build.ADDRESS, newest), (self.dist / "sitemap.xml").read_text())
        self.assertIn("<lastmod>2027-01-02</lastmod>", build.sitemap("2026-12-31T23:00:00Z", "2027-01-02T01:00:00Z"))
        self.assertIn("Sitemap: %ssitemap.xml" % build.ADDRESS, (self.dist / "robots.txt").read_text())
        told = (self.dist / "llms.txt").read_text()
        self.assertTrue(told.startswith("# Oxy\n\n> %s\n" % build.ABOUT))
        self.assertIn(self.records["budget"]["recorded"]["version"], told)
        makers = tuple(m["url"] for m in build.MAKERS)
        for address in re.findall(r"\]\(([^)]+)\)", told):
            self.assertTrue(address.startswith((build.ADDRESS, build.REPO, "https://codespaces.new/heyvaldemar/oxy-llm-gateway")) or address in makers, address)
        self.assertIn("Two people build and maintain it, with an equal share: %s." % " and ".join("[%s](%s)" % pair for pair in zip(self.MAKERS, makers, strict=True)), told)
        for words in ("OpenAI, Anthropic, Gemini, or any OpenAI-compatible endpoint", "an AI gateway or an LLM proxy", "a reference implementation",
                      "the prompt holds a secret (451), the budget is spent (402), or you have stopped the session (410)",
                      "```\ngit clone %s.git\ncd oxy-llm-gateway\ngit checkout -q %s\ndocker compose up -d --build --wait\n```" % (build.REPO, TAG)):
            self.assertIn(words, told)
        for word in ("free", "best", "fastest", "leading", "production"):
            self.assertNotRegex(told, r"(?i)\b%s\b" % word)

    def test_raw_records_stay_out_of_a_search_snippet(self):
        """A search engine quotes sentences, not a JSON body or the rows of a log."""
        kept_out = [n for n in self.root.all() if "data-nosnippet" in n.attrs]
        self.assertEqual(sorted(n.attrs["class"] for n in kept_out), ["list"] + ["pane"] * len(self.cases))

    def test_the_heading_of_a_recorded_case_stands_before_its_details(self):
        """Inside a summary a heading is lost to some screen readers, so it stands before it, and the article is named after it."""
        for name, article in self.whole.items():
            heading, summary = article.one("h3"), next(article.all("summary"))
            self.assertEqual(article.attrs["aria-labelledby"], heading.attrs["id"])
            self.assertEqual(heading.text, "%s: %s" % (article.one("b", "number").text, summary.one("span", "head").text.split(" ", 1)[1]))

    def test_the_ring_of_the_proofs_has_a_pearl_for_every_planted_bug(self):
        """A pearl, a petal and its edge for each, in one order, so that page.js can move the three together. Those that the
        proofs missed are hollow. For the count of today and for larger ones."""
        planted = json.loads(STATUS.read_text())["proofs"]["plants"]
        ring = self.root.one("svg", "barbs")
        pearls = list(ring.one("g", "pearls").all("circle"))
        self.assertEqual((len(pearls), sum(p.attrs.get("class") != "missed" for p in pearls)), (planted["planted"], planted["caught"]))
        self.assertEqual(build.barbs_svg(10, 7).count('class="missed"'), 3)
        for count in sorted({planted["planted"], 69, 120}):
            drawn = Tree(build.barbs_svg(count, count - 1)).root.one("svg", "barbs")
            petals, edges, pearls = (list(drawn.one("g", name).all(tag)) for name, tag in (("petals", "path"), ("edges", "path"), ("pearls", "circle")))
            self.assertEqual((len(petals), len(edges), len(pearls)), (count, count, count))
            for petal, edge, pearl in zip(petals, edges, pearls):
                self.assertTrue(petal.attrs["d"].startswith(edge.attrs["d"] + "C") and petal.attrs["d"].endswith("Z"), "an edge is that of its petal")
                x, y = float(pearl.attrs["cx"]) - 100, float(pearl.attrs["cy"]) - 100
                tip = [float(n) - 100 for n in edge.attrs["d"].split("C")[1].split()[-2:]]
                self.assertLess(math.hypot(x, y) + float(pearl.attrs["r"]), 100, "inside the ring's own square, however far it is moved round")
                self.assertLess(abs(math.degrees(math.atan2(x * tip[1] - y * tip[0], x * tip[0] + y * tip[1]))), 1, "a pearl stands at the tip of its petal")
                if "fill" in pearl.attrs:
                    self.assertEqual(pearl.attrs["fill"], petal.attrs["fill"])
            # thin enough for the colours under it, and as deep together as with any other count
            self.assertAlmostEqual((1 - float(drawn.one("g", "petals").attrs["fill-opacity"])) ** (52 * count / 360), 0.08, delta=0.005)

    def test_the_colours_of_the_ring_and_of_the_portraits_have_no_seam(self):
        """The same colours in build.py and in the style sheet, and round a ring none of them stands beside one that is far from it."""
        css = (self.dist / "style.css").read_text()
        ribbon = re.search(r"--ribbon: ([^;]+);", css).group(1)
        self.assertEqual(ribbon, ", ".join("#%s%s" % (colour, "" if at in (0, 1) else " %d%%" % round(at * 100)) for at, colour in build.RIBBON))
        self.assertEqual(build.RIBBON[0][1], build.RIBBON[-1][1])
        for rule in (r"\.face::before, \.face::after", r"\.count::before"):
            self.assertRegex(css, rule + r" \{[^}]*conic-gradient\([^}]*var\(--ribbon\)\)")
        pearls = re.findall(r'<circle [^>]*r="1\.9" fill="#([0-9a-f]{6})"', build.barbs_svg(58, 58))
        tints = [[int(tint[i:i + 2], 16) for i in (0, 2, 4)] for tint in pearls]
        self.assertEqual(len(tints), 58)
        self.assertLess(max(math.dist(a, b) for a, b in zip(tints, tints[1:] + tints[:1])), 50, "two neighbours are close, also where the ring closes")

    def test_a_picture_of_the_dashboard_opens_without_the_script_too(self):
        links = [a for a in self.root.all("a") if a.attrs.get("class") == "shot"]
        self.assertEqual([a.attrs["href"] for a in links], ["recordings/%s/dashboard-%s.png" % (TAG, name) for name in ("overview", "requests")])
        pictures = json.loads((FOLDER / "dashboard.json").read_text())["pictures"]
        for a in links:
            self.assertGreater(len(a.attrs["data-alt"]), 40, "the viewer has words for who cannot see the picture")
            size = pictures[a.attrs["id"].removeprefix("shot-")]
            self.assertEqual((a.attrs["data-width"], a.attrs["data-height"]), (str(size["width"]), str(size["height"])))
        self.assertEqual([b.attrs["data-shot"] for b in self.root.all("button") if "data-shot" in b.attrs], [a.attrs["id"] for a in links])

    def test_the_single_requests_are_those_of_the_recording(self):
        """Folded away under the table: every request in its order, with the answer it got, its tokens and its cost."""
        d = json.loads((FOLDER / "dashboard.json").read_text())
        made = [s for s in d["sent"] if s["name"] != "kill"]
        listed = self.root.one("div", "list")
        self.assertEqual(listed.parent.one("summary").text, "All %d requests, one by one" % len(made))
        rows = [[cell.text for cell in row.children] for row in listed.one("tbody").all("tr")]
        self.assertEqual(rows, [[str(n), build.ANSWERS[s["status"]][0].capitalize(), "%s, HTTP %d" % ("Passed" if s["status"] == 200 else "Blocked", s["status"]),
                                 "%s for %s tokens" % (build.usd(s["cost_usd"]), build.number(s["tokens"])) if s["status"] == 200 else "$0"] for n, s in enumerate(made, 1)])
        self.assertLessEqual(sum(Decimal(str(s["cost_usd"])) for s in made), Decimal(d["budget_usd"]))

    def test_the_table_says_what_oxy_is_for(self):
        """What Oxy is for, in one look: a row for what passed, and one for each thing Oxy blocks with the loss it kept away, each
        with its count in the recording. In the order of the cases at the top of the page. Below them a mark for each request."""
        d, board = json.loads((FOLDER / "dashboard.json").read_text()), self.root.one("div", "board")
        sent = [s["status"] for s in d["sent"] if s["name"] != "kill"]
        rows = list(board.one("table", "ledger").one("tbody").all("tr"))
        self.assertEqual([int(r.attrs["data-kind"]) for r in rows], [status for status in build.ANSWERS if status in sent])
        self.assertEqual([int(r.attrs["data-kind"]) for r in rows], [200, *(self.refused(name)[1]["response"]["status"] for name in self.cases)])
        for row in rows:
            status = int(row.attrs["data-kind"])
            _, tried, stake = build.ANSWERS[status]
            came, means = row.one("td", "came"), row.one("td", "means")
            self.assertEqual(row.one("th").text, tried)
            self.assertEqual((came.text, came.one("b").attrs["data-count"]), ("%d %s" % (sent.count(status), "passed" if status == 200 else "blocked"), str(status)))
            if stake:
                self.assertEqual(means.text, "%s %s" % stake)
        spent = sum(Decimal(str(s["cost_usd"])) for s in d["sent"] if s["name"] != "kill")
        self.assertEqual(rows[0].one("td", "means").one("b").text, "Your budget: %s of %s spent." % (build.counted(spent), build.usd(d["budget_usd"])))
        self.assertEqual({s["cost_usd"] for s in d["sent"] if s["status"] >= 400}, {0}, "what was blocked cost nothing, as the first row says")
        trail = board.one("div", "trail")
        self.assertEqual([int(mark.attrs["data-kind"]) for mark in trail.one("ol", "marks").all("li")], sent)
        self.assertIn("The audit log keeps all %d, the blocked ones too, in the order they came." % len(sent), trail.text)
        self.assertEqual(list(board.all("button")), [], "it counts up once in under five seconds, so it needs no button that stops it")

    def test_the_dashboard_says_that_it_is_drawn_from_a_recording(self):
        part = next(s for s in self.root.all("section") if s.attrs.get("id") == "dashboard")
        text = " ".join(part.text.split())
        self.assertIn("The page draws the table from a recording.", text)
        made = json.loads((FOLDER / "dashboard.json").read_text())["recorded"]
        self.assertEqual(part.one("p", "played").text, "A recording of release %s, made on %s" % (made["version"], build.day(made["at"])), "it stands on the dashboard itself")
        self.assertIn("A stand-in for the model provider gave the answers.", text)
        self.assertIn("For each request the recording holds the answer, the tokens and the cost.", text)
        # how it is made may fold away. That it is a recording, and whose figure the breach is, may not
        folded = " ".join(part.one("details", "deeper").text.split())
        for words in ("One run of an AI through Oxy, drawn from a recording", "and not a figure of Oxy."):
            self.assertIn(words, text)
            self.assertNotIn(words, folded)

    def test_the_figure_from_outside_names_its_source(self):
        """The cost of a breach is the one figure that Oxy did not measure. It stands on the page only beside its source."""
        cost, when, source = build.BREACH
        part = next(s for s in self.root.all("section") if s.attrs.get("id") == "dashboard")
        text = " ".join(part.text.split())
        self.assertEqual({a.attrs["href"]: a.text for a in part.all("a")}.get(source), "IBM’s report of " + when)
        self.assertIn("The %s is the global average in IBM’s report of %s, and not a figure of Oxy." % (cost, when), text)
        self.assertEqual((cost, when, source.split("/")[3][:10]), ("$4.99 million", "July 2026", "2026-07-29"), "a new report changes all three")
        self.assertEqual(self.root.text.count("million"), text.count("million"), "and nowhere else on the page")

    def test_local_links_lead_somewhere(self):
        ids = {n.attrs["id"] for n in self.root.all() if "id" in n.attrs}
        for node in self.root.all():
            for a in ("href", "src"):
                to = node.attrs.get(a, "")
                if to.startswith("#"):
                    self.assertIn(to[1:], ids)
                elif to and "//" not in to:
                    self.assertTrue((self.dist / to).is_file(), to)

    def test_the_headers_allow_nothing_inline(self):
        headers = (self.dist / "_headers").read_text()
        self.assertIn("default-src 'none'", headers)
        self.assertIn("font-src 'self'", headers)
        self.assertNotIn("unsafe", headers)
        paths = [line for line in headers.splitlines() if line and not line.startswith(" ")]
        pages_dev = ["https://:project.pages.dev/*", "https://:version.:project.pages.dev/*"]
        self.assertEqual(paths, ["/*", *pages_dev, "/fonts/*", "/makers/*", "/recordings/*"])  # tests/browser.py sends what stands under the first one
        for block in headers.split("\n\n"):  # only Cloudflare's own addresses stay out of search engines, oxy.dev does not
            self.assertEqual("X-Robots-Tag: noindex" in block, block.splitlines()[0] in pages_dev, block)
            # a file kept for a year must never change under its name. The page, its style and its scripts are asked for again
            # on every visit, so they always fit each other
            self.assertEqual("immutable" in block, block.splitlines()[0] == "/fonts/*", block)
            self.assertEqual("Cache-Control" in block, block.splitlines()[0] in ("/fonts/*", "/makers/*", "/recordings/*"), block)

    def test_words_that_do_not_belong_here(self):
        text = self.root.text + " ".join(n.attrs.get("content", "") + n.attrs.get("alt", "") for n in self.root.all())
        for titles in self.root.all("p", "titles"):
            text = text.replace(titles.text, "")  # the titles of the two makers have a check of their own, below
        for word in ("free", "best", "fastest", "leading", "revolutionary", "enterprise-grade", "blazing", "seamless", "trusted by", "Captain"):
            self.assertNotRegex(text, r"(?i)\b%s\b" % word)

    # in the order of the page: first the side that refuses, which is what the page is about, then the side that is seen and touched
    MAKERS = {"Vladimir Mikhalev": "Docker Captain, CNCF Ambassador, AWS Community Builder, IBM Champion",
              "Tatiana Mikhaleva": "Docker Captain, CNCF Ambassador, AWS Community Builder, IBM Champion"}

    def test_a_risk_shows_the_figure_of_its_proof(self):
        rows = {key: came.one("b").text for key, _, came in self.proven()}
        tiles = [(tile.attrs["data-proof"], tile.one("b").text) for tile in self.root.one("ul", "risks").all("li")]
        self.assertEqual([key for key, _ in tiles], [key for key, *_ in build.RISKS])
        for key, figure in tiles:
            self.assertEqual(figure, rows[key], key)
        proofs = json.loads(STATUS.read_text())["proofs"]
        for tile in self.root.one("ul", "risks").all("li"):
            measured = {str(v) for v in proofs[tile.attrs["data-proof"]].values()}
            for number in re.findall(r"\d[\d,]*(?:\.\d+)?", tile.text):
                self.assertIn(number.replace(",", ""), measured, tile.text)

    def test_a_stop_is_a_stop_of_the_session(self):
        """The same key passes in a request without the session: only a revoked key cuts an agent off."""
        tile = next(t for t in self.root.one("ul", "risks").all("li") if t.attrs["data-proof"] == "kill")
        self.assertEqual([p.text for p in tile.one("div").all("p")][:2], [
            "The kill switch stops the agent’s session with one call, and every later request in that session is refused.",
            "The stop is for a session, not for the API key: the key keeps working, also for requests that name no session. To cut the agent off completely, revoke its key: the next request with it is refused."])
        self.assertEqual({a.text: a.attrs["href"] for a in tile.all("a")}["revoke its key"], "#proof-revoke")
        said = " ".join((self.root.text + " ".join(n.attrs.get(a, "") for n in self.root.all() for a in ("content", "alt", "aria-label", "data-says", "data-first"))).split())
        self.assertNotRegex(said, r"\b[Ss]top(s|ped)? (the|an|your|this) agent\b(?!(’s)? session)")  # "An agent" begins the next sentence

    def test_each_risk_says_where_its_answer_ends(self):
        """A tile has two paragraphs: what Oxy does, and the limit of it. The kinds of secrets are those the recorded refusal names."""
        ends = {t.attrs["data-proof"]: [p.text for p in t.one("div").all("p")] for t in self.root.one("ul", "risks").all("li")}
        self.assertEqual({key: len(parts) for key, parts in ends.items()}, {"dlp": 2, "budget": 2, "kill": 2, "audit": 2})
        for key, words in (("dlp", "a heuristic, not a guarantee"), ("dlp", "An email address alone is not blocked."), ("budget", "The reserve for a request is an estimate"),
                           ("kill", "not for the API key"), ("audit", "no prompt or answer text")):
            self.assertIn(words, ends[key][1])
        kinds = "API keys, tokens, private keys and card numbers"
        self.assertIn(kinds, ends["dlp"][1])
        self.assertIn(kinds, self.records["secret"]["exchanges"][-1]["response"]["body"]["error"]["hint"], "the kinds on the tile are those in the recorded answer")

    def test_the_recorded_cases_are_folded_and_one_opens_at_a_time(self):
        """The browser closes one when another opens: the three share a name. Each case on the first screen leads to its own."""
        cases = [next(a.all("details", "raw")) for a in self.whole.values()]
        self.assertEqual([d.attrs["name"] for d in cases], ["record"] * len(cases))
        self.assertEqual(["open" in d.attrs for d in cases], [False, False, False])
        for name, case in self.cases.items():
            self.assertEqual([a.attrs["href"] for a in case.all("a")], ["#%s-record" % name])
            self.assertEqual(self.whole[name].attrs["id"], name + "-record")

    def test_what_only_an_engineer_needs_is_folded_away(self):
        """A reader in a hurry sees a heading, a sentence and one thing to look at in each part. The rest is one click away."""
        folded = [d for d in self.root.all("details") if "deeper" in d.attrs.get("class", "").split()]
        self.assertGreaterEqual(len(folded), 6)
        self.assertEqual([d.one("summary").text for d in folded if "open" in d.attrs], [])

    def test_the_makers_have_the_names_and_titles_of_the_readme(self):
        part = next(s for s in self.root.all("section") if s.attrs.get("id") == "makers")
        cards = [(card.one("h3").text, ", ".join(a.text for a in card.one("p", "titles").all("a"))) for card in part.one("ul", "makers").all("li")]
        self.assertEqual(cards, list(self.MAKERS.items()))
        # each address stands on that person's own site, in the README of the GitHub profile, or in the README of Oxy
        self.assertEqual([a.attrs["href"] for a in part.one("ul", "makers").all("a")], [
            "https://www.docker.com/contributors/vladimir-mikhalev/", "https://www.cncf.io/people/ambassadors/?p=vladimir-mikhalev",
            "https://builder.aws.com/community/@heyvaldemar", "https://www.credly.com/badges/c0b85821-c9f1-4446-a9af-6d43f67b893f", "#proofs", "https://github.com/heyvaldemar/kubernetes-air-gapped-ai-agent",
            "https://www.cncf.io/blog/2026/12/14/prompt-injection-evals-six-models-one-boundary-nothing-left-the-company/", "https://heyvaldemar.com/vladimir-mikhalev/", "https://github.com/heyvaldemar", build.REPO + "/commits?author=heyvaldemar",
            "https://www.docker.com/contributors/tatiana-mikhaleva/", "https://www.cncf.io/people/ambassadors/?p=tatiana-mikhaleva",
            "https://builder.aws.com/community/@devopspink", "https://www.credly.com/badges/9ac32634-feaa-4094-aa64-a3a0678d6bb0/",
            "#dashboard", build.REPO + "/tree/main/docs", build.REPO + "/pull/52", build.REPO + "/tree/main/docs/workshop", "https://devops.pink/tatiana-mikhaleva/", "https://www.youtube.com/@devopspink",
            build.REPO + "/commits?author=DevOpsPink"])
        # what each of them did is said as their own pages and pull requests say it: he wrote the post and says what the models did,
        # and her pull request 52 names the fault it fixed (his words of 31 December 2026 and 1 January 2027 for these two sentences)
        told = " ".join(part.text.split())
        self.assertIn("In one such test, which he described on the CNCF blog, most models followed a hidden instruction at least once, and no data left the boundary.", told)
        self.assertIn("She also fixed a fault where two organizations’ Gemini requests could leave with each other’s key, and wrote the proof that catches it.", told)
        self.assertEqual({a.text: a.attrs["href"] for a in part.one("ul", "makers").all("a")}["fixed a fault"], build.REPO + "/pull/52")
        # both stand alike: the same titles, a portrait with a name, and the same three kinds of link at the end
        cards = list(part.one("ul", "makers").all("li"))
        # in a screen reader's list of the links each title says whose it is, and begins with the words that are in sight (WCAG 2.5.3)
        for card in cards:
            self.assertEqual([a.attrs["aria-label"] for a in card.one("p", "titles").all("a")], ["%s: %s" % (a.text, card.one("h3").text) for a in card.one("p", "titles").all("a")])
        names = [a.attrs.get("aria-label", a.text) for a in self.root.all("a") if a.attrs.get("href", "").startswith("http")]
        self.assertEqual(names.count("GitHub"), 1, "the one in the menu is the repository, and his own page says that it is his")
        self.assertEqual([len(list(card.one("p", "more").all("a"))) for card in cards], [3, 3])
        self.assertEqual([card.one("img").attrs["alt"] for card in cards], ["Portrait of " + name for name in self.MAKERS])
        for word in ("founder", "company", "consulting", "hire", "CEO", "CTO", "engineer at", "followers"):
            self.assertNotRegex(part.text, r"(?i)\b%s\b" % word)
        self.assertIn("Copyright 2025-2026 Tatiana Mikhaleva and Vladimir Mikhalev.", self.root.one("footer").text)
        readme, notice = SITE.parent / "README.md", SITE.parent / "NOTICE"
        if not readme.is_file():
            self.skipTest("not inside the repository")
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", readme.read_text()).replace("*", "")
        for name, titles in self.MAKERS.items():
            self.assertIn("%s (%s)" % (name, titles), plain)
        self.assertIn("Copyright 2025-2026 Tatiana Mikhaleva and Vladimir Mikhalev", notice.read_text())

    def test_headings_go_down_one_level_at_a_time(self):
        levels = [int(n.tag[1]) for n in self.root.all() if re.fullmatch(r"h[1-6]", n.tag)]
        self.assertEqual(levels.count(1), 1)
        self.assertTrue(all(b - a <= 1 for a, b in zip([0] + levels, levels)))

    def test_pictures_have_words_and_sizes(self):
        for img in self.root.all("img"):
            self.assertTrue({"alt", "width", "height"} <= set(img.attrs), img.attrs)


class Requests(unittest.TestCase):
    def test_the_recorder_sends_the_requests_of_the_readme(self):
        readme = SITE.parent / "README.md"
        if not readme.is_file():
            self.skipTest("not inside the repository")
        block = re.search(r"codespace-requests:start -->(.*?)<!-- codespace-requests:end", readme.read_text(), re.S).group(1)
        # an apostrophe inside the single quotes of the shell is written '\''
        sent = [json.loads(re.sub(r"""ghp_'"\$\(openssl rand -hex 18\)"'""", "ghp_[cut: …]", body).replace("'\\''", "'"))
                for body in re.findall(r"-d '(\{.*\})'\n", block)]
        recorded = {n: json.loads((FOLDER / (n + ".json")).read_text())["exchanges"] for n in ("secret", "killed")}
        # the recording has more of an agent's work than the README: those of the README are among its requests, in their order
        bodies = iter([e["request"]["body"] for name in ("secret", "killed") for e in recorded[name]])
        self.assertTrue(sent and all(body in bodies for body in sent), sent)
        self.assertIn("/v1/agent-sessions/$OXY_SESSION_ID/kill", block)
        kills = [e["request"]["path"] for e in recorded["killed"] if e["audit_row"] is None]
        self.assertEqual(len(kills), 1)
        self.assertRegex(kills[0], r"^/v1/agent-sessions/[0-9a-f-]{36}/kill$")

    def test_recorder_and_build_look_for_the_same_keys(self):
        source = (SITE / "recorder/record.py").read_text()
        shapes = "".join(re.findall(r'r"([^"]*)"', re.search(r"KEY_SHAPES = re\.compile\((.*?)\)\n\n", source, re.S).group(1)))
        self.assertEqual(shapes, build.KEY_SHAPES.pattern)


class Build(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def stops(self, says, *args):
        done = run("--out", self.dir / "dist", *args)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(says, done.stderr)
        self.assertFalse((self.dir / "dist").exists())


class Stops(Build):
    """The build has to break, and leave no page, when a source is bad."""

    def test_without_status_json(self):
        self.stops("status.json cannot be read", "--status", self.dir / "status.json")

    def test_without_any_one_field_of_status_json(self):
        full = json.loads(STATUS.read_text())
        used = ["all_hold", "run_url", "run_id", "at", "commit", "plants.planted", "plants.caught"]
        for key, *texts in build.PROOFS:
            used += ["%s.%s" % (key, name) for name in re.findall(r"\{(\w+)", " ".join(texts))]
        self.assertGreater(len(used), 20)
        for path in used:
            status = copy.deepcopy(full)
            *way, last = ["proofs", *path.split(".")]
            tree = status
            for step in way:
                tree = tree[step]
            del tree[last]
            source = self.dir / "status.json"
            source.write_text(json.dumps(status))
            with self.subTest(field=path), self.assertRaisesRegex(build.Stop, "no field 'proofs.%s'" % re.escape(path)):
                build.page(SITE / "recordings", TAG, source)
        self.stops("status.json has no field 'proofs.", "--status", source)

    def test_when_a_proof_does_not_hold(self):
        for path in ("all_hold", "budget.holds"):
            status = json.loads(STATUS.read_text())
            *way, last = path.split(".")
            tree = status["proofs"]
            for step in way:
                tree = tree[step]
            tree[last] = False
            (self.dir / "status.json").write_text(json.dumps(status))
            self.stops("hold", "--status", self.dir / "status.json")

    def test_when_the_run_is_not_the_one_the_page_speaks_of(self):
        """The count of checks belongs to the run of the proofs, and the commit is one."""
        source = self.dir / "status.json"
        for path, value, says in (("latest.url", build.REPO + "/actions/runs/1", "not the run that its proofs come from"), ("latest.checks_passed", 0, "not what the page says"),
                                  ("latest.checks_failed", 1, "not what the page says"), ("proofs.commit", "", "not a commit"), ("proofs.commit", "main", "not a commit"),
                                  ("proofs.at", "2026-12-30T01:00:22", "by which clock"), ("proofs.at", "yesterday", "is not a time")):
            status = json.loads(STATUS.read_text())
            part, name = path.split(".")
            status[part][name] = value
            source.write_text(json.dumps(status))
            with self.subTest(field=path, value=value), self.assertRaisesRegex(build.Stop, says):
                build.page(SITE / "recordings", TAG, source)
        self.stops("is not a time", "--status", source)

    def test_every_time_on_the_page_is_utc(self):
        status = json.loads(STATUS.read_text())
        status["proofs"]["at"] = "2026-12-30T01:30:00+02:00"
        (self.dir / "status.json").write_text(json.dumps(status))
        self.assertIn(">29 December 2026, 23:30 UTC</time>", build.page(SITE / "recordings", TAG, self.dir / "status.json")[0])

    def test_when_the_recordings_were_not_made_on_the_same_code(self):
        for number, (which, field, value) in enumerate((("budget", "commit", "0" * 40), ("dashboard", "commit", "0" * 40), ("killed", "version", "9.9.9"))):
            def other(name, record):
                if name == which:
                    record["recorded"][field] = value
            folder = self.recordings("v1.1.%d" % (90 + number), other)
            with self.subTest(which=which, field=field), self.assertRaisesRegex(build.Stop, "not all made on the same"):
                build.page(folder.parent, folder.name, STATUS, draft=True)

    def test_the_types_of_secrets_are_named_once_the_run_names_them(self):
        """status.json of 30 December does not name them, and the page does not either. A run that does gets them onto the page, and a list that is not the counted one stops the build."""
        status = json.loads(STATUS.read_text())
        self.assertNotIn("secret_type_names", status["proofs"]["dlp"])
        self.assertNotIn("as Oxy names them", build.page(SITE / "recordings", TAG, STATUS)[0])
        kinds = ["kind_%s" % letter for letter in "abcdefghijklmnopqrstuvwxyz"[:status["proofs"]["dlp"]["secret_types"]]]
        source = self.dir / "status.json"
        for names, stops in ((kinds, False), (kinds[:-1], True), (kinds[:-1] + ["Not plain!"], True), ("a string", True)):
            status["proofs"]["dlp"]["secret_type_names"] = names
            source.write_text(json.dumps(status))
            if stops:
                with self.assertRaisesRegex(build.Stop, "types of secrets"):
                    build.page(SITE / "recordings", TAG, source)
            else:
                self.assertIn("The types, as Oxy names them: %s." % ", ".join(kinds), build.page(SITE / "recordings", TAG, source)[0])

    def recordings(self, tag, change=lambda name, record: None):
        folder = self.dir / "recordings" / tag
        folder.mkdir(parents=True)
        for path in FOLDER.iterdir():
            if path.suffix == ".json":
                record = json.loads(path.read_text())
                record["recorded"].update(tag=tag, version=tag[1:])
                change(path.stem, record)
                (folder / path.name).write_text(json.dumps(record))
            elif path.suffix == ".png":
                (folder / path.name).write_bytes(path.read_bytes())
        return folder

    def test_when_a_recording_is_not_what_the_page_says(self):
        def served_after_all(name, record):
            if name == "budget":
                record["exchanges"][-1]["response"]["status"] = 200
        self.recordings(TAG, served_after_all)
        self.stops("the recording of 'budget' is not what the page says", "--status", STATUS, "--recordings", self.dir / "recordings")

    def test_when_a_recording_cuts_out_what_the_page_does_not_name(self):
        def another(name, record):
            if name == "killed":
                record["exchanges"][0]["request"]["headers"]["X-Made-Up"] = "[cut: something new]"
                record["cut"].append({"at": "/exchanges/0/request/headers/X-Made-Up", "marker": "[cut: something new]"})
        self.recordings(TAG, another)
        self.stops("the page has no words for: [cut: something new]", "--status", STATUS, "--recordings", self.dir / "recordings")

    def test_when_a_key_is_left_in_a_recording(self):
        def leak(name, record):
            if name == "secret":
                record["exchanges"][0]["request"]["headers"]["Authorization"] = "Bearer oxy_" + "x" * 20
        self.recordings(TAG, leak)
        self.stops("shaped like a key", "--status", STATUS, "--recordings", self.dir / "recordings")

    def test_when_a_release_has_no_still_pictures(self):
        self.recordings("v1.1.99")
        self.stops("no still picture of the page for v1.1.99", "--status", STATUS, "--recordings", self.dir / "recordings")

    def test_approval_stays_off_until_its_release_and_must_be_there_from_then_on(self):
        text, _, _ = build.page(SITE / "recordings", TAG, STATUS)
        self.assertLess(build.version_of(TAG), (1, 2, 0), "1.2.0 is recorded: this test and the slot need a new look")
        self.assertNotRegex(text, r"(?i)approv")

        folder = self.recordings("v1.2.0")
        self.stops("no recording of 'approval'", "--status", STATUS, "--recordings", self.dir / "recordings")

        record = json.loads((folder / "secret.json").read_text())
        record["exchanges"] = record["exchanges"][:2]
        record["exchanges"][0].update(provider_received=0)
        record["exchanges"][0]["response"]["status"] = 202
        record["exchanges"][1].update(provider_received=1)
        record["exchanges"][1]["response"]["status"] = 200
        (folder / "approval.json").write_text(json.dumps({**record, "scenario": "approval"}))
        text, _, sources = build.page(self.dir / "recordings", "v1.2.0", STATUS, draft=True)  # a draft: it has no still pictures
        self.assertIn('<section class="case" id="approval"', text)
        self.assertIn("a person has not approved the tool call (202)", sources["llms.txt"])


class Models(Build):
    """The part about real models is built from models.json alone. The models here are made up."""

    def models(self, change=lambda first: None):
        run_of = {"run_id": 123, "run_url": build.REPO + "/actions/runs/123", "commit": "abc1234"}
        first = {"provider": "a-provider", "model": "made-up-large", "answered_as": "made-up-large-0102", "cost_usd": 0.00001230,
                 "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **run_of,
                 "checks": [{"name": "A made-up check", "holds": True}, {"name": "Another <check>", "holds": False}]}
        old = {**first, "model": "made-up-small", "answered_as": "made-up-small", "cost_usd": None, "at": "2026-01-02T03:04:05+00:00"}
        change(first)
        (self.dir / "models.json").write_text(json.dumps({"models": [first, old]}))
        return self.dir / "models.json"

    def test_the_part_is_there_with_every_result(self):
        source = self.models()
        done = run("--status", STATUS, "--models", source, "--out", self.dir / "dist")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.dir / "dist/models.json").read_bytes(), source.read_bytes())
        part = next(s for s in Tree((self.dir / "dist/index.html").read_text()).root.all("section") if s.attrs.get("id") == "models")
        self.assertIn("not a ranking of the models", part.text)
        rows = [r for r in part.all("tr") if "data-model" in r.attrs]
        self.assertEqual([r.attrs["data-model"] for r in rows], ["made-up-large", "made-up-small"])
        for row in rows:
            self.assertEqual([li.text for li in row.one("ul", "checks").all("li")], ["A made-up check: held", "Another <check>: did not hold"])
            self.assertIn("Oxy at commit abc1234", row.text)
            self.assertEqual(row.one("a").attrs["href"], build.REPO + "/actions/runs/123")
        self.assertEqual(["hidden" in r.one("small", "stale").attrs for r in rows], [True, False], "only the old run is called old")
        self.assertIn("Not checked for more than 14 days", rows[1].text)
        about = [[small.text for small in row.all("small")] for row in rows]
        self.assertEqual(about[0][0], "a-provider, answered as made-up-large-0102", "another name in the answer is shown")
        self.assertEqual(about[1][0], "a-provider", "the same name is not said twice")
        self.assertIn("The checks cost $0.0000123", about[0])
        self.assertNotIn("cost", rows[1].text, "null is a cost that nobody knows, not a cost of nothing")

    def test_checks_that_cost_nothing_say_so(self):
        done = run("--status", STATUS, "--models", self.models(lambda first: first.update(cost_usd=0)), "--out", self.dir / "dist")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("The checks cost $0<", (self.dir / "dist/index.html").read_text())

    def test_an_assumed_price_is_called_so(self):
        """A model that came out yesterday has no checked price yet, so Oxy counts it at an assumed one."""
        def change(first):
            first.update(price="assumed")
        done = run("--status", STATUS, "--models", self.models(change), "--out", self.dir / "dist")
        self.assertEqual(done.returncode, 0, done.stderr)
        text = (self.dir / "dist/index.html").read_text()
        self.assertIn("The checks cost $0.0000123, price not confirmed yet<", text)
        self.assertEqual(text.count("price not confirmed yet"), 1)
        self.models(lambda first: first.update(price="assumed", cost_usd=None))
        run("--status", STATUS, "--models", self.dir / "models.json", "--out", self.dir / "dist")
        self.assertIn(">Price not confirmed yet<", (self.dir / "dist/index.html").read_text())
        self.stops("a price 'guessed' that the page has no words for", "--status", STATUS, "--models", self.models(lambda first: first.update(price="guessed")))

    def test_the_build_stops_on_a_bad_file(self):
        for field in ("provider", "model", "answered_as", "at", "run_id", "run_url", "commit", "cost_usd", "checks"):
            self.stops("models.json has no field '%s'" % field, "--status", STATUS, "--models", self.models(lambda first: first.pop(field)))
        for says, change in (("no results for 'made-up-large'", lambda first: first.update(checks=[])),
                             ("no results for 'made-up-large'", lambda first: first["checks"][0].update(holds="yes")),
                             ("cost_usd for 'made-up-large' is not an amount", lambda first: first.update(cost_usd="0.01")),
                             ("cost_usd for 'made-up-large' is not an amount", lambda first: first.update(cost_usd=-1)),
                             ("cost_usd for 'made-up-large' is not an amount", lambda first: first.update(cost_usd=True)),
                             ("models.json has no field 'name'", lambda first: first["checks"][0].pop("name")),
                             ("models.json's run_url is not a run of", lambda first: first.update(run_url="https://example.com/1"))):
            self.stops(says, "--status", STATUS, "--models", self.models(change))
        (self.dir / "models.json").write_text('{"models": []}')
        self.stops("models.json names no model", "--status", STATUS, "--models", self.dir / "models.json")
        self.stops("models.json cannot be read", "--status", STATUS, "--models", self.dir / "none.json")

    def board(self, change=lambda board: None):
        source = self.models()
        whole = json.loads(source.read_text())
        passed = {"model": "made-up-large", "status": 200, "tokens": 120, "cost_usd": 0.004}
        whole["board"] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "run_id": 123, "run_url": build.REPO + "/actions/runs/123", "commit": "abc1234",
                          "budget_usd": 0.01, "requests": [passed, {**passed, "model": "made-up-small", "price": "assumed"}, {**passed, "status": 451, "tokens": 0, "cost_usd": 0}, {**passed, "status": 402, "tokens": 0, "cost_usd": 0}]}
        change(whole["board"])
        source.write_text(json.dumps(whole))
        return source

    def test_the_dashboard_plays_the_last_run_with_real_models(self):
        """As soon as models.json has the rows of a run, the dashboard shows them and their models, and not the recording."""
        done = run("--status", STATUS, "--models", self.board(), "--out", self.dir / "dist")
        self.assertEqual(done.returncode, 0, done.stderr)
        part = next(s for s in Tree((self.dir / "dist/index.html").read_text()).root.all("section") if s.attrs.get("id") == "dashboard")
        rows = list(part.one("div", "list").one("tbody").all("tr"))
        self.assertEqual([r.one("b").text for r in rows], ["made-up-large", "made-up-small", "made-up-large", "made-up-large"])
        self.assertEqual([r.children[-1].text for r in rows][:2], ["$0.004 for 120 tokens", "$0.004 for 120 tokens, price not confirmed yet"])
        self.assertEqual(part.one("p", "played").text, "The run of " + build.day(datetime.now(timezone.utc).isoformat()))
        text = " ".join(part.text.split())
        counts = [int(r.one("td", "came").one("b").text) for r in part.one("table", "ledger").one("tbody").all("tr")]
        self.assertEqual((counts[0], sum(counts[1:])), (2, 2))
        self.assertIn("$0.008 of ", text)
        self.assertIn("The audit log keeps all 4", text)
        self.assertIn("not a figure of Oxy", text)
        self.assertIn("These requests went to real models on", text)
        self.assertNotIn("stand-in", text)
        self.assertNotIn("The recording holds", text)
        self.assertIn(build.REPO + "/actions/runs/123", [a.attrs["href"] for a in part.all("a")])

    def test_the_build_stops_on_a_bad_run_for_the_dashboard(self):
        for field in ("at", "run_id", "run_url", "commit", "budget_usd", "requests"):
            self.stops("models.json has no field '%s'" % field, "--status", STATUS, "--models", self.board(lambda board: board.pop(field)))
        for field in ("model", "status", "tokens", "cost_usd"):
            self.stops("models.json has no field '%s'" % field, "--status", STATUS, "--models", self.board(lambda board: board["requests"][1].pop(field)))
        for says, change in (("no requests or no budget", lambda board: board.update(requests=[])),
                             ("no requests or no budget", lambda board: board.update(budget_usd=0)),
                             ("an answer 500 that the page has no words for", lambda board: board["requests"][0].update(status=500)),
                             ("a price 'guessed' that the page has no words for", lambda board: board["requests"][0].update(price="guessed")),
                             ("without a proper number of tokens or cost", lambda board: board["requests"][0].update(tokens=-1)),
                             ("without a proper number of tokens or cost", lambda board: board["requests"][0].update(cost_usd="0.01")),
                             ("models.json's run_url is not a run of", lambda board: board.update(run_url="https://example.com/1"))):
            self.stops(says, "--status", STATUS, "--models", self.board(change))


class Type(unittest.TestCase):
    """The two font files hold only the weights and widths the page uses. A style that asks for another one would get a
    letter that the browser has faked."""

    def test_the_styles_ask_for_what_the_fonts_have(self):
        css = (SITE / "src/style.css").read_text()
        sans = re.search(r'font-family: "Archivo"; src: [^;]+; font-weight: (\d+) (\d+); font-stretch: (\d+)% (\d+)%;', css)
        mono = re.search(r'font-family: "JetBrains Mono"; src: [^;]+; font-weight: (\d+) (\d+);', css)
        light, heavy, narrow, wide = map(int, sans.groups())
        self.assertEqual((light, heavy), tuple(map(int, mono.groups())), "one range of weights for both, so one check")
        rules = re.sub(r"@font-face \{[^}]*\}", "", css)
        weights = set(map(int, re.findall(r"font-weight: (\d+)", rules) + re.findall(r"font: (\d{3}) ", rules)))
        widths = set(map(int, re.findall(r"font-stretch: (\d+)%", rules)))
        self.assertGreater(len(weights), 2)
        self.assertTrue(widths)
        self.assertTrue(all(light <= weight <= heavy for weight in weights), weights)
        self.assertTrue(all(narrow <= width <= wide for width in widths), widths)
        self.assertNotRegex(rules, r"font-weight: (bold|bolder|lighter)|font-style: italic", "neither font has an italic, and bold has a number here")

    def test_the_fonts_are_the_light_ones(self):
        """Cut to what the page uses, the two are under 80 KB together. A fresh download of either is far heavier."""
        self.assertLess(sum((SITE / "src/fonts" / name).stat().st_size for name in ("archivo.woff2", "jetbrains-mono.woff2")), 80_000)


class Colours(unittest.TestCase):
    """Every surface that carries text. Nothing is written on the moving silk itself: its words stand on white or on a plate."""
    PAIRS = [(ink, ground, 4.5) for ground in ("white", "pane", "cool", "warm") for ink in ("ink", "soft", "blue", "hot")] + [
        ("white", ground, 4.5) for ground in ("ink", "lift", "blue", "hot", "hot-too")]
    # what is written on a gradient has to read on every colour of it
    GRADIENTS = {".pane > div:nth-child(1)": ("ink", "soft"), ".pane > div:nth-child(2)": ("ink", "soft", "hot"),
                 ".asking::before": ("white",), ".frame": ("ink", "soft", "hot"), ".panel": ("ink", "lift", "soft"), ".viewer": ("ink",), "body": ("ink", "lift")}

    def test_contrast(self):
        css = (SITE / "src/style.css").read_text()
        self.assertIn("color-scheme: light;", css)  # one scheme, so one set of colours
        self.assertNotIn("prefers-color-scheme", css)
        colours = dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", css.split("@media", 1)[0]))
        named = dict(re.findall(r"--([\w-]+): ([^;]+);", css.split("@media", 1)[0]))
        css = re.sub(r"var\(--([\w-]+)\)", lambda m: named.get(m.group(1), m.group(0)), css)  # a plate may take its light from a name
        self.assertEqual(len(set(colours.values())), len(colours), "two names for one colour")

        def luminance(colour):
            parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        pairs = list(self.PAIRS)
        for rule, inks in self.GRADIENTS.items():
            stops = re.findall(r"#[0-9a-f]{6}", re.search(r"(?m)^%s \{[^}]*?background: ([^;]*)" % re.escape(rule), css).group(1))
            self.assertTrue(stops, rule)
            colours.update({stop: stop for stop in stops})
            pairs += [(ink, stop, 4.5) for ink in inks for stop in stops]
        for a, b, least in pairs:
            hi, lo = sorted((luminance(colours[a]), luminance(colours[b])), reverse=True)
            with self.subTest(pair="%s on %s" % (a, b)):
                self.assertGreaterEqual((hi + 0.05) / (lo + 0.05), least)


if __name__ == "__main__":
    unittest.main()
