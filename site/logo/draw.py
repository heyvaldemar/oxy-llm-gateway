#!/usr/bin/env python3
"""draw.py - the logo of Oxy: a feather bent into an O.

It is the feather of Maat. In the Egyptian Book of the Dead a heart is weighed against it, the
weighing decides who may pass, and the verdict is written down. The feather is drawn barb by
barb from a formula, so it can be made again in any size:

    docker run --rm --network none -v "$PWD/site:/site" oxyshow-camera python3 /site/logo/draw.py

Writes src/icon.png (the menu and the browser's tab), src/icon-180.png (the home screen of
a phone) and src/mark.webp (the ring of the scene, and the end of the page). With the word "large"
it writes files for other uses to dist-shots/ instead: the mark alone, and the mark with the name
for a light and for a dark ground.
"""
import base64
import math
import random
import sys
from pathlib import Path

SITE = Path(__file__).resolve().parents[1]

# from the cool colours of a request to the warm ones of a refusal
COLOURS = [(0, "19c8ff"), (.26, "2f6bff"), (.5, "7a3cf8"), (.74, "ff3a86"), (1, "ffa53a")]
START, SWEEP = 28, 432   # degrees: where the quill begins, and how far round the feather goes
BEGIN = .02              # the bare quill, as a share of the length
OVER = .6                # from here on the feather lies on its own beginning
OPENING = 14.6           # the radius of the round opening, in a drawing of 64 by 64
BARBS, PARTS = 1000, 9
LOCKS = (.43, .64)       # where the outer vane parts


def colour(s, v, tone, side):
    """The colour at share s of the length and share v of a barb. tone makes one barb lighter or darker than the next."""
    t = min(max(s * .92 + .05 * v, 0), 1)
    light = tone + .16 * (v - .45) + (.1 if side > 0 else -.03)
    (a, one), (b, two) = next(pair for pair in zip(COLOURS, COLOURS[1:]) if t <= pair[1][0])
    one, two = ([(int(c[i:i + 2], 16) / 255) ** 2 for i in (0, 2, 4)] for c in (one, two))
    rgb = [math.sqrt(p + (q - p) * (t - a) / (b - a)) for p, q in zip(one, two)]
    rgb = [c + (1 - c) * light if light > 0 else c * (1 + light) for c in rgb]
    return "#%02x%02x%02x" % tuple(round(255 * min(max(c, 0), 1)) for c in rgb)


def ease(k, power=.8):
    return math.sin(min(max(k, 0), 1) * math.pi / 2) ** power


def radius(s):
    """The shaft is a circle, and towards its end it comes down to the edge of the opening."""
    k = min(max((s - OVER) / (1 - OVER), 0), 1)
    return 20.4 - 5.6 * k * k * (3 - 2 * k)


def at(s):
    """A point of the shaft, and the direction away from the centre."""
    a, r = math.radians(START + SWEEP * s), radius(s)
    return 32 + r * math.cos(a), 32 + r * math.sin(a), math.cos(a), math.sin(a)


def width(s, side):
    """How far a vane reaches from the shaft: outwards (side 1), or inwards as far as the opening."""
    first = s - BEGIN - .036
    if side > 0:
        return (29.8 - radius(min(s, OVER))) * ease(first / .22) * ease((1 - s) / (1 - OVER), 1.05)
    return (radius(s) - OPENING) * ease(first / .06, .6)


def strip(a, b, wide):
    """A band along the shaft from a to b."""
    one, two = [], []
    for i in range(161):
        s = a + (b - a) * i / 160
        x, y, nx, ny = at(s)
        one.append("%.3f %.3f" % (x + nx * wide(s), y + ny * wide(s)))
        two.append("%.3f %.3f" % (x - nx * wide(s), y - ny * wide(s)))
    return "M%sz" % "L".join(one + two[::-1])


def feather():
    """The drawing, as the inside of an SVG of 64 by 64."""
    rnd, barbs = random.Random(4), []
    waves = [(rnd.uniform(110, 1000), rnd.uniform(0, 6.3), rnd.uniform(.01, .03)) for _ in range(14)]
    for side in (-1, 1):
        cuts = [BEGIN, *(LOCKS if side > 0 else ()), 1.02]
        for i in range(BARBS):
            s = BEGIN + (1 - BEGIN) * i / (BARBS - 1)
            lock = next(n for n in range(len(cuts) - 1) if s <= cuts[n + 1])
            middle, half = (cuts[lock] + cuts[lock + 1]) / 2, (cuts[lock + 1] - cuts[lock]) / 2
            off = (s - middle) / half if side > 0 else 0   # the barbs of one lock lean towards its middle
            tone = sum(h * math.sin(f * s + o + side) for f, o, h in waves)
            line = []
            for j in range(PARTS + 1):
                v = j / PARTS
                ss = min(s + .06 * v ** 1.25 * (1 - .55 * s) - off * half * .055 * v ** 2, 1)
                x, y, nx, ny = at(ss)
                reach = width(ss, side) * v * (1 - .05 * max(off, 0) ** 6)
                line.append((x + nx * side * reach, y + ny * side * reach, v))
            thick = math.dist(at(s)[:2], at(min(s + (1 - BEGIN) / BARBS, 1))[:2]) * 1.15 + .12
            for (x0, y0, v0), (x1, y1, v1) in zip(line, line[1:]):
                dx, dy = x1 - x0, y1 - y0
                far = math.hypot(dx, dy)
                if far < 1e-4:
                    continue
                px, py, ex, ey = -dy / far, dx / far, dx / far * .05, dy / far * .05
                a, b = thick * (1 - .55 * v0 ** 3), thick * (1 - .55 * v1 ** 3)
                barbs.append((s, '<path fill="%s" d="M%.3f %.3fL%.3f %.3fL%.3f %.3fL%.3f %.3fz"/>' % (
                    colour(s, (v0 + v1) / 2, tone, side), x0 + px * a - ex, y0 + py * a - ey, x1 + px * b + ex, y1 + py * b + ey,
                    x1 - px * b + ex, y1 - py * b + ey, x0 - px * a - ex, y0 - py * a - ey)))
    # the shaft is cut out of the vanes, so the ground shows through; the end of the feather
    # lies on its beginning, with a thin line of ground around it
    slim = lambda s: (.6 * (1 - s) ** .6 + .03) * min(1, (s / BEGIN) ** .5)
    edge = [[], []]
    for i in range(121):
        s = .76 + .24 * i / 120
        x, y, nx, ny = at(s)
        for side in (0, 1):
            reach = width(s, 1 - 2 * side) * (1 - 2 * side)
            edge[side].append("%.3f %.3f" % (x + nx * reach, y + ny * reach))
    halo = '<path stroke="#000" stroke-width="1.300" stroke-linejoin="round" d="M%sz"/>' % "L".join(edge[0] + edge[1][::-1])
    layer = lambda name, holes, paths: '<mask id="%s"><path fill="#fff" d="M-9-9h82v82h-82z"/>%s</mask><g mask="url(#%s)">%s</g>' % (name, holes, name, "".join(paths))
    return (layer("below", '<path d="%s"/>' % strip(BEGIN * .5, OVER + .05, slim) + halo, [p for s, p in barbs if s < OVER])
            + layer("above", '<path d="%s"/>' % strip(OVER - .05, .97, slim), [p for s, p in barbs if s >= OVER]))


def main(large):
    from playwright.sync_api import sync_playwright
    font = "@font-face{font-family:A;src:url(data:font/woff2;base64,%s);font-weight:100 900}" % base64.b64encode((SITE / "src/fonts/archivo.woff2").read_bytes()).decode()
    with sync_playwright() as p:
        chrome = p.chromium.launch(args=["--disable-dev-shm-usage"])
        page = chrome.new_page()

        def save(name, body, wide, high, ground="transparent"):
            page.set_viewport_size({"width": wide, "height": high})
            page.set_content('<style>%s body{margin:0;height:%dpx;display:flex;align-items:center;justify-content:center;background:%s}</style>%s' % (font, high, ground, body))
            # the picture is cut to the drawing, with the same margin on every side
            page.evaluate("""() => document.fonts.ready.then(() => { for (const svg of document.querySelectorAll('svg')) {
                const b = svg.firstChild.getBBox(), side = Math.max(b.width, b.height) * 1.03;
                svg.setAttribute('viewBox', [b.x + b.width / 2 - side / 2, b.y + b.height / 2 - side / 2, side, side].join(' ')); } })""")
            picture = page.screenshot(omit_background=True)
            if name.suffix == ".webp":   # a quarter of the size of the same PNG. The browser itself writes it
                picture = base64.b64decode(page.evaluate("""async (png) => { const img = new Image(); img.src = 'data:image/png;base64,' + png; await img.decode();
                    const c = document.createElement('canvas'); c.width = img.width; c.height = img.height; c.getContext('2d').drawImage(img, 0, 0);
                    return c.toDataURL('image/webp', 0.92).split(',')[1]; }""", base64.b64encode(picture).decode()))
            name.write_bytes(picture)

        mark = lambda px: '<svg width="%d" height="%d" viewBox="0 0 64 64"><g>%s</g></svg>' % (px, px, feather())
        if not large:
            save(SITE / "src/icon.png", mark(128), 128, 128)
            save(SITE / "src/icon-180.png", mark(144), 180, 180, "#fff")
            save(SITE / "src/mark.webp", mark(384), 384, 384)   # the ring of the scene, and the mark where the end of the page says what it stands for
        else:
            shots = SITE / "dist-shots"
            shots.mkdir(exist_ok=True)
            save(shots / "oxy-mark-1024.png", mark(1024), 1024, 1024)
            for name, ink in (("oxy-word.png", "#0a1033"), ("oxy-word-white.png", "#fff")):
                save(shots / name, '%s<b style="font:600 500px/1 A;letter-spacing:-.025em;color:%s;margin-left:96px">Oxy</b>' % (mark(600), ink), 1760, 680)
        chrome.close()


if __name__ == "__main__":
    main("large" in sys.argv[1:])
