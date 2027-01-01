#!/usr/bin/env python3
"""browser.py - open the built page in Chromium and use it the way visitors do.

Runs in the image of recorder/browser.Dockerfile, with no network at all, so a page
that needs anything from another site fails here:

    docker run --rm --network none -v "$PWD/site:/site" oxyshow-camera python3 /site/tests/browser.py

That runs every group of checks. One or more names after it run only those, so that the
groups can run side by side: crowd, a width (320 to 2560, see SIZES), noscript, nowebgl, lost, playing,
hand, address, keyboard, still, board, viewer, zoom, light, scrolling, files, edges, turned.

Serves site/dist with the headers of dist/_headers. Pictures of the page go to
site/dist-shots. Exits 1 when a check fails. With the word "serve" and a port it only
serves the page, to look at it by hand; that needs Python and nothing else.

With the word "stills" it makes the picture in site/stills/<tag> that goes with a link, from the page itself.

The browser's clock is in the test's hands: this Chromium draws the silk on the processor,
so its own pace says nothing about a visitor's screen.
"""
import base64
import json
import math
import re
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]
DIST, SHOTS = SITE / "dist", SITE / "dist-shots"
SIZES = ((320, 640), (360, 740), (375, 812), (768, 1024), (1024, 768), (1280, 800), (1440, 900), (1920, 1080), (2560, 1440))

sys.path.insert(0, str(SITE))
import build  # noqa: E402  the build knows which recording is the newest one, and that is the one the page shows


def answers(case):
    """The answers of a recorded case, in the order in which they came."""
    return [e["response"]["status"] for e in json.loads((SITE / "recordings" / build.newest(SITE / "recordings") / (case + ".json")).read_text())["exchanges"]]


# What each case ends with and how many requests it holds, read from the recording, so that a new recording needs no change
# here. In the order of the page: the first one is open from the start.
CASES = {case: (next(s for s in answers(case) if s >= 400), len(answers(case))) for case in ("secret", "budget", "killed")}
ALL = CASES["budget"][1]  # the requests of the agent in the loop
NO = next(n for n, s in enumerate(answers("budget"), 1) if s >= 400)  # the first of them that the budget does not pay for
BEGINS = {case: "Request 1 of %d" % sum(e["audit_row"] is not None for e in json.loads((SITE / "recordings" / build.newest(SITE / "recordings") / (case + ".json")).read_text())["exchanges"]) for case in CASES}  # each film begins with the first request of the agent
PARTS = ("#risks","#dashboard", "#fits", "#proofs", "#rules", "#record", "#makers", "#try", "footer")
failures = []


def check(name, good, detail=""):
    print("%s %s%s" % ("ok  " if good else "FAIL", name, "" if good else ": %s" % (detail,)))
    if not good:
        failures.append(name)


def site_headers():
    """The headers Cloudflare Pages will send for every path: the indented lines under "/*"."""
    path = DIST / "_headers"
    if not path.is_file():
        return []
    everywhere = path.read_text().split("\n\n")[0]
    return [tuple(line.strip().split(": ", 1)) for line in everywhere.splitlines() if line.startswith(" ")]


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        for name, value in site_headers():
            self.send_header(name, value)
        super().end_headers()

    def log_message(self, *args):
        pass


def serve(host="127.0.0.1", port=0):
    server = ThreadingHTTPServer((host, port), partial(Handler, directory=str(DIST)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return "http://127.0.0.1:%d/" % server.server_port


def opened(browser, url, problems, before="", scene=True, day=datetime(1970, 1, 1, tzinfo=timezone.utc), **options):
    """The page, with time standing still until run() moves it. day: what the visitor's clock says."""
    page = browser.new_context(**{"viewport": {"width": 1280, "height": 800}, **options}).new_page()
    page.on("console", lambda m: problems.append(m.text) if m.type in ("error", "warning") and "GPU stall" not in m.text else None)
    page.on("pageerror", lambda e: problems.append(str(e)))
    page.on("requestfailed", lambda r: problems.append("failed: " + r.url))
    page.on("response", lambda r: problems.append("%d: %s" % (r.status, r.url)) if r.status >= 400 else None)
    if before:
        page.add_init_script(before)
    if options.get("java_script_enabled", True):
        page.clock.install(time=day)
        page.clock.pause_at(day + timedelta(seconds=1000))
    page.goto(url)
    page.wait_for_load_state("networkidle")
    if scene and not comes(page, ".stage canvas.on"):
        check("the scene starts", False)
    return page


def comes(page, part):
    """Whether this part of the page appears. The silk is made beside the page and takes real time, and the page asks for it by its own clock."""
    for _ in range(200):
        page.clock.run_for(5)
        if page.locator(part).count():
            return True
        page.wait_for_timeout(25)
    return False


def run(page, seconds):
    page.clock.run_for(round(seconds * 1000))


def picture(page, name, **options):
    page.screenshot(path=str(SHOTS / (name + ".png")), animations="disabled", timeout=60_000, **options)


def wide(page):
    return page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")


def shown(page):
    """The case on screen and what the scene says: the request on its way, the verdict in the ring, what the provider got."""
    return page.evaluate("""async () => {
        await Promise.allSettled([...document.querySelectorAll('.case')].flatMap((e) => e.getAnimations()).map((a) => a.finished)); // the words of one case fade out before those of the next one come up
        const on = [...document.querySelectorAll('.case')].filter((e) => getComputedStyle(e).visibility === 'visible'), text = (s) => document.querySelector('.stage ' + s).textContent;
        return {id: on[0].id, cases: on.length, request: text('.from .is'), verdict: text('.disc b'), said: text('.oxy .is'), got: text('.to .is'),
                told: document.querySelector('.hero').classList.contains('refused'), spent: Number(document.querySelector('.disc').style.getPropertyValue('--spent')), button: document.querySelector('.send').textContent,
                tab: document.querySelector('.tabs a[aria-current]').hash, tabs: document.querySelectorAll('.tabs a[aria-current]').length}; }""")


# The links and buttons that a pointer does not reach, because something else lies on top of them. A keyboard reaches them all the same.
UNDER = """() => { const found = [], x = scrollX, y = scrollY;
    for (const e of document.querySelectorAll('a[href], button, summary')) {
        if (e.matches('.skip') || !e.checkVisibility({visibilityProperty: true})) continue;
        e.scrollIntoView({block: 'center', behavior: 'instant'});
        const box = e.getClientRects()[0], top = box && document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
        if (box && !(top && e.contains(top))) found.push([e.textContent.trim().slice(0, 40), top ? top.tagName + '.' + top.className : 'nothing']); }
    scrollTo({left: x, top: y, behavior: 'instant'});
    return found; }"""


# The requests that have come to rest in the scene: there are some of each kind, each stands inside the page, on none of the words,
# not on the ring and on no other request, and what Oxy refused is before the ring and what passed is behind it. On a low phone a
# request and the line of the reason may share the white between their letters, no more.
COVERED = """() => { const at = (e) => e.getBoundingClientRect(), hit = [], tall = getComputedStyle(document.querySelector('.stage')).getPropertyValue('--tall').trim() === '1', ring = at(document.querySelector('.disc'));
    const over = (a, b, slack) => a.left < b.right - slack && a.right > b.left + slack && a.top < b.bottom - slack && a.bottom > b.top + slack;
    const all = [...document.querySelectorAll('.stage .asking')].filter((e) => Number(e.style.opacity) > 0.5), name = (e) => e.textContent || 'a pearl';
    for (const kind of ['no', 'yes']) if (!all.some((e) => e.classList.contains(kind))) hit.push('none that is ' + kind);
    all.forEach((e, i) => { const a = at(e), no = e.classList.contains('no');
        if (a.left < 0 || a.right > document.documentElement.clientWidth) hit.push(name(e) + ' leaves the page');
        for (const s of ['.from .who', '.from .is', '.oxy .who', '.oxy .is', '.oxy .sum', '.to .who', '.to .is']) { const b = at(document.querySelector('.stage ' + s));
            if (b.width && b.height && over(a, b, s === '.oxy .is' ? 4 : 1)) hit.push(name(e) + ' on ' + s); }
        const x = Math.max(a.left, Math.min(ring.left + ring.width / 2, a.right)) - ring.left - ring.width / 2, y = Math.max(a.top, Math.min(ring.top + ring.height / 2, a.bottom)) - ring.top - ring.height / 2;
        if (Math.hypot(x, y) < ring.width / 2) hit.push(name(e) + ' on the ring');
        if (no !== (tall ? a.bottom <= ring.top + 1 : a.right < ring.left + ring.width / 2)) hit.push(name(e) + ' on the wrong side');
        for (const other of all.slice(i + 1)) if (over(a, at(other), 1) && !(a.width < 40 && at(other).width < 40 && Math.hypot(a.left - at(other).left, a.top - at(other).top) > a.width - 1)) hit.push(name(e) + ' on ' + name(other)); });
    return hit; }"""


def layout(sizes, browser, url, problems):
    for width, height in sizes:
        page = opened(browser, url, problems, viewport={"width": width, "height": height}, reduced_motion="reduce")
        over, covered = {}, {}
        for case in CASES:
            page.click(".tabs a[href='#%s']" % case)
            over[case] = wide(page)
            # the case stands at its end: what Oxy refused is in front of the ring, what passed is at the provider
            covered[case] = page.evaluate(COVERED)
        check("no sideways scroll at %d px" % width, not any(over.values()), over)
        # one short line under the headline, two on a phone and three on the narrowest one, so that the scene begins high on the first screen
        lines, most = page.evaluate("() => { const e = document.querySelector('.lede'); return Math.round(e.clientHeight / parseFloat(getComputedStyle(e).lineHeight)); }"), 1 if width >= 640 else 2 if width >= 360 else 3
        check("the sentence under the headline takes no more than %d of its lines at %d px" % (most, width), lines <= most, lines)
        check("at its end each case has requests on both sides of the ring, and none covers a word or another one at %d px" % width, not any(covered.values()), covered)
        page.evaluate("document.querySelectorAll('details:not(.raw)').forEach((e) => { e.open = true; })")
        over, cut, tight, under = {}, [], [], {}
        for case in CASES:  # one recorded case is open at a time
            page.evaluate("(id) => { document.querySelector('#' + id + '-record > .raw').open = true; }", case)
            over[case] = wide(page)
            under[case] = page.evaluate(UNDER)
            cut += page.evaluate("""() => [...document.querySelectorAll('.copy, .control, .tabs a, .opening, .risks li, .path li, .deeper, .came, .means, .raw > summary, .pane > div, .panel, .go, .makers li, .maat, .top, .sheet, .list, .trail')]
                .filter((e) => e.scrollWidth > e.clientWidth + 1).map((e) => e.className || e.tagName)""")
            # the log clips its rows and a name does not wrap, so these two are measured by their own size
            tight += page.evaluate("""() => { const over = [];
                for (const log of document.querySelectorAll('.raw[open] .log')) if (log.firstElementChild.offsetWidth > log.clientWidth + 1) over.push('log of ' + log.closest('.exchange').id);
                for (const name of document.querySelectorAll('.raw[open] .kept dt')) { const r = document.createRange(); r.selectNodeContents(name);
                    const value = name.nextElementSibling, a = r.getBoundingClientRect(), b = value.getBoundingClientRect();
                    if (a.right > b.left && a.bottom > b.top + 1) over.push(name.textContent);   // a name stands beside its value or above it, never on it
                    if (b.height > 2.4 * parseFloat(getComputedStyle(value).lineHeight)) over.push('the value of ' + name.textContent + ' takes more than two lines'); }
                return over; }""")
        check("nor with every part unfolded at %d px" % width, not any(size > 0 for size in over.values()), over)
        check("a pointer reaches every link and every button at %d px" % width, not any(under.values()), under)
        check("nothing is cut off at %d px" % width, not cut, cut)
        # words that stand in a box which clips: their letters, tails included, lie inside it. And a name of a column does not run into the next one
        clipped = page.evaluate("""() => { const found = [], of = (e) => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect(); };
            const stage = document.querySelector('.stage').getBoundingClientRect(), said = document.querySelector('.oxy .is'), pen = document.createElement('canvas').getContext('2d'), s = getComputedStyle(said);
            pen.font = s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily;
            const m = pen.measureText('gjpqy'), line = said.getBoundingClientRect(), base = line.top + (line.height - m.fontBoundingBoxAscent - m.fontBoundingBoxDescent) / 2 + m.fontBoundingBoxAscent;
            if (said.clientHeight && base + m.actualBoundingBoxDescent > Math.min(stage.bottom, line.bottom) + 0.5) found.push('the tails of what Oxy says');
            const heads = document.querySelector('.ledger thead').clientHeight > 1 ? [...document.querySelectorAll('.ledger thead th')].map(of) : []; // on a phone only a screen reader has these names
            heads.forEach((r, i) => { if (heads[i + 1] && r.right > heads[i + 1].left - 4) found.push('the name of column ' + (i + 1)); });
            const typed = document.querySelector('.commands');
            if (typed.scrollWidth > typed.clientWidth + 1) found.push('the commands');
            return found; }""")
        check("every letter is in sight at %d px" % width, not clipped, clipped)
        check("the audit log and the row names fit at %d px" % width, not tight, tight)
        row = page.evaluate("() => [...document.querySelectorAll('.raw > summary')].map((e) => Math.round(e.getBoundingClientRect().top))")
        check("the three answers stand side by side at %d px" % width, len(row) == 3 and len(set(row)) == 1, row)
        aside = page.evaluate("""() => { const middle = document.documentElement.clientWidth / 2;
            return [...document.querySelectorAll('.copy, .disc, .send, .tabs, .note, .pace, .opening, .risks, .path, .deeper, .proofs, .source, .frame, .records, .panel, .makers, .maat')]
                .filter((e) => { const r = e.getBoundingClientRect(); return Math.abs(r.left + r.width / 2 - middle) > 1.5; }).map((e) => e.className); }""")
        check("everything stands on one axis at %d px" % width, not aside, aside)
        sharp = page.evaluate("() => { const c = document.querySelector('canvas'); return [c.width / c.clientWidth, Math.min(devicePixelRatio, 2)]; }")
        check("the silk is as sharp as the screen at %d px" % width, abs(sharp[0] - sharp[1]) < 0.01, sharp)
        stuck = page.evaluate("""() => [...document.querySelectorAll('body *')].filter((e) => !e.closest('.top, .viewer') && ['fixed', 'sticky'].includes(getComputedStyle(e).position)).map((e) => e.className || e.tagName)""")
        check("only the menu stays in place while the page scrolls at %d px" % width, not stuck, stuck)
        small = page.evaluate("""() => { const found = new Set(), walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
            while (walk.nextNode()) { const e = walk.currentNode.parentElement, size = parseFloat(getComputedStyle(e).fontSize);
                if (walk.currentNode.data.trim() && e.getClientRects().length && size < 12) found.add(e.tagName + ' ' + e.className + ' ' + size); }
            return [...found]; }""")
        check("no text is smaller than 12 px at %d px" % width, not small, small)
        # a line of 50 to 75 characters reads best, and 80 is the limit of WCAG 1.4.8. A text in the middle has no edge to return to, so it stays short
        long = page.evaluate("""() => { const pen = document.createElement('canvas').getContext('2d'), found = [];
            for (const e of document.querySelectorAll('main :is(p, dd, figcaption, li, .means), footer p')) { const s = getComputedStyle(e), text = e.textContent.trim().replace(/\\s+/g, ' ');
                if (!e.getClientRects().length || e.querySelector('p, ul, div, dl, svg, .tag') || e.matches('.sum') || s.fontFamily.includes('JetBrains')) continue;
                pen.font = s.fontWeight + ' ' + s.fontSize + ' ' + s.fontFamily;
                const wide = e.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight), lines = Math.round(e.clientHeight / parseFloat(s.lineHeight)), chars = Math.round(wide / (pen.measureText(text).width / text.length));
                if (lines > 2 && chars > 80 || s.textAlign === 'center' && lines > (innerWidth < 760 ? 6 : 4)) found.push([text.slice(0, 40), lines + ' lines', chars + ' characters', s.textAlign]); }
            return found; }""")
        check("the lines have a readable length at %d px" % width, not long, long)
        # the ring of the proofs: its pearls stay inside its square, and its petals leave the count in the middle alone
        ring = page.evaluate("""() => { const ring = document.querySelector('.count'), barbs = ring.querySelector('.barbs > g'), text = document.createRange();
            text.selectNodeContents(ring.querySelector('b'));
            const box = ring.getBoundingClientRect(), drawn = barbs.getBoundingClientRect(), count = text.getBoundingClientRect(), x = box.left + box.width / 2, y = box.top + box.height / 2;
            const roots = Math.min(...[...barbs.querySelectorAll('.petals path')].map((p) => { const at = p.getPointAtLength(0); return Math.hypot(at.x - 100, at.y - 100); })) * box.width / 200;
            const corner = Math.max(...[count.left, count.right].flatMap((a) => [count.top, count.bottom].map((b) => Math.hypot(a - x, b - y))));
            return { spill: Math.max(box.left - drawn.left, drawn.right - box.right, box.top - drawn.top, drawn.bottom - box.bottom), room: roots - corner }; }""")
        check("the ring of the planted bugs stays inside its square, and the count in its middle touches no petal at %d px" % width, ring["spill"] <= 0.5 and ring["room"] >= 4, ring)
        page.click(".tabs a[href='#budget']")
        page.evaluate("document.querySelectorAll('details').forEach((e) => { e.open = e.matches('#budget-record > .raw'); })")
        page.evaluate("document.querySelectorAll('img').forEach(i => { i.loading = 'eager' })")
        page.wait_for_load_state("networkidle")
        page.evaluate("scrollTo(0, 0)")
        picture(page, "%d-first" % width)
        # part by part: one picture of a page this long repeats itself after 8192 px
        for part in (".hero", *PARTS):
            page.evaluate("(away) => { document.querySelector('.top').hidden = away; }", part != ".hero")  # the menu would lie over the part
            page.locator(part).screenshot(path=str(SHOTS / ("%d-%s.png" % (width, part.strip(".#")))), animations="disabled", timeout=60_000)
        page.context.close()


def readable(page, how, name):
    """The page without its script: every case has its request, its answer and its audit row, one under the other."""
    text = page.inner_text("main")
    for part in ("The budget runs out", "A secret in the prompt", "The session is stopped"):
        check("%s the page says '%s'" % (how, part), part in text)
    for case, (status, rows) in CASES.items():
        hidden = [part for part in ("h2", ".intro", ".small a") if not page.locator("#%s %s" % (case, part)).is_visible()]
        check("%s '%s' says what it is and leads to its request, its answer and its audit row" % (how, case), not hidden, hidden)
        check("%s '%s' has all its rows" % (how, case), page.locator("#%s-record tbody tr" % case).count() == rows)
        check("%s '%s' stands under its refusal" % (how, case), page.inner_text("#%s-record .number" % case) == str(status))
        page.click("#%s-record > .raw > summary" % case)
        check("%s '%s' unfolds its request" % (how, case), page.locator("#%s-record pre.request" % case).is_visible())
        check("%s '%s' unfolds its answer" % (how, case), "HTTP %s" % status in page.inner_text("#%s-record .pane" % case))
    check("%s there is no dead button and no empty stage" % how, page.locator(".pause:visible, .send:visible, .stage:visible").count() == 0)
    check("%s nothing scrolls sideways" % how, wide(page) <= 0, wide(page))
    picture(page, name, full_page=True)


def plays(page, how):
    """The scene without the silk behind it: the same words, the same way."""
    run(page, 9)
    end = shown(page)
    check("%s the scene plays to its refusal" % how, end["told"] and end["verdict"] == "451" and end["got"] == "never got a secret", end)
    check("%s there is no silk" % how, page.locator(".stage canvas.on").count() == 0)
    check("%s what it is stands below it in words" % how, page.locator("#secret .intro, #secret .small a").filter(visible=True).count() == 2)


def no_script(browser, url, problems):
    page = opened(browser, url, problems, scene=False, java_script_enabled=False, viewport={"width": 375, "height": 812})
    readable(page, "without JavaScript", "no-script-375")
    page.context.close()


def no_webgl(browser, url, problems):
    page = opened(browser, url, problems, scene=False, before="""
        const real = HTMLCanvasElement.prototype.getContext;
        HTMLCanvasElement.prototype.getContext = function (kind, ...rest) { return kind === 'webgl2' ? null : real.call(this, kind, ...rest); };""")
    plays(page, "without WebGL")
    picture(page, "no-webgl-1280")
    page.context.close()


def lost(browser, url, problems):
    page = opened(browser, url, problems, viewport={"width": 700, "height": 500})
    run(page, 0.5)
    page.evaluate("(window.card = document.querySelector('canvas').getContext('webgl2').getExtension('WEBGL_lose_context')).loseContext()")
    page.locator(".stage canvas:not(.on)").wait_for(state="attached", timeout=10_000)
    plays(page, "after the graphics card is lost")
    picture(page, "lost-700")
    page.evaluate("card.restoreContext()")
    comes(page, ".stage canvas.on")
    drawn = page.evaluate("""() => { document.querySelector('.tabs a[href="#secret"]').click(); return document.querySelector('canvas').getContext('webgl2').isContextLost(); }""")
    run(page, 1)
    check("and when it comes back, so does the silk", not drawn and page.locator(".stage canvas.on").count() == 1)
    picture(page, "lost-and-back-700")
    page.context.close()


def playing(browser, url, problems):
    page = opened(browser, url, problems)
    first = shown(page)
    refusals = sum(status >= 400 for status in answers("secret"))
    check("opens on the first case, the one with the secret, with its first request on the way and nothing answered yet",
          first["cases"] == 1 and first["id"] == "secret" and first["request"] == BEGINS["secret"] and first["got"].startswith("got 0 of ") and not first["told"] and not first["verdict"], first)
    check("and nothing stands at the provider or before the ring that has not been seen to come there", gathered(page) == [[], []], gathered(page))
    check("what it is about stands below in words from the start", "%d of them carry a secret" % refusals in page.inner_text("#secret .intro"))
    for width, height in ((1024, 720), (1280, 640), (1280, 720), (1280, 800), (1536, 667), (1536, 711)):  # what is left of a laptop's screen under the browser's own bars
        page.set_viewport_size({"width": width, "height": height})
        low = page.locator(".pause").bounding_box()
        check("the controls are on the first screen of %d x %d" % (width, height), low["y"] + low["height"] <= height, low)
    for width, height in ((375, 812), (390, 664), (360, 640)):  # a phone, without and with the browser's own bars
        page.set_viewport_size({"width": width, "height": height})
        scene, low = page.locator(".stage").bounding_box(), page.locator(".send").bounding_box()
        check("the scene and the button that sends are on the first screen of a phone of %d x %d" % (width, height), scene["y"] + scene["height"] <= low["y"] and low["y"] + low["height"] <= height, (scene, low))
    page.set_viewport_size({"width": 844, "height": 390})
    scene, bar = page.locator(".stage").bounding_box(), page.locator(".top").bounding_box()
    check("a phone on its side has room for the whole scene below the menu", scene["height"] <= 390 - bar["height"], (scene, bar))
    page.set_viewport_size({"width": 1280, "height": 800})
    run(page, 3.7)
    no = shown(page)
    check("Oxy says no within four seconds, with the reason, and the provider does not get the secret",
          no["told"] and no["verdict"] == "451" and no["said"] == "Refused: the prompt holds a secret" and no["got"] == "never got a secret", no)
    check("a film that plays by itself says nothing aloud", page.text_content(".hero [role='status']") == "")
    picture(page, "playing")
    page.set_viewport_size({"width": 1280, "height": 720})
    run(page, 0.1)
    picture(page, "playing-low")
    page.click(".tabs a[href='#secret']")
    run(page, 0.6)
    middle = shown(page)
    check("a case that is opened by its tab plays from its beginning, with an empty stage",
          not middle["verdict"] and not middle["told"] and middle["got"] == "got 0 of %d requests" % CASES["secret"][1] and gathered(page) == [[], []], (middle, gathered(page)))
    run(page, 12.4)
    end = shown(page)
    check("every request is answered within 13 s, and the agent's side says how many were refused",
          end["told"] and end["verdict"] == "451" and end["request"] == "%d of %d refused" % (refusals, CASES["secret"][1]) and end["said"] == "Refused: the prompt holds a secret" and end["got"] == "never got a secret", end)
    page.context.close()

    # the case of the budget, named in the address: an agent in a loop, from its first request on
    page = opened(browser, url + "#budget", problems)
    first = shown(page)
    check("the case of the budget opens with the first requests of the loop, an empty stage and nothing spent",
          first["cases"] == 1 and first["id"] == "budget" and int(first["request"].split()[1]) < 5 and not first["told"] and first["got"] == "got 0 of %d requests" % ALL
          and first["spent"] == 0 and gathered(page) == [[], []], (first, gathered(page)))
    run(page, 5)
    half = shown(page)
    check("the budget is seen to run out", 0.2 < half["spent"] < 0.8 and not half["told"], half)
    run(page, 5.5)
    no = shown(page)
    check("and Oxy says no within 11 s there", no["told"] and no["verdict"] == "402" and no["said"] == "Refused: the budget is spent", no)
    run(page, 4)
    no = shown(page)
    check("and the provider gets the requests before it and no more", no["got"] == "got %d of %d requests" % (NO - 1, ALL) and 0.97 < no["spent"] <= 1 and no["request"] == "%d of %d refused" % (ALL - NO + 1, ALL), no)
    page.context.close()

    # small, so that a whole round is drawn quickly
    page = opened(browser, url, problems, viewport={"width": 420, "height": 300})
    run(page, 18.3)
    held = shown(page)
    check("a case stands at its end for more than six seconds, as long as its words take to read", held["id"] == "secret" and held["told"] and held["request"].endswith("refused"), held)
    run(page, 1.5)
    after = shown(page)
    check("the next case follows by itself", after["id"] == "budget" and after["cases"] == 1, after)
    run(page, 48)
    again = shown(page)
    check("after the last case the first one plays again, and so on without end", again["id"] == "secret" and again["told"] and page.inner_text(".pause") == "Pause", again)
    page.click(".pause")
    held = shown(page)
    run(page, 3)
    check("Pause holds it", page.inner_text(".pause") == "Play" and shown(page) == held, (held, shown(page)))
    page.click(".pause")
    run(page, 15)
    check("and Play lets it go on to the next case", page.inner_text(".pause") == "Pause" and shown(page)["id"] == "budget", shown(page))
    page.context.close()

    page = opened(browser, url, problems)
    page.locator("#secret .intro").hover()
    run(page, 29)
    check("a case does not leave while the pointer rests on its words", shown(page)["id"] == "secret", shown(page))
    page.context.close()


def hand(browser, url, problems):
    """The visitor is the agent: one press starts a loop and the next one pauses it. In the other cases a press is one request."""
    page = opened(browser, url + "#budget", problems, viewport={"width": 920, "height": 420})
    film = page.evaluate("JSON.parse(document.querySelector('#budget').dataset.film)")
    number = lambda: int(shown(page)["request"].split()[1])
    check("the button invites", shown(page)["button"] == film["invite"] == "Be the agent: start the loop", shown(page))
    box = page.locator(".send").bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] - 60)
    page.mouse.up()
    check("a press that leaves the button, as the start of a scroll does, sends nothing", shown(page)["button"] == film["invite"], shown(page))
    page.click(".send")
    run(page, 1.95)
    now = shown(page)
    check("one press starts the loop with the first request of the recording", now["button"] == "Pause the loop" and now["verdict"] == "200" and 8 <= number() <= 14 and now["got"].endswith("of %d requests" % ALL), now)
    check("and the page plays nothing by itself any more", page.inner_text(".pause") == "Play", page.inner_text(".pause"))
    page.click(".send")
    sent = number()
    run(page, 3.6)  # the last one has arrived at the provider
    now = shown(page)
    check("the next press pauses it, and what was sent is answered", now["button"] == "Go on with the loop" and number() == sent and now["got"] == "got %d of %d requests" % (sent, ALL) and now["said"] == "%d passed" % sent, (sent, now))
    check("a screen reader is told how far it came", page.text_content(".hero [role='status']").startswith("Request "), page.text_content(".hero [role='status']"))
    page.locator(".send").dblclick()
    run(page, 0.5)
    check("a double click starts it and does not pause it again", shown(page)["button"] == "Pause the loop" and number() > sent, shown(page))
    for _ in range(ALL + 20):  # a quarter of a second each: longer than a loop of any length takes
        run(page, 0.25)
        now = shown(page)
        if now["told"]:
            break
    check("it runs into the refusal by itself", now["told"] and now["verdict"] == "402" and now["said"] == "Refused: the budget is spent", now)
    check("a screen reader is told the result", page.text_content(".hero [role='status']") == page.text_content("#budget-record .result"), page.text_content(".hero [role='status']"))
    for _ in range(20):
        if number() == ALL:
            break
        run(page, 0.1)
    page.click(".send")
    check("a press while the last answer is on its way wipes nothing away", number() == ALL and shown(page)["button"] == "Pause the loop" and shown(page)["told"], shown(page))
    run(page, 3)
    end = shown(page)
    check("after the last answer it offers to start again, with the budget and the count of the recording",
          end["button"] == "Start again" and end["request"] == "%d of %d refused" % (ALL - NO + 1, ALL) and end["got"] == "got %d of %d requests" % (NO - 1, ALL) and abs(end["spent"] - film["steps"][-1]["share"]) < 0.001, end)
    page.click(".send")
    run(page, 1.95)
    again = shown(page)
    check("and starts again", number() <= 14 and again["verdict"] == "200" and not again["told"], again)
    page.click(".tabs a[href='#killed']")
    ready = shown(page)
    check("another case is in the visitor's hands too", ready["id"] == "killed" and ready["button"] == "Take a step" and not ready["request"], ready)
    page.focus(".send")
    steps = page.evaluate("JSON.parse(document.querySelector('#killed').dataset.film).steps")
    own, tally = sum(step["kind"] != "control" for step in steps), "%d of %d refused" % (steps[-1]["no"], sum(step["kind"] != "control" for step in steps))
    seen, want, labels = [], [], []
    for step in steps:
        labels.append(shown(page)["button"])
        page.keyboard.press("Enter")
        run(page, 2.6)
        seen.append((page.text_content(".stage .from .who"), *(shown(page)[k] for k in ("request", "verdict", "said", "got"))))
        want.append(("You, the operator" if step["kind"] == "control" else "You, the agent", tally if step is steps[-1] else step["request"], str(step["status"]), step["end"],
                     "got nothing after the stop" if step["kind"] == "refused" else "got %d of %d requests" % (step["got"], own)))
    check("the keyboard sends as well: each step, the stop by the operator, and the refused steps after it", seen == want and {step["kind"] for step in steps} == {"passed", "control", "refused"}, (seen, want))
    check("the button says what the next press sends", labels[:2] == ["Take a step", "Take a step"] and {"Operator: stop the session", "As the agent: next step"} <= set(labels), labels)
    picture(page, "hand-killed")
    check("when the case is over, the way to run Oxy stands beside the button", page.locator(".onward").is_visible() and page.get_attribute(".onward", "href") == "#try" and shown(page)["button"] == "Start again", shown(page))
    page.click(".pause")
    run(page, 0.3)
    check("and it goes when the page plays by itself again", not page.locator(".onward").is_visible())
    check("Play gives the case back to the page", page.inner_text(".pause") == "Pause" and shown(page)["button"] == "Be the agent: take a step" and shown(page)["request"] == BEGINS["killed"], shown(page))
    page.context.close()

    page = opened(browser, url + "#killed", problems, viewport={"width": 920, "height": 420})
    for _ in range(len(steps) + 2):
        page.click(".send")
    run(page, 0.6)
    check("a step waits for the answer to the last one", shown(page)["request"] == "Request 1 of %d" % own and not shown(page)["verdict"], shown(page))
    run(page, 10.5)
    end = shown(page)
    check("quick presses are not lost, and one too many does not wipe away the refusal", end["verdict"] == "410" and end["got"] == "got nothing after the stop" and end["button"] == "Start again", end)
    page.focus(".send")
    for key in ("Space", "Enter"):
        page.keyboard.press("Enter")  # starts again
        run(page, 2)
        for _ in range(6):
            page.keyboard.down(key)
        page.keyboard.up(key)
        run(page, 4)
        check("%s held down is one press" % key, shown(page)["request"] == "Request 2 of %d" % own, shown(page))
        for _ in steps[2:]:
            page.keyboard.press("Enter")
        run(page, 9)
    page.context.close()

    # the link comes where there was room for it: neither the button nor anything below it moves
    for width, height in ((1280, 800), (768, 1024), (375, 812), (320, 640)):
        page = opened(browser, url + "#killed", problems, viewport={"width": width, "height": height})
        spots = "() => ['.send', '.dock'].map((s) => { const r = document.querySelector(s).getBoundingClientRect(); return [Math.round(r.top + scrollY), Math.round(r.height)]; })"  # on the page, not on the screen: a click may scroll
        before, hidden = page.evaluate(spots), not page.locator(".onward").is_visible()
        for _ in steps:
            page.click(".send")
        run(page, 11)
        link, button = page.locator(".onward").bounding_box(), page.locator(".send").bounding_box()
        check("the way to run Oxy appears without moving the page at %d px" % width, hidden and link and page.evaluate(spots) == before and link["x"] >= button["x"] + button["width"] and link["x"] + link["width"] <= width and wide(page) <= 0
              and link["height"] >= 44, (before, page.evaluate(spots), link, button))
        picture(page, "onward-%d" % width)
        if width == 375:
            held = page.evaluate("() => { const a = document.querySelector('.onward'); a.hidden = true; a.offsetWidth; a.hidden = false; return getComputedStyle(a).pointerEvents; }")
            page.wait_for_timeout(700)
            check("for its first half second it takes no press, so a thumb that has just pressed the button does not leave the page",
                  held == "none" and page.evaluate("getComputedStyle(document.querySelector('.onward')).pointerEvents") == "auto", held)
        if width == 1280:
            page.click(".onward")
            page.wait_for_function("() => location.hash === '#try' && document.querySelector('#try-title').getBoundingClientRect().top < innerHeight")
            check("and leads there", True)
        page.context.close()

    page = opened(browser, url + "#budget", problems, reduced_motion="reduce", viewport={"width": 920, "height": 420})
    page.click(".send")
    end = shown(page)
    check("with reduced motion the loop shows its end at once", end["verdict"] == "402" and end["got"] == "got %d of %d requests" % (NO - 1, ALL) and end["request"] == "%d of %d refused" % (ALL - NO + 1, ALL) and end["button"] == "Start again", end)
    page.context.close()

    page = opened(browser, url + "#secret", problems, reduced_motion="reduce", viewport={"width": 920, "height": 420})
    seen = []
    for _ in answers("secret"):
        page.click(".send")
        seen.append(shown(page)["verdict"])
    check("with reduced motion a press shows its answer at once", seen == [str(status) for status in answers("secret")], seen)
    one = page.screenshot(animations="disabled", timeout=60_000)
    run(page, 0.6)
    check("and nothing moves", one == page.screenshot(animations="disabled", timeout=60_000))
    page.context.close()


def address(browser, url, problems):
    page = opened(browser, url, problems, viewport={"width": 420, "height": 300})
    page.click(".tabs a[href='#killed']")
    now = shown(page)
    check("a tab opens its case from the beginning", now["id"] == "killed" and now["cases"] == 1 and now["request"] == BEGINS["killed"] and not now["verdict"], now)
    check("the address names the case", page.url.endswith("#killed"), page.url)
    check("the tab is marked as current", now["tab"] == "#killed" and now["tabs"] == 1, now)
    run(page, 15.5)
    check("a screen reader is told the result", page.text_content(".hero [role='status']") == page.text_content("#killed-record .result"), page.text_content(".hero [role='status']"))
    page.click(".tabs a[href='#secret']")
    page.go_back()
    page.wait_for_function("() => location.hash === '#killed'")
    check("Back returns to the case before", shown(page)["id"] == "killed", shown(page))
    page.context.close()

    page = opened(browser, url, problems, viewport={"width": 1280, "height": 500})
    page.click(".tabs a[href='#killed']")
    for _ in range(CASES["killed"][1]):
        page.click(".send")
    run(page, 11)
    before = shown(page)
    page.click(".top nav a[href='#proofs']")
    page.wait_for_function("() => location.hash === '#proofs' && scrollY > 500")
    page.go_back()
    page.wait_for_function("() => location.hash === '#killed'")
    run(page, 0.5)
    check("Back from another part of the page leaves the case as the visitor left it", shown(page) == before and before["verdict"] == "410", (before, shown(page)))
    page.context.close()

    page = opened(browser, url + "#killed", problems, viewport={"width": 700, "height": 500})
    check("an address with a case opens that case", shown(page)["id"] == "killed", shown(page))
    check("and the page stands at its top", page.evaluate("scrollY") == 0, page.evaluate("scrollY"))
    agent, names, told = "document.querySelector('.stage .from .who').textContent", set(), 0
    for _ in range(50):
        run(page, 0.2)
        names.add(page.evaluate(agent))
        told += shown(page)["said"] == "you stopped the session"
    check("the ring tells that the session was stopped, for two seconds or more", told >= 10, told)
    check("and the side of the agent stays the agent's all the while", names == {"Your AI agent"}, names)
    picture(page, "killed")
    page.evaluate("document.querySelector('#proofs').scrollIntoView({behavior: 'instant'})")
    page.wait_for_timeout(200)
    run(page, 0.1)
    held = page.evaluate("document.querySelector('.tabs a[aria-current]').style.getPropertyValue('--p')")
    run(page, 0.5)
    check("the scene rests while it is out of sight", held == page.evaluate("document.querySelector('.tabs a[aria-current]').style.getPropertyValue('--p')"))
    page.context.close()

    for width in (1280, 720):
        page = opened(browser, url, problems, viewport={"width": width, "height": 800}, reduced_motion="reduce")
        for part in ("fits", "proofs", "record"):
            page.click(".top nav a[href='#%s']" % part)
            page.wait_for_function("(part) => document.querySelector('.top nav [aria-current]')?.hash === '#' + part", arg=part)
            top, bar = page.evaluate("(part) => [document.querySelector('#' + part + ' h2').getBoundingClientRect().top, document.querySelector('.top').getBoundingClientRect().bottom]", part)
            check("the menu leads to '%s', shows it below itself and marks it at %d px" % (part, width), bar <= top < 300, (top, bar))
        page.context.close()


def still(browser, url, problems):
    page = opened(browser, url, problems, reduced_motion="reduce", viewport={"width": 700, "height": 600})
    end = shown(page)
    check("with reduced motion the result is there at once", end["verdict"] == "451" and end["told"], end)
    line = page.evaluate("document.querySelector('.tabs a[aria-current]').style.getPropertyValue('--p')")
    check("and the line under its tab is drawn to its end", line == "1.000", line)
    one = page.screenshot(animations="disabled", timeout=60_000)
    run(page, 0.6)
    check("with reduced motion nothing moves", one == page.screenshot(animations="disabled", timeout=60_000))
    check("the button offers to play", page.inner_text(".pause") == "Play", page.inner_text(".pause"))
    page.click(".tabs a[href='#budget']")
    check("a tab shows the end of its case at once", shown(page)["told"] and shown(page)["id"] == "budget", shown(page))
    page.click(".pause")
    run(page, 0.3)
    check("Play plays", page.inner_text(".pause") == "Pause", page.inner_text(".pause"))
    page.context.close()

    page = opened(browser, url, problems, viewport={"width": 375, "height": 812}, has_touch=True)
    small = page.evaluate("""() => [...document.querySelectorAll('button, .top a, .tabs a, .go a, .file a, .proofs a, .risks li > a, .more a, summary')] // a link inside a sentence is as high as its line
        .filter((e) => e.offsetParent).map((e) => [e.textContent.trim(), Math.round(e.getBoundingClientRect().height)])
        .filter(([, h]) => h < 44)""")
    check("controls are at least 44 px high", not small, small)
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    run(page, 0.3)
    bar = page.evaluate("() => [...document.querySelectorAll('.top a')].filter((e) => e.offsetParent).map((e) => [e.textContent.trim(), Math.round(e.getBoundingClientRect().left), Math.round(e.getBoundingClientRect().right)])")
    check("with the text twice as large the menu keeps its name and its button on the screen", all(left >= 0 and right <= 375 for _, left, right in bar) and bar[-1][0] == "Try it" and wide(page) <= 0, (bar, wide(page)))
    skip = page.locator(".skip").bounding_box()
    check("and the skip link stays out of sight until it is needed", skip["y"] + skip["height"] <= 0, skip)
    picture(page, "large-text-375")
    page.context.close()

    for days, says in ((1, False), (3, True)):
        page = opened(browser, url, problems, scene=False)
        ran = datetime.fromisoformat(page.get_attribute("#proofs .stale", "data-at"))
        page.context.close()
        page = opened(browser, url, problems, scene=False, day=ran + timedelta(days=days))
        check("%d days after its proof run the page %s that the run is old" % (days, "says" if says else "does not say"), page.locator("#proofs .stale").is_visible() == says)
        page.context.close()


def keyboard(browser, url, problems):
    page = opened(browser, url, problems, viewport={"width": 1000, "height": 600})
    seen, ringless = [], []
    for _ in range(24):
        page.keyboard.press("Tab")
        at = page.evaluate("""() => { const e = document.activeElement, s = getComputedStyle(e);
            return {what: e.getAttribute('href') || e.className || e.tagName, ring: s.outlineStyle + ' ' + s.outlineWidth}; }""")
        seen.append(at["what"])
        if not at["ring"].startswith("solid"):
            ringless.append(at["what"])
    way = ["#cases", "#proofs", "#try", "send", "#proofs", "#secret", "#budget", "#killed", "pause"]
    check("Tab goes skip link, menu, the button that sends, the link to the proofs, cases, pause", [w for w in seen if w in way][:len(way)] == way, seen)
    check("every stop on the way has a visible ring", not ringless, ringless)
    page.evaluate("scrollTo(0, 0)")
    page.focus(".tabs a[href='#budget']")
    page.keyboard.press("Enter")
    check("Enter on a tab opens its case", shown(page)["id"] == "budget", shown(page))
    page.focus(".pause")
    page.keyboard.press("Enter")
    place = "document.querySelector('.tabs a[aria-current]').style.getPropertyValue('--p')"
    held = page.evaluate(place)
    run(page, 0.5)
    check("Enter on Pause stops the film", page.inner_text(".pause") == "Play" and page.evaluate(place) == held, page.evaluate(place))
    page.keyboard.press("Enter")
    run(page, 1.5)
    check("and plays it again", page.inner_text(".pause") == "Pause" and page.evaluate(place) != held, page.evaluate(place))
    page.focus("#budget-record > .raw > summary")
    page.keyboard.press("Enter")
    check("Enter unfolds a recorded case", page.locator("#budget-record pre.request").is_visible())
    page.focus("#budget-record .kept summary")
    page.keyboard.press("Enter")
    check("Enter opens the whole audit row", page.locator("#budget-record pre.row").is_visible())
    page.context.close()


IMG, LINK = ".table img", "#shot-requests"


def there(page):
    """Where the picture in the viewer lies, once it has arrived."""
    page.evaluate("Promise.all(document.querySelector('.table img').getAnimations().map((a) => a.finished))")
    return page.locator(IMG).bounding_box()


def click_link(page):
    page.evaluate("document.querySelector('%s').scrollIntoView({behavior: 'instant', block: 'center'})" % LINK)
    page.wait_for_timeout(100)
    page.wait_for_function("() => !document.querySelector('%s').closest('.waits-below') && document.querySelector('.shots').getAnimations().length === 0" % LINK)  # it has settled: a link that still moves makes Playwright scroll the page to and fro
    page.locator(LINK).click()
    page.wait_for_function("() => document.querySelector('%s').complete" % IMG)


LEDGER = """() => { const marks = [...document.querySelectorAll('.marks li')], in_sight = marks.filter((e) => !e.classList.contains('waits'));
    return {counts: Object.fromEntries([...document.querySelectorAll('.ledger [data-count]')].map((e) => [e.dataset.count, Number(e.textContent)])), came: in_sight.map((e) => e.dataset.kind),
            lit: [...document.querySelectorAll('.ledger .now')].map((e) => e.dataset.kind).join(' '), columns: [...document.querySelectorAll('.ledger tr:first-child > *')].map((e) => Math.round(e.getBoundingClientRect().left)).join(' '),
            height: document.documentElement.scrollHeight}; }"""


def board(browser, url, problems):
    """The table counts the requests of the recording up once, in their order, when it comes into sight: in under five seconds,
    so that it needs no button that stops it (WCAG 2.2.2). Then it stands as the page was written, and nothing around it moves."""
    came = re.findall(r'<li(?: class="no")? data-kind="(\d+)"></li>', (DIST / "index.html").read_text())
    whole = {kind: came.count(kind) for kind in came}
    for width, height in ((1280, 800), (375, 812), (320, 640)):
        page = opened(browser, url, problems, viewport={"width": width, "height": height})
        run(page, 2)
        start = page.evaluate(LEDGER)
        check("the table waits until it is in sight at %d px" % width, start["came"] == [] and not any(start["counts"].values()), start)
        page.evaluate("document.querySelector('.ledger').scrollIntoView({block: 'center', behavior: 'instant'})")
        page.wait_for_timeout(300)
        seen = []
        for _ in range(120):
            run(page, 0.1)
            if not seen and not page.evaluate(LEDGER)["came"]:
                continue  # that it is in sight is told by the browser's own clock, which is slow here
            seen.append(page.evaluate(LEDGER))
            if len(seen) == 32:
                picture(page, "board-%d-counts" % width)
            if seen[-1]["came"] == came and not seen[-1]["lit"]:
                break
        end = seen[-1]
        check("every request comes in, in the order of the recording, at %d px" % width, all(s["came"] == came[:len(s["came"])] for s in seen) and end["came"] == came, end)
        check("the figures are those of the marks in sight at %d px" % width, all(s["counts"] == {kind: s["came"].count(kind) for kind in whole} for s in seen), [s["counts"] for s in seen][-3:])
        check("the row that a request belongs to lights up at %d px" % width, all(s["lit"] == (s["came"][-1] if s["came"] else "") for s in seen[:-1]), [(s["lit"], len(s["came"])) for s in seen])
        check("it is over in under five seconds, and every figure is the one the page was written with, at %d px" % width, len(seen) * 0.1 < 5 and end["counts"] == whole and not end["lit"], (len(seen), end))
        check("the page and its columns do not move meanwhile at %d px" % width, len({(s["height"], s["columns"]) for s in [start, *seen]}) == 1, {(s["height"], s["columns"]) for s in seen})
        run(page, 4)
        check("and then it stands at %d px" % width, page.evaluate(LEDGER) == end, page.evaluate(LEDGER))
        picture(page, "board-%d-end" % width)
        if width == 1280:
            kind = next(k for k in came if k != "200")
            page.locator(".marks .no").first.hover()
            check("a pointer on a mark shows the row it belongs to", page.evaluate(LEDGER)["lit"] == kind, page.evaluate(LEDGER))
            page.mouse.move(2, 2)
            check("and lets it go", page.evaluate(LEDGER)["lit"] == "", page.evaluate(LEDGER))
        page.context.close()

    for how, options in (("with reduced motion", {"reduced_motion": "reduce"}), ("without JavaScript", {"java_script_enabled": False, "scene": False})):
        page = opened(browser, url, problems, **options)
        page.locator(".ledger").scroll_into_view_if_needed()
        counts = [int(n) for n in page.locator(".ledger .came b").all_inner_texts()]
        check("%s the table stands complete" % how, counts == [whole[kind] for kind in ("200", "451", "402", "410")] and page.locator(".marks .waits").count() == 0, counts)
        page.click("#dashboard .deeper > summary")
        check("%s the single requests unfold" % how, page.locator("#dashboard .list tbody tr").filter(visible=True).count() == len(came))
        page.context.close()


def is_open(page):
    return page.evaluate("document.querySelector('.viewer').open")


def closed(page):
    page.wait_for_function("() => !document.querySelector('.viewer').open && !history.state")


def viewer(browser, url, problems):
    """The pictures of the dashboard open over the page, whole or closer, and leave the reader where they were."""
    for width, height in ((1440, 900), (768, 1024), (375, 812), (320, 640)):
        page = opened(browser, url, problems, viewport={"width": width, "height": height})
        click_link(page)
        before, box, room = page.evaluate("scrollY"), there(page), page.locator(".table").bounding_box()
        check("the picture opens over the page at %d px" % width, is_open(page) and page.url == url, page.url)
        check("and is at least 80%% of its size in the dashboard at %d px" % width, box["width"] >= 0.8 * 1036, box)
        small = page.evaluate("""() => [...document.querySelectorAll('.viewer button')].map((e) => [e.textContent.trim() || e.getAttribute('aria-label'), e.getBoundingClientRect()])
            .filter(([, r]) => r.height < 44 || r.width < 44 || r.left < 0 || r.right > innerWidth || r.top < 0 || r.bottom > innerHeight).map(([t]) => t)""")
        check("its buttons are on the screen and at least 44 px at %d px" % width, not small, small)
        picture(page, "viewer-%d" % width)
        page.click("[data-zoom=fit]", force=True)  # where all of it is there already, the button is off
        run(page, 0.4)
        box = there(page)
        inside = box["x"] >= room["x"] and box["x"] + box["width"] <= room["x"] + room["width"] + 1 and box["y"] >= room["y"] and box["y"] + box["height"] <= room["y"] + room["height"] + 1
        check("'Whole picture' shows all of it at %d px" % width, inside, (box, room))
        page.click("[data-zoom=in]")
        run(page, 0.4)
        check("'Zoom in' brings it closer at %d px" % width, there(page)["width"] > box["width"] * 1.4, there(page))
        page.click(".viewer .close")
        closed(page)
        check("'Close' returns to the same place at %d px" % width, page.evaluate("scrollY") == before, page.evaluate("scrollY"))
        page.context.close()


def zoom(browser, url, problems):
    """Everything that moves the picture in the viewer, and every way out of it."""
    page = opened(browser, url, problems, viewport={"width": 1440, "height": 900})
    run(page, 1)
    click_link(page)
    home = there(page)
    stands = "document.querySelector('.case.on').id + ' ' + document.querySelector('.tabs a[aria-current]').style.getPropertyValue('--p')"
    film = page.evaluate(stands)

    # the point under the pointer stays there while the picture grows
    at = (home["x"] + home["width"] * 0.8, home["y"] + home["height"] * 0.7)
    page.mouse.click(*at)
    run(page, 0.4)
    near = there(page)
    moved = max(abs((at[0] - near["x"]) / near["width"] - 0.8), abs((at[1] - near["y"]) / near["height"] - 0.7))
    check("a click brings that point closer", near["width"] > home["width"] * 1.5 and moved < 0.01, (home, near))
    picture(page, "viewer-near")
    page.mouse.move(700, 450)
    page.mouse.down()
    page.mouse.move(800, 480, steps=4)
    page.mouse.up()
    held = there(page)
    check("a mouse drags the picture", abs(held["x"] - near["x"] - 100) < 2 and abs(held["y"] - near["y"] - 30) < 2 and held["width"] == near["width"], (near, held))
    page.mouse.click(700, 450)
    run(page, 0.4)
    check("another click shows it as before", abs(there(page)["width"] - home["width"]) < 1, there(page))
    page.keyboard.down("Control")
    page.mouse.wheel(0, -40)
    page.keyboard.up("Control")
    page.wait_for_timeout(100)
    check("a pinch on a touchpad brings it closer", there(page)["width"] > home["width"] * 1.2, there(page))
    page.click("[data-shot=shot-overview]")
    check("the other picture is one press away", "dashboard-overview" in page.get_attribute(IMG, "src") and page.get_attribute("[data-shot=shot-overview]", "aria-pressed") == "true")
    check("and has its own caption", page.inner_text(".says").startswith("The overview,"),page.inner_text(".says"))
    picture(page, "viewer-overview")
    page.go_back()
    closed(page)
    check("Back closes it and stays on the page", page.url == url and page.evaluate("scrollY") > 1000, page.url)
    check("and the film on the first screen does not start again", page.evaluate(stands) == film and not film.endswith(" 0"), (film, page.evaluate(stands)))
    page.go_forward()
    page.wait_for_function("() => document.querySelector('.viewer').open")
    page.mouse.click(700, there(page)["y"] - 40)
    check("a click beside the picture closes it", not is_open(page))
    closed(page)

    # the same with the keyboard alone
    page.focus(LINK)
    page.keyboard.press("Enter")
    home = there(page)
    check("Enter opens it", is_open(page))
    page.keyboard.press("+")
    page.keyboard.press("+")
    run(page, 0.4)
    near = there(page)
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowRight")
    page.wait_for_timeout(500)
    check("+ brings it closer and the arrows move it", near["width"] > home["width"] * 2 and there(page)["x"] < near["x"] and there(page)["y"] < near["y"], (near, there(page)))
    stops = []
    for _ in range(8):
        page.keyboard.press("Tab")
        stops.append(page.evaluate("document.activeElement.closest('.viewer') !== null || document.activeElement === document.body"))
    check("Tab stays in the viewer", all(stops), stops)
    page.keyboard.press("Escape")
    closed(page)
    check("Escape closes it, and the focus is back on the picture", page.evaluate("'#' + document.activeElement.id") == LINK, page.evaluate("document.activeElement.outerHTML.slice(0, 80)"))
    page.context.close()

    # two fingers
    page = opened(browser, url, problems, viewport={"width": 375, "height": 812}, has_touch=True, is_mobile=True)
    click_link(page)
    home, line = there(page), page.context.new_cdp_session(page)
    for kind, apart in (("touchStart", 60), ("touchMove", 90), ("touchMove", 120), ("touchEnd", 0)):
        line.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [{"x": 187 - apart / 2, "y": 400, "id": 0}, {"x": 187 + apart / 2, "y": 400, "id": 1}] if apart else []})
    page.wait_for_timeout(100)
    near = there(page)
    check("two fingers bring the picture closer, not the page", near["width"] > home["width"] * 1.5 and page.evaluate("visualViewport.scale") == 1, (home, near))
    page.context.close()


def stills(browser, url, problems):
    """The picture that goes with a link to the page."""
    sys.path.insert(0, str(SITE))
    import build
    folder = SITE / "stills" / build.newest(SITE / "recordings")
    folder.mkdir(parents=True, exist_ok=True)
    # A link is shown some 500 px wide, so the picture is taken of a window of 900 px and enlarged, and one short line stands in
    # for the first sentence, which nobody could read at that size. Everything else is the page as it is
    page = opened(browser, url, problems, viewport={"width": 900, "height": 760}, device_scale_factor=4 / 3, reduced_motion="reduce")
    page.evaluate("""() => { for (const part of ['.hands', '.dock', '.note', '.pace', '.top nav']) document.querySelector(part).hidden = true;
        const set = (part, styles) => Object.assign(document.querySelector(part).style, styles);
        document.querySelector('.lede').textContent = 'Open-source, self-hosted LLM gateway';
        set('.hero', {minHeight: '472px', paddingTop: '62px'});
        set('.copy', {gap: '8px'});
        set('.lede', {fontSize: '34px', lineHeight: '1.25'});
        set('.stage', {height: '250px', marginTop: '6px'}); // the whole scene at its end, down to the reason of the refusal
        document.querySelector('.stage').style.setProperty('--disc', '124px'); }""")
    page.wait_for_timeout(300)
    run(page, 1.5)
    path = folder / "card-1200x630.jpg"
    page.screenshot(path=str(path), clip={"x": 0, "y": 0, "width": 900, "height": 472.5}, type="jpeg", quality=90, animations="disabled", timeout=60_000)
    print("made", path.relative_to(SITE), "%d KB" % (path.stat().st_size // 1000))
    page.context.close()


def light(browser, url, problems):
    """The light round the makers' portraits: it goes round once when they come into sight, in under five seconds (WCAG 2.2.2),
    and on and on only under a pointer. With reduced motion it stands. And below the first screen nothing else plays by itself."""
    turning = "[...document.querySelectorAll('.face')].map((e) => e.getAnimations().filter((a) => a.animationName).map((a) => [a.animationName, a.playState, a.effect.getComputedTiming().endTime]))"
    for how, options in (("", {}), ("with reduced motion ", {"reduced_motion": "reduce"})):
        page = opened(browser, url, problems, viewport={"width": 1280, "height": 900}, **options)
        before = page.evaluate(turning)
        page.evaluate("document.querySelector('.makers').scrollIntoView({block: 'center', behavior: 'instant'})")
        page.wait_for_timeout(500)
        now = page.evaluate(turning)
        check("%sthe light round the portraits %s" % (how, "stands" if how else "waits until it is in sight, and then goes round once in under five seconds"),
              not any(before) and (not any(now) if how else all(len(a) == 1 and a[0][0] == "orbit" and a[0][1] == "running" and a[0][2] < 5000 for a in now)), (before, now))
        picture(page, "light%s" % ("-still" if how else ""))
        page.locator(".makers li").first.hover()
        page.wait_for_timeout(200)
        names = [[a[0] for a in face] for face in page.evaluate(turning)]
        check("%sunder a pointer %s" % (how, "it stands too" if how else "it goes on round the portrait of that card alone"), names[0] == ([] if how else ["spin"]) and "spin" not in names[1], names)
        endless = page.evaluate("""() => document.getAnimations().filter((a) => a.playState === 'running' && a.timeline instanceof DocumentTimeline && !(a.effect.getComputedTiming().endTime <= 5000))
            .map((a) => a.animationName + ' ' + a.effect.target.className).filter((name) => !name.startsWith('spin face'))""")
        check("%snothing else below the first screen moves by itself for more than five seconds" % how, not endless and page.locator("canvas").count() == 1, endless)
        page.context.close()


def scrolling(browser, url, problems):
    """Below the scene each part settles into its place like a feather when it comes into sight, once and in its own time, whatever
    the wheel does. With reduced motion everything is simply there."""
    page = opened(browser, url, problems, viewport={"width": 1280, "height": 1000})
    look = """(part) => { const e = document.querySelector(part), style = getComputedStyle(e); return {opacity: Number(style.opacity), place: style.translate, plays: e.getAnimations().length, waits: e.matches('.waits-below')}; }"""
    for part in (".risks li", ".makers li"):  # the makers: he saw them come up with a jerk on 1 January 2027
        before = page.evaluate(look, part)
        page.evaluate("(part) => document.querySelector(part).scrollIntoView({block: 'center', behavior: 'instant'})", part)
        steps = []
        for _ in range(60):
            steps.append(page.evaluate(look, part))
            if steps[-1]["opacity"] == 1 and not steps[-1]["plays"]:
                break
            page.wait_for_timeout(50)
        light = [s["opacity"] for s in steps]
        check("%s waits below the screen, comes up softly and then stands in its place" % part, before["waits"] and before["opacity"] == 0 and sum(0 < x < 1 for x in light) >= 3
              and light == sorted(light) and light[-1] == 1 and steps[-1]["place"] in ("none", "0px") and not steps[-1]["waits"], (before, light, steps[-1]))
    passed = page.evaluate("[...document.querySelectorAll('.waits-below')].filter((e) => e.getBoundingClientRect().bottom < 0).length")
    check("what a jump has passed over does not wait for the way back", passed == 0, passed)
    page.evaluate("() => document.querySelector('.risks li').scrollIntoView({block: 'center', behavior: 'instant'})")
    page.wait_for_timeout(100)
    picture(page, "scrolled-risks")
    page.context.close()
    page = opened(browser, url, problems, viewport={"width": 1280, "height": 1000})
    page.evaluate("() => document.querySelector('.count').scrollIntoView({block: 'end', behavior: 'instant'})")
    page.wait_for_timeout(300)
    drawing = page.evaluate("document.querySelector('.barbs').matches('.undrawn')")
    for _ in range(100):  # 2.4 s, and longer where few frames are drawn
        page.wait_for_timeout(100)
        if not page.evaluate("document.querySelector('.barbs').matches('.undrawn')"):
            break
    ring = page.evaluate("() => { const line = getComputedStyle(document.querySelector('.barbs mask circle:not(.faint)')); return [document.querySelector('.barbs').matches('.undrawn'), line.strokeDashoffset, line.strokeDasharray]; }")
    check("the ring of the planted bugs draws itself once it is in sight, and then it is whole", drawing and ring == [False, "0px", "none"], (drawing, ring))
    page.evaluate("() => scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})")
    for _ in range(100):  # a busy machine draws few frames, and the page hears of what is in sight with a frame
        page.wait_for_timeout(100)
        if page.evaluate("!document.querySelector('.waits-below') && !document.querySelector('.maat').getAnimations().length"):
            break
    waits = page.evaluate("[...document.querySelectorAll('.waits-below')].map((e) => e.className + ' ' + e.textContent.trim().slice(0, 30))")
    check("at the end of the page nothing waits any more", waits == [], waits)
    end = page.evaluate("() => { const mark = document.querySelector('.maat'), box = mark.getBoundingClientRect(); return {opacity: getComputedStyle(mark).opacity, top: box.top, bottom: box.bottom, height: innerHeight}; }")
    check("the mark at the end of the page is there", end["opacity"] == "1" and 0 <= end["top"] and end["bottom"] <= end["height"], end)
    picture(page, "scrolled-end")
    page.context.close()

    page = opened(browser, url, problems, viewport={"width": 1280, "height": 1000}, reduced_motion="reduce")
    waiting = page.evaluate("() => [...document.querySelectorAll('.opening, .risks li, .path, .frame, .panel, .makers li, .maat, .barbs')].filter((e) => getComputedStyle(e).opacity !== '1' || e.matches('.waits-below, .undrawn') || e.getAnimations().length).map((e) => e.className)")
    check("with reduced motion nothing below the scene waits for the scroll", waiting == [], waiting)
    page.context.close()


def files(browser, url, problems):
    """A click on the link under a recorded case saves the file of that case, as it was recorded."""
    folder = SITE / "recordings" / build.newest(SITE / "recordings")
    for script in (True, False):
        page = opened(browser, url, problems, scene=False, java_script_enabled=script)
        for case in CASES:
            page.click("#%s-record > .raw > summary" % case)
            try:
                with page.expect_download(timeout=20_000) as saved:  # long enough also when other groups run beside this one
                    page.click("#%s-record .file a" % case, timeout=15_000)
                got = Path(saved.value.path()).read_bytes()
            except Exception as e:  # noqa: BLE001  a click that lands on something else ends in a timeout
                got = str(e).split("\n")[0]
            check("the file of '%s' is saved as it was recorded, %s JavaScript" % (case, "with" if script else "without"), got == (folder / (case + ".json")).read_bytes(), got if isinstance(got, str) else len(got))
        page.context.close()


def bright(page):
    """How light the corner of the scene is where no word ever stands: 255 is white, and an empty canvas is 0."""
    box = page.locator(".stage").bounding_box()
    drawn = base64.b64encode(page.screenshot(clip={"x": 0, "y": max(box["y"], 0) + 4, "width": 24, "height": 24}, timeout=60_000)).decode()
    return page.evaluate("""async (drawn) => { const picture = await createImageBitmap(new Blob([Uint8Array.from(atob(drawn), (c) => c.charCodeAt(0))])), c = new OffscreenCanvas(24, 24), pen = c.getContext('2d');
        pen.drawImage(picture, 0, 0);
        const dots = pen.getImageData(0, 0, 24, 24).data;
        return dots.reduce((sum, value, i) => sum + (i % 4 === 3 ? 0 : value), 0) / (24 * 24 * 3); }""", drawn)


def turned(browser, url, problems):
    """A machine that cannot keep up: its silk stands still after a while, and it still has to be there when the phone is turned."""
    page = opened(browser, url, problems, viewport={"width": 390, "height": 700})
    before = bright(page)
    for _ in range(150):  # every picture takes a tenth of a second
        page.clock.fast_forward(100)
    for width, height in ((700, 390), (390, 700)):
        page.set_viewport_size({"width": width, "height": height})
        page.wait_for_timeout(400)
        now = bright(page)
        check("on a slow machine the scene is not black after a turn to %d x %d" % (width, height), before > 200 and now > 200, (before, now))
    page.context.close()


def edges(browser, url, problems):
    """What few visitors meet: a script that never comes, paper, colours of one's own, very large text, a very low window."""
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()  # not opened(): this one never gets a file it asks for, and that is the point
    held = []
    page.route("**/live.js", lambda route: held.append(route))
    page.goto(url, wait_until="commit")
    page.wait_for_timeout(4500)
    words = page.evaluate("() => ({paints: performance.getEntriesByType('paint').length, copy: getComputedStyle(document.querySelector('.copy')).visibility, cases: getComputedStyle(document.querySelector('.cases')).visibility})")
    check("a page whose scene never arrives shows its words all the same", held and words["paints"] > 0 and words["copy"] == words["cases"] == "visible", words)
    for route in held:
        route.abort()
    context.close()

    page = opened(browser, url, problems)
    run(page, 3)
    page.evaluate("document.querySelector('.board').scrollIntoView({block: 'center', behavior: 'instant'})")
    page.wait_for_timeout(300)
    run(page, 2)
    count = "() => [...document.querySelectorAll('.ledger [data-count]')].reduce((sum, e) => sum + Number(e.textContent), 0)"
    every = len(re.findall(r'<li(?: class="no")? data-kind=', (DIST / "index.html").read_text()))
    early = page.evaluate(count)
    page.evaluate("dispatchEvent(new Event('beforeprint'))")
    page.emulate_media(media="print")
    page.wait_for_timeout(200)
    seen = page.evaluate("() => [...document.querySelectorAll('.case')].filter((e) => { const s = getComputedStyle(e), h = e.querySelector('h2').getBoundingClientRect(); return s.visibility === 'visible' && s.opacity === '1' && h.height > 10; }).map((e) => e.getBoundingClientRect().top)")
    check("on paper every case stands under the one before, with its heading", len(seen) == len(CASES) and seen == sorted(set(seen)), seen)
    check("and the table stands complete, also where it was still counting", early < every and page.evaluate(count) == every and page.locator(".marks .waits").count() == 0, (early, page.evaluate(count)))
    page.emulate_media(media="screen")
    run(page, 4)
    check("afterwards it stays as it is", page.evaluate(count) == every, page.evaluate(count))
    name = page.evaluate("() => { const e = document.querySelector('.pause'); return [e.textContent.trim(), e.getAttribute('aria-label')]; }")
    check("the button that pauses has a name that begins with the word on it", name[1].startswith(name[0]) and len(name[1]) > len(name[0]), name)
    page.context.close()

    page = opened(browser, url, problems, scene=False, forced_colors="active")
    click_link(page)
    ground = page.evaluate("getComputedStyle(document.querySelector('.viewer')).backgroundColor")
    check("with the reader's own colours the page does not show through the viewer", ground.startswith("rgb(") or ground.endswith(", 1)"), ground)
    page.context.close()

    page = opened(browser, url, problems, scene=False, forced_colors="active", color_scheme="dark")  # dark ones: on white paper a white hairline would prove nothing
    hair = page.evaluate("[getComputedStyle(document.querySelector('.edges')).stroke, getComputedStyle(document.documentElement).backgroundColor]")
    check("with the reader's own colours the edges in the ring of the planted bugs are their paper", hair[0] == hair[1] != "rgb(255, 255, 255)", hair)
    page.context.close()

    for width, height in ((320, 256), (320, 200)):  # a window of 1280 px, enlarged four times
        page = opened(browser, url, problems, scene=False, viewport={"width": width, "height": height})
        click_link(page)
        there(page)
        table, foot = page.locator(".table").bounding_box(), page.locator(".viewer .foot").bounding_box()
        check("in a window of %d x %d the picture keeps its height, and its caption stands under it" % (width, height), table["height"] >= 180 and foot["y"] >= table["y"] + table["height"] - 1, (table, foot))
        page.locator(".viewer .close").click()
        closed(page)
        page.context.close()

    page = opened(browser, url, problems, viewport={"width": 320, "height": 640}, bypass_csp=True)
    out = []
    for i in range(260):  # through all three cases, and once more with the wider letters that a reader may ask for (WCAG 1.4.12)
        if i == 130:
            page.add_style_tag(content="* { line-height: 1.5 !important; letter-spacing: 0.12em !important; word-spacing: 0.16em !important; }")
            page.set_viewport_size({"width": 330, "height": 640})  # the scene measures its places again
            page.wait_for_timeout(200)
        run(page, 0.5)
        out += page.evaluate("() => [...document.querySelectorAll('.asking:not(.dot)')].filter((e) => e.textContent && Number(e.style.opacity) > 0.5 && e.scrollWidth > e.clientWidth).map((e) => [e.textContent, e.scrollWidth, e.clientWidth])")
    check("at 320 px a request fits into its label", not out, out[:3])
    page.context.close()

    for width in (375, 700, 768, 900, 1024, 1280, 1440):
        page = opened(browser, url, problems, viewport={"width": width, "height": 900})
        page.evaluate("document.documentElement.style.fontSize = '200%'")
        run(page, 0.3)
        out = page.evaluate("() => [...document.querySelectorAll('.top a, .made, .tabs a, .pause, .send')].filter((e) => e.checkVisibility()).map((e) => [e.textContent.trim().slice(0, 24), Math.round(e.getBoundingClientRect().left), Math.round(e.getBoundingClientRect().right)]).filter(([, left, right]) => left < 0 || right > innerWidth)")
        check("with the text twice as large the menu and the controls stay on the screen at %d px" % width, not out and page.locator(".top a[href='#try']").is_visible() and wide(page) <= 0, (out, wide(page)))
        if width in (768, 1280):
            picture(page, "large-text-%d" % width)
        page.context.close()

    page = opened(browser, url, problems, viewport={"width": 390, "height": 740}, has_touch=True)
    page.evaluate("getSelection().selectAllChildren(document.querySelector('#secret .intro'))")
    run(page, 25)
    check("a case whose words are selected does not leave", shown(page)["id"] == "secret", shown(page))
    page.evaluate("getSelection().removeAllRanges()")
    run(page, 1)
    check("and leaves when they are let go", shown(page)["id"] == "budget", shown(page))
    page.context.close()

    page = opened(browser, url, problems, viewport={"width": 390, "height": 844}, has_touch=True)
    page.tap("#secret .intro")
    page.evaluate("scrollTo({top: 0, behavior: 'instant'})")
    page.wait_for_timeout(300)
    run(page, 22)
    check("a finger on the words of a case keeps that case, until Play is pressed", shown(page)["id"] == "secret" and page.inner_text(".pause") == "Play", (shown(page)["id"], page.inner_text(".pause")))
    page.context.close()

    page = opened(browser, url, problems, scene=False, permissions=["clipboard-read", "clipboard-write"])
    broad = page.locator(".copier").bounding_box()["width"]
    page.click(".copier")
    page.wait_for_timeout(100)
    check("the button that copies keeps its width when its words change", page.inner_text(".copier") == "Copied" and abs(page.locator(".copier").bounding_box()["width"] - broad) < 1, (broad, page.locator(".copier").bounding_box()["width"]))
    run(page, 2)
    page.click(".copier")
    page.wait_for_timeout(100)
    run(page, 1.5)
    check("a second press on Copy keeps its answer as long as the first", page.inner_text(".copier") == "Copied", page.inner_text(".copier"))
    run(page, 1)
    want = build.newest(SITE / "recordings")
    lines = page.evaluate("navigator.clipboard.readText()").strip().split("\n")
    check("and what is copied are the four commands, whole", page.inner_text(".copier") == "Copy the commands" and lines == ["git clone %s.git" % build.REPO, "cd oxy-llm-gateway", "git checkout -q %s" % want, "docker compose up -d --build --wait"], lines)
    page.context.close()

    for width, height in ((390, 844), (1440, 900)):
        page = opened(browser, url, problems, scene=False, viewport={"width": width, "height": height})
        page.click("#budget-record > .raw > summary")
        page.locator("#budget-record .kept details").filter(has=page.locator(".log")).locator("summary").click()
        page.wait_for_timeout(150)
        seen = page.evaluate("() => { const log = document.querySelector('#budget-record .log'), a = log.getBoundingClientRect(), b = log.querySelector('tr.no').getBoundingClientRect(); return [b.top >= a.top, b.bottom <= a.bottom, log.scrollTop]; }")
        check("the audit log of the budget case opens at the first request that Oxy refused at %d px" % width, seen[0] and seen[1] and seen[2] > 0, seen)
        page.click(".risks li[data-proof=kill] > a")
        page.wait_for_timeout(150)
        marked = page.evaluate("() => ['kill', 'budget'].map((key) => getComputedStyle(document.querySelector(`#proof-${key} th`)).backgroundColor)")
        box = page.locator("#proof-kill th").bounding_box()
        check("the proof that a link from the risks leads to is marked, and not under the menu, at %d px" % width, marked[0] != marked[1] and box["y"] >= page.locator(".top").bounding_box()["height"], (marked, box))
        if width == 390:
            bar = page.evaluate("() => [...document.querySelectorAll('.top nav a')].filter((e) => e.checkVisibility()).map((e) => e.textContent.trim())")
            check("the menu of a phone keeps the proofs, the code and the button", bar == ["Proofs", "GitHub", "Try it"], bar)
        page.context.close()

    # the small things: figures that end in one column, a small button, a link that opens what it leads to, a ring that answers a pointer, a mark that is weighed
    for how, options in (("", {}), ("with reduced motion ", {"reduced_motion": "reduce"})):
        page = opened(browser, url, problems, viewport={"width": 1280, "height": 900}, **options)
        if not how:
            size = page.evaluate("(() => { const r = document.querySelector('.pause').getBoundingClientRect(); return [Math.round(r.width), Math.round(r.height), getComputedStyle(document.querySelector('.pause')).borderRadius]; })()")
            check("the one button that holds what plays is small and round", size == [44, 44, "50%"], size)
            page.click("#secret .small a")
            page.wait_for_function("() => location.hash === '#secret-record'")
            page.wait_for_timeout(500)  # the page hears of its new address a moment after it has it
            check("the link under a case opens its request, its answer and its log", page.locator("#secret-record pre.request").is_visible())
        else:
            ends = page.evaluate("[...document.querySelectorAll('.ledger .came b')].map((e) => Math.round(e.getBoundingClientRect().right))")
            check("the figures of the table end in one column", len(ends) == 4 and len(set(ends)) == 1, ends)
        page.evaluate("document.querySelector('.count').scrollIntoView({block: 'center', behavior: 'instant'})")
        page.wait_for_timeout(300 if how else 1800)  # it has settled
        box = page.locator(".count").bounding_box()
        parts = "['.petals path', '.edges path', '.pearls circle'].map((part) => [...document.querySelectorAll('.barbs ' + part)])"
        page.evaluate("window.own = %s.map((list) => list.map((e) => [e.getAttribute('d'), e.getAttribute('cx'), e.getAttribute('cy')].join()))" % parts)
        for part in (0.16, 0.2, 0.24):
            page.mouse.move(box["x"] + box["width"] * part, box["y"] + box["height"] * 0.72)
            run(page, 0.2)
        run(page, 0.4)
        moved = "%s.map((list, k) => list.filter((e, i) => [e.getAttribute('d'), e.getAttribute('cx'), e.getAttribute('cy')].join() !== own[k][i]).length)" % parts
        leaning = page.evaluate(moved)
        # where the silk has given way: how far the pearls that moved stood from the pointer, and how far they went, in the ring's own 200 by 200
        ways = page.evaluate("""([x, y]) => [...document.querySelectorAll('.barbs .pearls circle')].map((e, i) => { const [, a, b] = own[2][i].split(',').map(Number), c = Number(e.getAttribute('cx')), d = Number(e.getAttribute('cy'));
            return [Math.hypot(a - x, b - y), Math.hypot(c - a, d - b)]; }).filter(([, way]) => way > 0.5)""", [0.24 * 200, 0.72 * 200])
        picture(page, "ring-parted%s" % ("-still" if how else ""))
        if not how:
            check("the silk of the ring gives way where the pointer is, and nowhere else", ways and all(near < 60 for near, _ in ways) and all(way < 15 for _, way in ways), ways)
        page.mouse.move(2, 2)
        run(page, 3.5)
        rests = page.evaluate(moved)
        check("%sthe silk of the ring %s" % (how, "stands still under a pointer" if how else "parts under a pointer, each petal with its edge and its pearl, and closes again when it has gone"),
              leaning == [0, 0, 0] if how else min(leaning) > 2 and rests == [0, 0, 0], (leaning, rests))
        page.evaluate("document.querySelector('.maat').scrollIntoView({block: 'center', behavior: 'instant'})")
        page.wait_for_timeout(400)
        weighed = page.evaluate("document.querySelector('.maat img').classList.contains('weighed')")
        check("%sthe mark at the end %s" % (how, "stands still" if how else "is weighed once when it comes into sight"), weighed != bool(how))
        page.context.close()


def prompts(case):
    """The prompts of a recorded case as the scene shows them: word for word, with the recording's marker where it cut."""
    record = json.loads((SITE / "recordings" / build.newest(SITE / "recordings") / (case + ".json")).read_text())
    asked = [((e["request"]["body"] or {}).get("messages") or [{}])[-1].get("content") for e in record["exchanges"]]
    return [text for text in asked if text]


def gathered(page):
    """What has gathered on the two sides of the ring: what Oxy refused, and what passed."""
    return page.evaluate("""() => ['.no.hot', '.yes'].map((kind) => [...document.querySelectorAll('.stage .asking' + kind)].filter((e) => Number(e.style.opacity) > 0.5 && !e.classList.contains('flies'))
        .map((e) => e.textContent))""")


def sides(case, last=None):
    """The same from the recording, after its first "last" requests."""
    told = list(zip(prompts(case), [s for s, asked in zip(answers(case), asks(case)) if asked]))[:last]
    return [[prompt for prompt, status in told if status >= 400], [prompt for prompt, status in told if status < 400]]


def asks(case):
    """For each exchange of a case whether it is a request of the agent, and not the call of a person."""
    return [e["audit_row"] is not None for e in json.loads((SITE / "recordings" / build.newest(SITE / "recordings") / (case + ".json")).read_text())["exchanges"]]


def crowd(browser, url, problems):
    """One glance says what Oxy stopped and what got through, at any moment: what it refused gathers in front of the ring and
    knocks at it again and again, and what passed gathers at the provider and floats there. Every count is the recording's."""
    page = opened(browser, url, problems)
    lit = "[...document.querySelectorAll('.stage .asking')].filter((e) => Number(e.style.opacity) > 0.02).map((e) => e.textContent)"
    run(page, 0.5)
    check("the page opens with an empty stage and the first request on its way", gathered(page) == [[], []] and page.evaluate(lit) == prompts("secret")[:1], (gathered(page), page.evaluate(lit)))
    page.locator("#secret .intro").hover()  # so that the case stays
    run(page, 14)
    end = gathered(page)
    check("at its end every request of the recording is on its side, each of the refused ones another example", end == sides("secret") and len(set(end[0])) == len(end[0]) >= 3, (end, sides("secret")))
    place = page.evaluate("""() => { const mark = document.querySelector('.stage .asking.hot mark'), all = [...document.querySelectorAll('.stage .asking')];
        return {size: Math.min(...all.map((e) => parseFloat(getComputedStyle(e).fontSize))), mark: [mark.textContent, getComputedStyle(mark).backgroundColor]}; }""")
    check("in letters of 12 px or more, and what the recording cut stays covered by the recording's own marker, on a dark plate",
          place["size"] >= 12 and place["mark"][0].startswith("[cut: ") and place["mark"][1] != "rgba(0, 0, 0, 0)" and "[cut: " in "".join(end[0]), place)

    # what it refused knocks at the ring on its own and never gets in; what passed only floats. And no knock is counted
    spots = """() => { const ring = document.querySelector('.disc').getBoundingClientRect(), x = ring.left + ring.width / 2, y = ring.top + ring.height / 2;
        return {gaps: [...document.querySelectorAll('.stage .asking.hot')].map((e) => { const a = e.getBoundingClientRect(); return Math.hypot(Math.max(a.left, Math.min(x, a.right)) - x, Math.max(a.top, Math.min(y, a.bottom)) - y) - ring.width / 2; }),
                yes: [...document.querySelectorAll('.stage .asking.yes')].map((e) => { const a = e.getBoundingClientRect(); return [a.left, a.top]; }), knock: Number(document.querySelector('.disc').style.getPropertyValue('--knock'))}; }"""
    seen, counts = [], shown(page)
    for _ in range(66):
        run(page, 0.1)
        seen.append(page.evaluate(spots))
    nearest = [min(s["gaps"][i] for s in seen) for i in range(len(end[0]))]
    farthest = [max(s["gaps"][i] for s in seen) for i in range(len(end[0]))]
    check("each refused request knocks at the ring again and is thrown back", all(-1 < near < 20 and far > 40 for near, far in zip(nearest, farthest)), (nearest, farthest))  # seen ten times a second, so the touch itself may fall between two looks
    check("the ring answers a knock", max(s["knock"] for s in seen) > 0.2 and min(s["knock"] for s in seen) < 0.05)
    drift = [max(math.dist(a["yes"][i], b["yes"][i]) for a in seen for b in seen) for i in range(len(end[1]))]
    check("what passed floats in its place", all(1 < way < 24 for way in drift), drift)
    check("and no knock changes a count", shown(page) == counts and gathered(page)[0] == end[0], (counts, shown(page)))
    picture(page, "crowd-secret")
    page.click(".pause")
    held = page.evaluate(spots)
    run(page, 3)
    check("Pause holds all of it", page.evaluate(spots) == held)
    page.context.close()

    # the loop: the number of each request that did not pass, and of the last ones that did, round the count of those before them
    before = "(() => { const e = document.querySelector('.stage .more'); return Number(e.style.opacity) > 0.5 ? Number(e.textContent) : 0; })()"
    page = opened(browser, url + "#budget", problems)
    met = []
    for n in range(36):  # while the loop runs
        run(page, 0.25)
        met.append((n, page.evaluate(before), gathered(page)[1]))
    check("in a loop those that passed follow one another, without a gap", any(early for _, _, early in met) and all([int(x) for x in early] == list(range(int(early[0]), int(early[0]) + len(early))) for _, _, early in met if early), met[-3:])
    check("and the count tells how many went before the ones in sight", any(count for _, count, _ in met) and all(abs(int(early[0]) - count - 1) <= 1 for _, count, early in met if early and count), [(n, count, early[:1]) for n, count, early in met if count][:12])
    run(page, 6.8)
    end = gathered(page)
    check("it ends with the number of each request that did not pass and of the last ten that did, and the two counts make up all that passed",
          end == [[str(n) for n in range(NO, ALL + 1)], [str(n) for n in range(NO - 10, NO)]] and page.evaluate(before) + 10 == NO - 1, (end, page.evaluate(before)))
    page.context.close()

    for width, height in ((1280, 800), (390, 844), (390, 664), (320, 640)):
        page = opened(browser, url + "#killed", problems, viewport={"width": width, "height": height}, reduced_motion="reduce")
        whole = gathered(page)
        check("with reduced motion a case stands at its end with both sides filled at %d x %d" % (width, height), whole[0] and whole[1] and all(set(a) <= set(b) for a, b in zip(whole, sides("killed"))), whole)
        for _ in range(3):
            page.click(".send")
        check("by hand: what passed is at the provider at once at %d x %d" % (width, height), gathered(page)[0] == [] and gathered(page)[1] == whole[1], gathered(page))
        for _ in range(CASES["killed"][1] - 3):
            page.click(".send")
        check("and after the stop the next steps are in front of the ring at %d x %d" % (width, height), gathered(page) == whole and shown(page)["told"], gathered(page))
        page.click(".tabs a[href='#budget']")
        page.click(".send")
        many = gathered(page)
        check("a loop by hand ends with every request of the recording on its side at %d x %d" % (width, height), many[0] == [str(n) for n in range(NO, ALL + 1)] and len(many[1]) >= 6
              and many[1] == [str(n) for n in range(NO - len(many[1]), NO)] and page.evaluate(before) + len(many[1]) == NO - 1, (many, page.evaluate(before)))
        fits = page.evaluate(COVERED)
        check("and none covers a word of the scene, the ring or another one at %d x %d" % (width, height), not fits, fits)
        page.context.close()


# How deep any two requests that can be seen lie in each other, in pixels. Two round ones touch where their middles are closer than their size
TOUCH = """() => { const all = [...document.querySelectorAll('.stage .crowd .asking')].filter((e) => Number(e.style.opacity) > 0.35).map((e) => [e.textContent, e.getBoundingClientRect()]), out = [];
    all.forEach(([one, a], i) => all.slice(0, i).forEach(([other, b]) => {
        const deep = a.width < 40 && b.width < 40 ? (a.width + b.width) / 2 - Math.hypot(a.left + a.width / 2 - b.left - b.width / 2, a.top + a.height / 2 - b.top - b.height / 2)
            : Math.min(Math.min(a.right, b.right) - Math.max(a.left, b.left), Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
        if (deep > 1.5) out.push([other, one, Math.round(deep)]); }));
    return out; }"""


def apart(browser, url, problems):
    """No request ever lies on another one, on its way as little as at rest. And a frame costs little: nothing makes the browser
    lay out the page again while the scene only moves, and what is not on the stage is no layer."""
    for width, height in ((1280, 800), (390, 844), (320, 640)):
        for case, seconds in (("secret", 18), ("budget", 17), ("killed", 20)):
            page, met = opened(browser, url + "#" + case, problems, viewport={"width": width, "height": height}), []
            for n in range(seconds * 10):
                run(page, 0.1)
                met += [(n / 10, *pair) for pair in page.evaluate(TOUCH)]
            check("no two requests of '%s' lie on each other at %d x %d" % (case, width, height), not met, met[:4])
            page.context.close()
    page = opened(browser, url + "#budget", problems)
    page.click(".send")
    met = []
    for n in range(170):
        run(page, 0.1)
        met += [(n / 10, *pair) for pair in page.evaluate(TOUCH)]
    check("nor do those of a loop that the visitor starts", not met, met[:4])
    page.click(".tabs a[href='#budget']")
    run(page, 17)  # its last answer is there, and only the drifting goes on
    cost = page.context.new_cdp_session(page)
    cost.send("Performance.enable")
    laid = lambda: {m["name"]: m["value"] for m in cost.send("Performance.getMetrics")["metrics"]}["LayoutCount"]
    before = laid()
    run(page, 1)
    check("the browser does not lay out the page again in each frame", laid() - before < 6, laid() - before)
    layers = page.evaluate("[...document.querySelectorAll('.stage .asking')].filter((e) => getComputedStyle(e).willChange !== 'auto').length")
    check("and only the requests on the stage are layers", 10 <= layers < 20, layers)
    page.context.close()


def stays(browser, url, problems):
    """What has come to rest on its side stays there until the case is over, also on a phone and on a low laptop screen: a refusal
    that fades away looks as if it had been forgotten (Vladimir, 1 January 2027). In a loop that holds for what was refused, since
    the chips of what passed go on into their number."""
    rests = """() => [...document.querySelectorAll('.stage .crowd .asking')].map((e, i) => [i, e.textContent, e.classList.contains('no') && e.classList.contains('hot'),
        Number(e.style.opacity), e.classList.contains('flies')]).filter((x) => x[1][0] !== '+')"""
    for width, height in ((1440, 900), (1280, 720), (1024, 640), (768, 1024), (390, 844), (375, 667), (360, 640), (320, 640)):
        for case, seconds in (("secret", 16), ("budget", 17), ("killed", 18)):
            page = opened(browser, url + "#" + case, problems, viewport={"width": width, "height": height})
            there, gone = {}, []
            for n in range(seconds * 5):
                run(page, 0.2)
                seen = page.evaluate(rests)
                for i, text, refused, shows, flies in seen:
                    if shows > 0.9 and not flies and (refused or case != "budget"):
                        there[i] = text
                    elif i in there and shows < 0.8:
                        gone.append((n / 5, there.pop(i)))
            check("in '%s' nothing that has come to its side goes away again at %d x %d" % (case, width, height), not gone, gone[:4])
            refusals, all_of_them = sum(refused and shows > 0.9 for _, _, refused, shows, _ in seen), sum(status >= 400 for status in answers(case))
            check("and every refusal is there at the end", refusals == all_of_them, (refusals, all_of_them))
            page.context.close()


GROUPS = {"crowd": crowd, "apart": apart, "stays": stays, **{str(size[0]): partial(layout, [size]) for size in SIZES}, "edges": edges, "turned": turned, "files": files, "noscript": no_script, "nowebgl": no_webgl, "lost": lost, "playing": playing, "hand": hand, "address": address, "keyboard": keyboard, "still": still, "board": board, "viewer": viewer, "zoom": zoom, "light": light, "scrolling": scrolling}


def main():
    names = sys.argv[1:] or list(GROUPS)
    if names[0] == "serve":
        serve("0.0.0.0", int(names[1]))
        while True:
            time.sleep(3600)
    from playwright.sync_api import sync_playwright
    SHOTS.mkdir(exist_ok=True)
    problems, url = [], serve()
    check("dist/_headers is there and sets a policy", any(k == "Content-Security-Policy" for k, _ in site_headers()))
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage", "--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
        for name in names:
            {**GROUPS, "stills": stills}[name](browser, url, problems)
        browser.close()
    check("no error, no blocked and no missing file", not problems, sorted(set(problems)))
    print("%d failed" % len(failures) if failures else "all checks passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
