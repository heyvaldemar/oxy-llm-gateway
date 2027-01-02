// live.js: recorded requests on their way from the agent, through Oxy, to the provider.
// The film of a case begins with an empty stage and plays the whole recording. What Oxy refuses gathers in front of the ring and
// knocks at it again and again, and what passed gathers at the provider and floats there. So a glance at any moment says what
// Oxy stopped and what got through. No two requests ever lie on each other. The button hands the case to the visitor, who sends its requests one by one, or starts an
// agent in a loop and can pause it.
// The words, the ring and the budget around it are parts of the page, so they are as sharp as any
// text. Only the silk behind them is drawn on the graphics card, and without WebGL2 the rest works
// as before. Every count, status and amount comes from the page, which build.py fills from the recordings. The knocking
// of a refused request is drawn, and the page says so: nothing counts it.
(() => {
  "use strict";
  const hero = document.querySelector(".hero");
  const stage = hero.querySelector(".stage");
  const canvas = stage.querySelector("canvas");
  const crowd = stage.querySelector(".crowd");
  const disc = stage.querySelector(".disc");
  const ring = disc.querySelector("img");
  const verdict = disc.querySelector("b");
  const from = stage.querySelector(".from"), oxy = stage.querySelector(".oxy"), to = stage.querySelector(".to");
  const cases = [...hero.querySelectorAll(".case")];
  const tabs = [...hero.querySelectorAll(".tabs a")];
  const pause = hero.querySelector(".pause");
  const send = hero.querySelector(".send"), onward = hero.querySelector(".onward"); // onward: the way to run Oxy, for a visitor who has just been the agent
  const reading = hero.querySelector(".cases"); // the words of a case. A pointer on them holds the case; one on the tabs or on Play does not
  const aloud = hero.querySelector("[role='status']");
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const fine = matchMedia("(hover: hover) and (pointer: fine)");
  const films = cases.map((el) => ({ el, ...JSON.parse(el.dataset.film) }));
  const agent = from.querySelector(".who").textContent;

  const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
  const smooth = (x) => { const t = clamp(x); return t * t * t * (t * (t * 6 - 15) + 10); };
  const mix = (a, b, t) => a + (b - a) * t;
  const glide = (x) => { const t = clamp(x); return t * t * (3 - 2 * t); }; // every way begins and ends at rest, so no piece ever jerks
  const touch = (age) => (age < 0 ? 0 : glide(age / 0.16) * Math.exp(-age * 2.4)); // how much of a knock there is: it swells, and then it dies away
  const brake = (x, m = 0) => { const t = clamp(x); return m * t + (10 - 6 * m) * t ** 3 + (8 * m - 15) * t ** 4 + (6 - 3 * m) * t ** 5; }; // it begins at a speed of its own, m times the average, and comes to rest as softly as "smooth" does
  const refuses = (step) => step.kind !== "passed" && step.kind !== "control";

  // ---- the pace, in seconds ----
  // come: the way to the ring. go: the way on from it, or back from it. The visitor's own requests are quicker than those of the film
  const SLOW = { come: 1.8, go: 2.3 }, BRISK = { come: 1.2, go: 1.9 }, LOOP = { come: 1.8, go: 2.2 };
  const THROUGH = 1.2; // what may pass does not stop in the ring: it gets there at this speed, in parts of its average, and goes on with it
  const BEAT = 1.6, CLEAR = 2.6, EVERY = 0.16, AGAIN = 1.2; // between two requests of an agent, after one that is refused and has to clear the way first, of one in a loop, and between two that the spent budget refuses
  const STOP = 1.9, READ = 7; // how long the call of a person stands alone, and how long a case stands at its end before the next one comes
  const LEAD = 0.8, PART = 900; // a case comes up so many seconds before its first request sets out, while the last one drifts away in so many milliseconds
  const WEIGH = 0.05;  // in the ring
  const RESTS = 2.4, KNOCKS = 5.6, RUSH = 1.2, BACK = 2.2; // a refused request rests, then knocks again every so often. A knock takes this long to reach the ring, and this long to drift back
  const KEEP = 10; // so many of a loop's passed requests stay in sight at the provider. The ones before them are a number
  for (const film of films) {
    film.all = film.steps.filter((x) => x.kind !== "control").length;
    film.shuts = !film.steps.slice(film.steps.findIndex(refuses)).some((x) => x.kind === "passed"); // after its first refusal nothing passes any more
    // the pieces on the stage: one for each request. heir: the one that takes its place, where there is no room for both
    film.pieces = [];
    for (const step of film.steps) {
      if (step.kind === "control") continue;
      const no = refuses(step);
      film.pieces.push({ no, step, nth: film.pieces.filter((x) => x.no === no).length, el: null, w: 0, h: 0, x: 0, y: 0, slot: { x: 0, y: 0 }, wall: { x: 0, y: 0 }, gate: { x: 0, y: 0 }, touches: false, heir: null });
    }
    film.of = new Map(film.pieces.map((piece) => [piece.step, piece]));
    film.pace = film.loop ? LOOP : SLOW;
    let at = 0;
    for (const step of film.steps) {
      step.start = at;
      step.meet = at + (step.kind === "control" ? 0.45 : film.pace.come); // when Oxy has decided
      at += step.kind === "control" ? STOP : film.loop ? (refuses(step) ? AGAIN : EVERY) : refuses(step) ? CLEAR : BEAT;
    }
    film.done = film.steps.at(-1).meet;
    film.ends = film.done + READ;
  }

  // ---- the requests, as parts of the page ------------------------------------------------
  // What the recording cut stays covered by the recording's own marker, word for word. He saw three dots in its place on
  // 1 January 2027 and chose the marker
  const words = (text) => text.split(/(\[cut: [^\]]*\])/).filter(Boolean).map((part) => {
    if (!part.startsWith("[cut")) return part;
    const mark = document.createElement("mark");
    mark.textContent = part;
    return mark;
  });
  // A style is written only when it changes, and what is not on the stage is hidden: a browser pays for each part that it has to
  // look at again, and for each that it keeps ready, in every frame
  const put = (el, name, value) => {
    const has = el.has ??= {};
    if (has[name] === value) return;
    has[name] = value;
    el.style.setProperty(name, value);
  };
  const fade = (el, shown) => {
    put(el, "opacity", shown < 0.004 ? "0" : shown.toFixed(3));
    el.classList.toggle("here", shown >= 0.004);
  };
  const gather = (film) => {
    for (const piece of film.pieces) {
      if (piece.el) continue;
      piece.el = document.createElement("p");
      piece.el.className = "asking " + (piece.no ? "no" : "yes") + (film.loop ? " dot" : "");
      piece.el.append(...(film.loop ? [String(piece.step.n)] : words(piece.step.prompt)));
      fade(piece.el, 0);
    }
    if (film.loop && !film.more) { // the requests that passed before those that are still seen, as a number
      const el = document.createElement("p");
      el.className = "asking more";
      el.textContent = "+" + film.pieces.filter((x) => !x.no).length;
      fade(el, 0);
      film.more = { el, w: 0, h: 0, up: 0, slot: { x: 0, y: 0 } };
    }
    if (crowd.firstChild !== film.pieces[0].el) crowd.replaceChildren(...film.pieces.map((x) => x.el), ...(film.more ? [film.more.el] : []));
  };
  // What stands on the stage drifts off when another case comes: what was refused back to the agent, what passed on its way.
  // These are copies, without a place in the crowd, and they are gone when they have faded
  const leaving = crowd.cloneNode(false);
  crowd.before(leaving);
  const part = (film) => {
    if (still.matches || !seen || !stage.offsetWidth || crowd.firstChild !== film.pieces[0].el) return;
    for (const piece of film.more ? [...film.pieces, { ...film.more, x: film.more.slot.x, y: film.more.slot.y }] : film.pieces) {
      const shown = Number(piece.el.style.opacity);
      if (shown < 0.03) continue;
      const ghost = piece.el.cloneNode(true), far = piece.no ? -70 : 70, x = piece.x + (place.tall ? 0 : far), y = piece.y + (place.tall ? far * 0.5 : 0);
      const size = piece.el.style.transform.match(/scale\([^)]*\)/)?.[0] ?? "";
      ghost.style.opacity = "0";
      leaving.append(ghost);
      ghost.animate([{ opacity: shown, transform: piece.el.style.transform }, { opacity: 0, transform: `translate(${x}px, ${y}px) translate(-50%, -50%) ${size}` }],
        { duration: PART, easing: "cubic-bezier(0.45, 0, 0.35, 1)" }).finished.then(() => ghost.remove(), () => ghost.remove());
      fade(piece.el, 0);
    }
  };

  // ---- the places, read from the layout ----------------------------------------------------
  const place = { tall: false, w: 1, h: 1, gate: 0, across: 0, radius: 1, from: { x: 0, y: 0 }, ring: { x: 0, y: 0 } };
  const measure = () => {
    const base = stage.getBoundingClientRect(), middle = (el) => {
      let x = el.offsetWidth / 2, y = el.offsetHeight / 2;
      for (let e = el; e !== stage; e = e.offsetParent) { x += e.offsetLeft; y += e.offsetTop; }
      return [x, y];
    };
    place.tall = getComputedStyle(stage).getPropertyValue("--tall").trim() === "1";
    place.w = base.width;
    place.h = base.height;
    place.radius = disc.offsetWidth / 2;
    const [x, y] = middle(disc);
    place.ring = { x, y };
    place.gate = place.tall ? y : x;
    place.across = place.tall ? x : y;
    arrange(films[current]);
    if (silk) silk.size();
  };
  const under = (station) => { const el = station.querySelector(".is"); return el.offsetTop + (el.offsetHeight || 22); };
  // Each request has its place from the start, and no two ever lie on each other, neither at rest nor on their way (his words of
  // 1 January 2027). So the way from the agent to the ring stays free, the earlier ones take the places that lie farther off, and
  // the later ones never have to pass over them. Wide: the refused ones stand in rows above and below that way, and knock along
  // their row. Tall: they stand over each other above the place where the next one comes up. Where a low screen has no room
  // left, an older one goes out before the next one needs its place.
  const arrange = (film) => {
    gather(film);
    for (const piece of film.more ? [...film.pieces, film.more] : film.pieces) { piece.w = piece.el.offsetWidth; piece.h = piece.el.offsetHeight; piece.heir = null; piece.touches = false; }
    const refused = film.pieces.filter((x) => x.no), passed = film.pieces.filter((x) => !x.no), edge = place.radius + (film.loop ? 9 : 3), { x: rx, y: ry } = place.ring;
    const high = Math.max(...film.pieces.map((x) => x.h)), top = under(from) + 4;
    const last = !film.loop && refused.at(-1)?.step === film.steps.at(-1) ? refused.at(-1) : null, others = refused.filter((x) => x !== last); // nothing comes after the last one, so it may stand in the way
    const clear = (off, size, gap) => Math.sqrt(Math.max(0, (edge + gap) ** 2 - Math.max(0, Math.abs(off) - size / 2) ** 2)); // from the middle of the ring to a label that lies so far beside the way
    for (const piece of film.pieces) piece.gate = place.tall ? { x: rx, y: ry - edge - 2 - piece.h / 2 } : { x: rx - edge - 2 - piece.w / 2, y: ry }; // where the way from the agent meets the ring
    place.edge = edge;
    if (place.tall) {
      const gate = ry - edge - 2 - high / 2, above = ry + edge + 36, below = to.querySelector(".who").offsetTop - 8;
      place.words = above - 6;
      place.from = { x: rx, y: film.loop ? top + high / 2 : gate - 4 };
      if (film.loop) { // on both sides of the way, and they knock straight down
        const beside = high + 8;
        [...others].reverse().forEach((piece, i) => {
          const off = (i % 2 ? 1 : -1) * (1 + Math.floor(i % 4 / 2)) * beside;
          piece.slot = { x: rx + off, y: gate - 10 - Math.floor(i / 4) * beside };
          piece.touches = i < 4 && Math.abs(off) - high / 2 < edge;
          piece.wall = { x: piece.slot.x, y: piece.touches ? Math.max(piece.slot.y, ry - clear(off, high, 1) - high / 2) : piece.slot.y + 4 };
        });
      } else {
        const rows = [];
        for (let y = gate - 7 - high - 6; y - high / 2 >= top - 2; y -= high + 6) rows.push(y);
        if (!rows.length) rows.push(gate - 7);
        stand(others, rows, (piece, y) => { piece.slot = { x: rx, y }; piece.wall = { x: rx, y: y + 4 }; });
        if (last) { last.slot = { x: rx, y: gate - 7 }; last.wall = last.gate; last.touches = true; }
      }
      if (film.loop) chain(film, passed, high + 10, above + high / 2, below - high / 2);
      else lines(passed, above, below);
    } else {
      const pitch = clamp(Math.min(ry - top, place.h - 34 - ry) - high / 2, high + 5, high + 14), out = to.offsetLeft + to.offsetWidth / 2, SIDE = 26, ROOM = 14;
      const fits = (y, low = place.h - 34) => ry + y - high / 2 >= top && ry + y + high / 2 <= low;
      place.from = { x: Math.max(film.pieces[0].w / 2 + 12, from.offsetLeft + from.offsetWidth / 2 - 190), y: ry };
      // one in a row, and a second and a third behind it where there are too few rows. They may stand closer where that makes room
      // for one more row. The words under the ring stay free: the reason of a refusal, and in a loop the money too
      const spots = [], most = Math.max(...refused.map((x) => x.w), 0), low = film.loop ? ry + place.radius + 8 : place.h - 28;
      const near = others.length > 2 ? clamp(Math.min(low - ry - high / 2, edge * 0.93 + high / 2) / 2, high + 7, pitch) : pitch; // and no row so high or low that it would miss the ring when it knocks
      for (let column = 0; column < 3; column++) for (const row of [-1, 1, -2, 2]) {
        const y = row * near, right = rx - clear(y, high, row > 0 ? 68 : 46) - column * (most + 22);
        if (fits(y, low + 0.5) && (right - most >= 8 || !column)) spots.push({ y, column, right, far: column * 10 + Math.abs(row) });
      }
      stand(others, spots.length ? spots : [{ y: 0, column: 0, right: rx - edge - 46, far: 0 }], (piece, spot) => {
        piece.slot = { x: spot.right - piece.w / 2, y: ry + spot.y };
        const reach = clear(spot.y, piece.h, 1);
        piece.touches = !spot.column && reach > 20; // one behind another only comes up to it, and one that stands higher than the ring moves a little
        piece.wall = { x: piece.touches ? rx - reach - piece.w / 2 : piece.slot.x + 14, y: piece.slot.y };
      });
      if (last) { last.slot = { x: last.gate.x - 46, y: ry }; last.wall = last.gate; last.touches = true; }
      if (film.loop) chain(film, passed, high + 16, top + high / 2 + 3, place.h - 12 - high / 2 - 3, out);
      else {
        // the outer rows first. Where there are too few, two side by side, and the earlier one farther out
        const rows = [-2, 2, -1, 1, 0].filter((row) => fits(row * pitch));
        while (rows.length > passed.length) rows.shift();
        const least = Math.floor(passed.length / rows.length), extra = passed.length % rows.length;
        let next = 0;
        rows.forEach((row, k) => {
          const y = row * pitch, near = rx + clear(y, high, 34), mine = passed.slice(next, next += least + (k < extra ? 1 : 0));
          let wide = mine.reduce((sum, x) => sum + x.w + SIDE, -SIDE);
          while (mine.length > 1 && near + wide > place.w - ROOM) { const old = mine.shift(); old.heir = mine[0]; old.slot = { x: near + old.w / 2, y: ry + y }; wide -= old.w + SIDE; }
          let x = clamp(out + { 0: 14, "-1": -44, 1: 38, "-2": 30, 2: -34 }[row] - wide / 2, near, Math.max(near, place.w - ROOM - wide));
          for (const piece of mine.reverse()) { piece.slot = { x: x + piece.w / 2, y: ry + y }; x += piece.w + SIDE; }
        });
      }
    }
  };
  // the refused ones and their places, which are given from the nearest to the farthest: the earliest takes the farthest of those that
  // are needed. If there are more requests than places, the first ones share the nearest, one after another
  const stand = (pieces, places, settle) => {
    const spare = Math.max(0, pieces.length - places.length), used = places.slice(0, pieces.length - spare).sort((a, b) => (b.far ?? 0) - (a.far ?? 0));
    if (used[0]?.far === undefined) used.reverse();
    pieces.forEach((piece, i) => { settle(piece, i < spare ? places[0] : used[i - spare]); piece.heir = i < spare ? pieces[i + 1] : null; });
  };
  // lines under the ring of a narrow stage: as many labels side by side as there is room for, and the earliest in the lowest line
  const lines = (pieces, top, low) => {
    const GAP = 8, wide = place.w - 20;
    let kept = [...pieces], all;
    for (;;) {
      all = [];
      for (const piece of kept) {
        const line = all.at(-1);
        if (line && line.w + GAP + piece.w <= wide) { line.w += GAP + piece.w; line.h = Math.max(line.h, piece.h); line.of.push(piece); } else all.push({ w: piece.w, h: piece.h, of: [piece] });
      }
      const high = all.reduce((sum, line) => sum + line.h + GAP, -GAP);
      if (high <= low - top || kept.length <= 1) { top += Math.max(0, (low - top - high) / 2); break; }
      kept.shift(); // the older one makes room
    }
    for (const line of all.reverse()) {
      let x = place.ring.x - line.w / 2;
      for (const piece of line.of) { piece.slot = { x: x + piece.w / 2, y: top + line.h / 2 }; x += piece.w + GAP; }
      top += line.h + GAP;
    }
    pieces.forEach((piece, i) => { if (!kept.includes(piece)) { piece.slot = { ...all[0].of[0].slot }; piece.heir = pieces[i + 1]; } });
  };
  // What passed in a loop follows one another like beads on a thread: the next one moves the others on, and the last of them goes out
  // into the number of those before it. Wide: the thread leads round that number. Tall: along one line and back along the next one
  const chain = (film, passed, step, top, low, out) => {
    const { more } = film, { x: rx, y: ry } = place.ring, size = passed[0].w;
    // joins: the corner where the way from the ring meets the oval, which is so far round from its left end (before). ends: how far the number stands from the last one, where it stands behind it
    let corners, joins = 0, before = 0, ends = 0, keep = Math.min(KEEP, passed.length);
    if (out) {
      const middle = (top + low) / 2, b = Math.min(58, (low - top) / 2), most = Math.min(place.w - out - size / 2 - 10, out - rx - place.edge - size / 2 - 24);
      const round = (a) => Math.PI * (3 * (a + b) - Math.sqrt((3 * a + b) * (a + 3 * b))); // the length of an oval
      while (keep > 4 && round(most) < keep * step) keep -= 1;
      let least = 10, a = most;
      for (let i = 0; i < 14; i++) { const half = (least + a) / 2; if (round(half) < keep * step) least = half; else a = half; }
      a = Math.max(a, more.w / 2 + size / 2 + 6);
      // in one long bend from the ring to the upper left of the oval, and into it without a corner
      const spot = (i) => { const turn = Math.PI + i / 36 * Math.PI; return [out + a * Math.cos(turn), middle + b * Math.sin(turn)]; }, MEET = 11, [mx, my] = spot(MEET), [nx, ny] = spot(MEET + 1);
      const reach = (mx - rx) * 0.45, lean = reach / Math.hypot(nx - mx, ny - my), cx = mx - (nx - mx) * lean, cy = my - (ny - my) * lean;
      corners = [];
      for (let i = 0; i < 24; i++) { const t = i / 24, u = 1 - t; corners.push([u ** 3 * rx + 3 * u * u * t * (rx + reach) + 3 * u * t * t * cx + t ** 3 * mx, u ** 3 * ry + 3 * u * u * t * ry + 3 * u * t * t * cy + t ** 3 * my]); }
      joins = corners.length;
      for (let i = MEET; i <= 72; i++) corners.push(spot(i));
      for (let i = 0; i < MEET; i++) before += Math.hypot(spot(i + 1)[0] - spot(i)[0], spot(i + 1)[1] - spot(i)[1]);
      step = Math.max(step, round(a) / keep);
      more.slot = { x: out, y: middle };
    } else {
      const two = low - top >= step, room = place.w - 20;
      if (!two) keep = Math.min(keep, Math.floor((room - more.w - 12) / step));
      // the first line is as long as it must be for the second one to end at the number
      const turn = step * Math.PI / 2, GAP = 12; // from one line to the next it goes round half a circle
      const long = two ? Math.min(room - size - step / 2, ((keep - 1) * step - turn + more.w + GAP) / 2) : (keep - 1) * step, y = two ? (top + low - step) / 2 : (top + low) / 2;
      const left = two ? rx - (long + step / 2) / 2 : rx - (long + GAP + more.w) / 2, back = (keep - 1) * step - long - turn;
      corners = [[rx, ry], [left - step, y], [left + long, y]];
      if (two) for (let i = 1; i <= 12; i++) corners.push([left + long + step / 2 * Math.sin(i / 12 * Math.PI), y + step / 2 * (1 - Math.cos(i / 12 * Math.PI))]);
      corners.push(two ? [left + long - back - step, y + step] : [left + long + step, y]);
      if (two) ends = size / 2 + GAP + more.w / 2;
      more.slot = two ?{ x: left + long - back - size / 2 - GAP - more.w / 2, y: y + step } : { x: left + long + size / 2 + GAP + more.w / 2, y };
    }
    const raw = []; // points two pixels apart
    let rest = 2, met = 0;
    for (let i = 1; i < corners.length; i++) {
      if (i === joins + 1) met = raw.length;
      const [ax, ay] = corners[i - 1], [bx, by] = corners[i], long = Math.hypot(bx - ax, by - ay);
      let d = 2 - rest;
      for (; d <= long; d += 2) raw.push([mix(ax, bx, d / long), mix(ay, by, d / long)]);
      rest = long - d + 2;
    }
    const soft = (line, n) => line.map(([x, y], i) => { const [ax, ay] = line[Math.max(0, i - n)], [bx, by] = line[Math.min(line.length - 1, i + n)]; return [(ax + 2 * x + bx) / 4, (ay + 2 * y + by) / 4]; });
    const line = out ? soft(soft(soft(raw, 8), 8), 8) : soft(raw, 6); // and its corners are round
    // how long the way is up to each point, now that it is round: a bead runs as fast through a bend as along a straight line
    const far = [0];
    for (let i = 1; i < line.length; i++) far.push(far[i - 1] + Math.hypot(line[i][0] - line[i - 1][0], line[i][1] - line[i - 1][1]));
    const lead = out ? far[met] - before : far[Math.min(far.length - 1, Math.round((Math.hypot(corners[1][0] - rx, corners[1][1] - ry) + step) / 2))];
    const at = (s) => {
      const d = clamp(s + lead, 0, far.at(-1) - 0.001);
      let low = 0, high = far.length - 1;
      while (high - low > 1) { const half = (low + high) >> 1; if (far[half] <= d) low = half; else high = half; }
      const t = (d - far[low]) / (far[high] - far[low] || 1);
      return { x: mix(line[low][0], line[high][0], t), y: mix(line[low][1], line[high][1], t) };
    };
    if (ends) more.slot.x = at((keep - 1) * step).x - ends;
    Object.assign(more, { at, lead, step, keep });
    passed.forEach((piece, i) => { piece.slot = at(Math.min(passed.length - 1 - i, keep) * step); });
  };

  // ---- where a request is, u seconds after it set out ------------------------------------
  // calm: how much of what only floats and knocks there is, from none to all of it. left: how many seconds ago the one that takes its
  // place set out
  const travel = (film, step, u, pace, calm, left) => {
    const piece = film.of.get(step), since = u - pace.come, { ring, from: start, tall } = place;
    // swell: how much the silk rises round it. It dies away as the request comes to rest
    const way = { piece, step, x: 0, y: 0, scale: 1, shown: 1, met: since >= 0, arrived: false, flies: true, swell: 1, knock: -1, force: 1, free: 0 };
    const phase = piece.nth * 1.7 + (piece.no ? 0 : 2.4), closeness = tall ? 0.45 : 1; // they float less where they stand close
    if (since < 0) {
      // those of a loop follow one another at one speed, and fast enough to keep a distance
      const long = film.loop ? speedOf(piece, pace).span : pace.come, k = clamp(1 + since / long), t = piece.no ? smooth(k) : film.loop ? k : 1 - brake(1 - k, THROUGH), goal = piece.no ? piece.gate : ring;
      way.x = mix(start.x, goal.x, t);
      way.y = mix(start.y, goal.y, t);
      way.swell = way.shown = glide(k * long / 0.45);
      if (!piece.no) {
        const gone = glide(tall ? (way.y - piece.gate.y) / (ring.y - piece.gate.y) : (way.x - piece.gate.x) / (ring.x - piece.gate.x));
        way.scale = mix(1, 0.55, gone); // it goes in under the ring and is gone there, and comes out on the other side in the same way
        way.shown *= 1 - gone;
      }
    } else if (piece.no) {
      const aside = smooth(since / (pace.go * 0.5)), back = smooth(since / (pace.go * (tall ? 0.5 : 0.85))), idle = since - RESTS - (piece.nth % 4) * 1.2; // it clears the way first
      way.x = mix(piece.gate.x, piece.slot.x, tall ? aside : back);
      way.y = mix(piece.gate.y, piece.slot.y, tall ? back : aside);
      way.knock = since;
      way.flies = since < pace.go * 0.6;
      way.swell = 1 - back;
      if (idle > 0 && calm > 0) { // it knocks again, on its own: it drifts to the ring, touches it and drifts back
        const c = idle % KNOCKS, t = c < RUSH ? smooth(c / RUSH) : 1 - smooth((c - RUSH) / BACK);
        way.x = mix(way.x, piece.wall.x, t * calm);
        way.y = mix(way.y, piece.wall.y, t * calm);
        if (c >= RUSH && piece.touches) { way.knock = c - RUSH; way.force = 0.45; }
      }
      way.x += Math.sin(now * 0.7 + phase) * 2 * closeness * back * calm;
      way.y += Math.cos(now * 0.9 + phase) * 2 * closeness * back * calm;
    } else if (film.loop) { // how far along the thread it is by itself: at the speed it came with, and to a soft stop at its end
      const { lead } = film.more, { speed: v } = speedOf(piece, pace), brake = Math.min(v * 0.35, lead / 2), cruise = (lead - brake) / v, s = Math.max(0, since - WEIGH);
      way.free = s < cruise ? v * s - lead : -brake * (1 - clamp((s - cruise) * v / (2 * brake))) ** 2;
      way.arrived = since > pace.go * 0.6;
    } else {
      // it leaves the ring as fast as it came, and comes out on this side as it went in on the other one
      const came = Math.hypot(ring.x - start.x, ring.y - start.y) / pace.come, far = Math.hypot(piece.slot.x - ring.x, piece.slot.y - ring.y) / pace.go;
      const t = clamp(since / pace.go), on = brake(t, clamp(THROUGH * came / far, 0.4, 2)), much = 4.5 * closeness * smooth(t) * calm;
      way.x = mix(ring.x, piece.slot.x, tall ? smooth(t / 0.7) : on);
      way.y = mix(ring.y, piece.slot.y, on);
      const out = glide(tall ? t * 1.25 : (way.x - ring.x) / (ring.x - piece.gate.x));
      way.scale = mix(0.55, 1, out);
      way.shown = tall ? glide((way.y - place.words) / (piece.h / 2 + 6)) : out; // on a narrow stage it comes up under the words of the ring
      way.x += Math.sin(now * 0.55 + phase) * much;
      way.y += Math.cos(now * 0.8 + phase * 1.3) * much;
      way.arrived = t > 0.6;
      way.flies = t < 1;
      way.swell = 1 - on;
    }
    if (piece.heir) { // no room for both, so it is gone when the next one comes up. On a very low phone the pile of the refused ones moves up and out
      const out = glide((left + 0.5) / 0.5);
      way.shown *= 1 - out;
      if (piece.no && tall) way.y -= out * piece.h;
    }
    return way;
  };
  const speedOf = (piece, pace) => {
    const long = Math.hypot(place.ring.x - place.from.x, place.ring.y - place.from.y), speed = Math.max(long / pace.come, (piece.w + 10) / EVERY);
    return { speed, span: long / speed };
  };
  // the thread of a loop, from its newest bead to its oldest: each keeps its distance to the one behind it, and is moved on by it
  const thread = ({ loop, more }, ways, calm) => {
    if (!loop) return;
    const { at, lead, step, keep } = more;
    let behind = -Infinity;
    const beads = ways.filter((x) => !x.piece.no), fade = lead - step * 0.55;
    beads.forEach((way, i) => { const next = beads[i + keep]; way.goes = next?.met ? glide((next.free + lead) / fade) : 0; }); // the oldest one fades while the one that moves it on is still coming
    for (const way of beads.filter((x) => x.met).reverse()) {
      // those that have just come out of the ring follow each other as closely as they came, and the distance grows on the way
      const least = behind + mix(Math.min(step, way.piece.w + 10) - 20, step, glide(1 + behind / lead)), h = Math.max(0, 20 - Math.abs(way.free - least)) / 20, s = Math.max(way.free, least) + h * h * 5, { x, y } = at(s), gone = s + lead;
      const phase = way.piece.nth * 1.7, much = calm * (place.tall ? 0.6 : 1.4) * glide(1 + s / step);
      behind = s;
      way.x = x + Math.sin(now * 0.55 + phase) * much;
      way.y = y + Math.cos(now * 0.8 + phase * 1.3) * much;
      way.scale = mix(0.55, 1, glide((gone - place.radius * 0.5) / 100));
      const left = (1 - way.goes) * (1 - glide((s - (keep - 1) * step) / (step * 0.45)));
      way.gone = left < 0.5; // from now on it is one of those in the number
      way.shown = (place.tall ? glide(1 + s / step) : glide((gone - place.radius * 0.5) / 80)) * left;
      way.flies = way.free < -1;
      way.swell = glide(-s / lead);
    }
  };

  // ---- what there is to see: from the film, or from the visitor's hand -----------------
  const counted = (film, got) => `got ${got} of ${film.all} requests`;
  const filmed = (film, t) => {
    const calm = still.matches ? 0 : playing ? 1 : smooth(awake / 1.5);
    const step = film.steps.findLast((x) => t >= x.start) ?? film.steps[0], met = film.steps.filter((x) => t >= x.meet), last = met.at(-1);
    // once Oxy has refused, its answer stands for the rest of the film, also while others pass: the film is about the "no"
    const judged = met.findLast(refuses) ?? met.at(-1) ?? null, no = Boolean(judged && refuses(judged)), closed = met.find((x) => x.kind === "control");
    const ways = [], age = ({ step }) => t - step.start;
    let got = 0;
    for (const piece of film.pieces) {
      if (age(piece) < 0) continue;
      const way = travel(film, piece.step, age(piece), film.pace, calm, piece.heir ? age(piece.heir) : -1);
      if (way.arrived) got = Math.max(got, piece.step.got);
      ways.push(way);
    }
    thread(film, ways, calm);
    return { film, ways, sent: step, judged, over: t >= film.done, got: no && !film.loop ? film.kept : counted(film, got), money: last?.money ?? "", share: last?.share ?? 0,
      alarm: no ? 1 : 0, open: closed || no && film.shuts ? 0 : 1 };
  };
  const handed = () => {
    const { film, flights, judged, sent } = hand, calm = still.matches ? 0 : smooth(awake / 1.5), age = new Map(flights.map((x) => [x.step, x.u]));
    const ways = flights.filter((x) => film.of.has(x.step)).map((x) => travel(film, x.step, x.u, x.pace, calm, (age.get(film.of.get(x.step).heir?.step) ?? -1) - 0.5)); // a call of a person has no piece. And nobody knows when the visitor will send the next one
    thread(film, ways, calm);
    return { film, ways, sent, judged, over: hand.over, got: judged && refuses(judged) && !film.loop ? film.kept : counted(film, hand.got), money: judged?.money ?? "", share: hand.share,
      alarm: hand.alarm, open: hand.open };
  };

  // ---- the words of the stage ------------------------------------------------------------
  let told = "", asked = false;
  // other words come up softly. A figure that only counts on changes where it stands
  const write = (el, text) => {
    const was = el.textContent;
    if (was === text) return;
    if (!text && el === verdict && !still.matches) { // the last answer fades out of the ring
      const ghost = el.cloneNode(true);
      ghost.style.color = getComputedStyle(el).color; // in its own colour, whatever the ring turns to
      disc.append(ghost);
      ghost.setAttribute("aria-hidden", "true");
      ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 500, easing: "ease-in-out" }).finished.then(() => ghost.remove(), () => ghost.remove());
    }
    el.textContent = text;
    if (text && !still.matches && (el === verdict || was.replace(/\d+/g, "") !== text.replace(/\d+/g, ""))) el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 600, easing: "ease-out" });
  };
  const tell = (view) => {
    const { film, judged, sent } = view, no = Boolean(judged && refuses(judged)), person = hand && sent?.kind === "control"; // the visitor who stops the session is not the agent then
    // in a film the side of the agent stays the agent's: what a person did is told at the ring, where it has its effect
    const asks = sent?.kind === "control" && !hand ? film.steps.findLast((x) => x.n < sent.n && x.kind !== "control") : sent;
    if (film.loop) put(disc, "--spent", mood.share.toFixed(3)); // in the other cases the gauge fades out as it stood
    const key = [film.id, sent?.n, judged?.n, view.got, view.money, view.over].join("|");
    if (key === told) return;
    told = key;
    write(verdict, judged ? String(judged.status) : ""); // before the ring changes its colour
    stage.classList.toggle("counts", film.loop);
    stage.classList.toggle("shut", judged?.kind === "control");
    hero.classList.toggle("refused", no); // the last word of the headline answers too
    write(from.querySelector(".who"), person ? "You, the operator" : hand ? "You, the agent" : agent);
    write(from.querySelector(".is"), view.over ? film.tally : asks?.request ?? "");
    write(oxy.querySelector(".is"), !judged ? "" : film.loop && !no ? `${judged.got} ${judged.end}` : judged.end);
    write(oxy.querySelector(".sum"), view.money);
    write(to.querySelector(".is"), view.got);
    // a screen reader hears the result of a case once, and only of a case the visitor opened or played
    if (asked && no) {
      asked = false;
      aloud.textContent = document.querySelector("#" + film.id + "-record .result").textContent;
    }
  };

  // ---- the silk ----------------------------------------------------------------------------
  const BEATS = 14, WAVES = 4; // so many requests on their way swell it at once, and so many knocks run back through it
  const MOST = 1.2e6; // pixels of the silk, at most: it is soft, so a large and fine screen shows no difference
  const FOLDS = 5, COLUMNS = 256;
  // All that changes only along the way is worked out once for each of these columns, and not for each of a million pixels: where
  // the folds lie and turn, how the requests swell them, the knocks that run through them. That leaves a pixel a third of its work
  const VERTEX = `#version 300 es
  precision highp float;
  uniform vec2 uSize;              // the stage in CSS pixels
  uniform float uT, uAlarm, uOpen, uTall;
  uniform vec2 uWave[${WAVES}];         // the knocks: how old each is, and how strong it still is
  uniform vec3 uGate;              // the ring: along the way, across it, and its radius
  uniform vec2 uBeat[${BEATS}];         // the requests: where, and how much of each there is
  out vec2 vAt;                    // along the way, and across it
  out vec4 vPull;                  // how far a knock moves the silk, how close the ring draws it, how much it swells, and how warm it is
  out float vOpen;
  out vec2 vFold[${FOLDS}];            // the middle of each fold, and how it turns
  void main() {
    vec2 size = uTall > 0.5 ? uSize.yx : uSize, at = vec2(float(gl_VertexID >> 1) / ${COLUMNS}.0, float(gl_VertexID & 1)), p = at * size;
    // past the ring the silk runs on only while requests may pass; a refusal warms it from the ring back to the agent
    float past = smoothstep(uGate.x - uGate.z * 0.4, uGate.x + uGate.z * 0.4, p.x), swell = 0.0, knock = 0.0;
    // it feels what happens: it swells around a request, and a refusal runs back through it as a wave
    for (int i = 0; i < ${BEATS}; i++) swell += uBeat[i].y * exp(-pow((p.x - uBeat[i].x) / 85.0, 2.0));
    swell = 1.6 * (1.0 - exp(-swell / 1.6));
    for (int i = 0; i < ${WAVES}; i++) {
      float front = p.x - uGate.x + uWave[i].x * 400.0;
      knock += 22.0 * uWave[i].y * sin(front * 0.03) * exp(-pow(front / 190.0, 2.0)) * smoothstep(uGate.x, uGate.x - 90.0, p.x);
    }
    float x = p.x / max(0.40 * size.x, 380.0), t = uT * 0.18;
    for (int i = 0; i < ${FOLDS}; i++) {
      float f = float(i), own = f * 1.83;
      vFold[i] = vec2((f - 2.0) * 0.26 + 0.34 * sin(x * 1.25 - t * 0.8 + own) + 0.14 * sin(x * 2.7 - t * 1.3 + own * 2.3), sin(x * 0.95 - t * 0.55 + own * 1.4));
    }
    vAt = p;
    vOpen = mix(1.0, uOpen, past);
    vPull = vec4(knock, mix(1.0, 0.30, exp(-pow((p.x - uGate.x) / (uGate.z * 2.6), 2.0))) * (1.0 + 0.22 * swell), swell,
      smoothstep(0.0, 0.7, uAlarm * 1.9 - abs(uGate.x - p.x) / size.x * 1.5) * (1.0 - past));
    vec2 to = uTall > 0.5 ? at.yx : at;
    gl_Position = vec4(to.x * 2.0 - 1.0, 1.0 - to.y * 2.0, 0.0, 1.0);
  }`;
  const SILK = `#version 300 es
  precision highp float;
  uniform vec2 uSize, uPixels;     // the stage in CSS pixels and in device pixels
  uniform float uT, uTall;
  uniform vec3 uGate;
  uniform vec3 uPush;              // the pointer, and how much it parts the silk
  in vec2 vAt;
  in vec4 vPull;
  in float vOpen;
  in vec2 vFold[${FOLDS}];
  out vec4 color;
  float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * 0.1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
  float noise(vec2 p) {
    vec2 i = floor(p), f = fract(p); f = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
    return mix(mix(hash(i), hash(i + vec2(1, 0)), f.x), mix(hash(i + vec2(0, 1)), hash(i + vec2(1, 1)), f.x), f.y);
  }
  vec3 ramp(vec3 a, vec3 b, vec3 c, vec3 d, float k) { k = clamp(k, 0.0, 1.0) * 3.0; return k < 1.0 ? mix(a, b, k) : k < 2.0 ? mix(b, c, k - 1.0) : mix(c, d, k - 2.0); }
  vec3 cool(float k) { return ramp(vec3(0.27, 0.84, 1.0), vec3(0.16, 0.48, 1.0), vec3(0.48, 0.34, 1.0), vec3(1.0, 0.52, 0.86), k); }
  vec3 warm(float k) { return ramp(vec3(1.0, 0.76, 0.44), vec3(1.0, 0.45, 0.36), vec3(1.0, 0.30, 0.52), vec3(0.90, 0.34, 0.86), k); }
  void main() {
    vec2 p = vAt, size = uTall > 0.5 ? uSize.yx : uSize;
    // the names of the stations stand on plain white
    float side = uTall > 0.5 ? smoothstep(0.06, 0.24, p.x / size.x) * smoothstep(0.95, 0.77, p.x / size.x)
                             : smoothstep(0.10, 0.28, p.y / size.y) * smoothstep(0.90, 0.72, p.y / size.y);
    if (side * vOpen < 0.003) { color = vec4(1.0); return; }
    float t = uT * 0.18, line = 1.6 * uSize.y / uPixels.y, swell = vPull.z, heat = vPull.w, across = p.y + vPull.x;
    if (uPush.z > 0.002) { vec2 off = p - uPush.xy; across -= off.y * 0.6 * uPush.z * exp(-dot(off, off) / 16000.0); } // it parts under the pointer
    float x = p.x / max(0.40 * size.x, 380.0), drawn = min(size.y * 0.30, 130.0) * vPull.y, lies = (across - uGate.y) / drawn;   // it is drawn through the ring
    vec3 c = vec3(1.0);
    for (int i = 0; i < ${FOLDS}; i++) {
      float f = float(i), turn = vFold[i].y, wide = 0.012 + 0.92 * abs(turn);
      float v = clamp((lies - vFold[i].x) / wide * (turn < 0.0 ? -1.0 : 1.0), -9.0, 9.0);
      float soft = line / (drawn * wide);
      float body = smoothstep(-1.0 - soft, -1.0 + soft, v) * smoothstep(1.0, -1.0, v) * smoothstep(0.0, 0.12, abs(turn));
      if (body <= 0.0) continue;
      float k = pow(0.5 + 0.5 * sin(x * 1.5 - t * 0.6 + f * 1.15 + v * 0.7 * abs(turn)), 1.35);
      vec3 dye = mix(cool(k), warm(k), heat);
      float fibre = noise(vec2(v * 30.0 + f * 9.0, p.x / 260.0 - t));
      // the light on a fold's edge goes out where the fold turns its edge to the eye: there it would be a white dash on the silk
      dye = mix(dye, vec3(1.0), max(0.0, 0.24 - 0.15 * swell) + 0.08 * fibre + 0.34 * exp(-(v + 1.0) * 5.0) * smoothstep(0.08, 0.35, abs(turn)));
      c = mix(c, dye, body * vOpen * 0.82);
    }
    color = vec4(mix(vec3(1.0), c, side) + (hash(gl_FragCoord.xy) - 0.5) / 200.0, 1.0);
  }`;

  let silk = null, worn = null; // worn: how plain the silk had become before the graphics card took it away
  const push = { x: 0, y: 0, tx: 0, ty: 0, held: 0, want: 0 };
  // The silk, handed to "ready" as soon as there is one, or nothing where there can be none. lost: what to do
  // when the graphics card takes it away. Some cards need a good part of a second to make the program. Where the browser can
  // say whether it is done, the page asks now and then and goes on in the meantime, and does not stand still for it.
  const weave = (lost, ready) => {
    const gl = canvas.getContext("webgl2", { alpha: false, antialias: false });
    if (!gl) return ready(null);
    const made = gl.createProgram(), asks = gl.getExtension("KHR_parallel_shader_compile");
    for (const [type, text] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, SILK]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, text);
      gl.compileShader(shader);
      gl.attachShader(made, shader);
    }
    gl.linkProgram(made);
    let gone = false;
    canvas.addEventListener("webglcontextlost", (event) => { event.preventDefault(); gone = true; canvas.classList.remove("on"); lost(); }, { once: true });
    const finish = () => {
      if (gone) return;
      if (asks && !gl.getProgramParameter(made, asks.COMPLETION_STATUS_KHR)) return setTimeout(finish, 15);
      if (gl.getProgramParameter(made, gl.LINK_STATUS)) return ready(cloth(gl, made));
      console.error(gl.getProgramInfoLog(made));
      ready(null);
    };
    finish();
  };
  const cloth = (gl, made) => {
    gl.useProgram(made);
    gl.bindVertexArray(gl.createVertexArray());
    const at = Object.fromEntries(["uSize", "uPixels", "uT", "uAlarm", "uOpen", "uTall", "uWave", "uGate", "uBeat", "uPush"].map((name) => [name, gl.getUniformLocation(made, name)]));
    const beat = new Float32Array(BEATS * 2), wave = new Float32Array(WAVES * 2);
    return {
      sharp: true, // finer than the pixels of CSS, where the screen is and where that is not too much to draw. Never coarser, however slow the machine is
      moves: true,
      every: 1, // it is drawn in every frame, or in every second one
      size() {
        const scale = this.sharp ? clamp(Math.sqrt(MOST / Math.max(1, canvas.clientWidth * canvas.clientHeight)), 1, Math.max(1, Math.min(devicePixelRatio || 1, 2))) : 1;
        const w = Math.round(canvas.clientWidth * scale), h = Math.round(canvas.clientHeight * scale);
        if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
      },
      draw(view) {
        beat.fill(0);
        wave.fill(0);
        view.ways.filter((way) => way.swell * way.shown > 0.01).sort((a, b) => b.swell - a.swell).slice(0, BEATS).forEach((way, i) => beat.set([place.tall ? way.y : way.x, way.swell * way.shown], i * 2));
        waves.slice(-WAVES).forEach(({ at, force }, i) => wave.set([now - at, force * glide((now - at) / 0.3) * (1 - glide((now - at) / 2.6))], i * 2));
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.uniform2f(at.uSize, place.w, place.h);
        gl.uniform2f(at.uPixels, canvas.width, canvas.height);
        gl.uniform1f(at.uT, now);
        gl.uniform1f(at.uAlarm, mood.alarm);
        gl.uniform1f(at.uOpen, mood.open);
        gl.uniform1f(at.uTall, place.tall ? 1 : 0);
        gl.uniform2fv(at.uWave, wave);
        gl.uniform3f(at.uGate, place.gate, place.across, place.radius);
        gl.uniform2fv(at.uBeat, beat);
        gl.uniform3f(at.uPush, place.tall ? push.y : push.x, place.tall ? push.x : push.y, push.held);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, COLUMNS * 2 + 2);
      },
    };
  };

  // ---- running it ------------------------------------------------------------------------------
  let now = 6, t = 0, before = 0, playing = true, resting = false, chosen = false, current = 0, seen = true, frame = 0;
  let lingers = 0;           // seconds for which a case has stayed at its end because the pointer rests on it
  let touched = false;       // the last press came from a finger or a pen, which leaves the page thinking that a pointer rests where it pressed
  addEventListener("pointerdown", (event) => { touched = event.pointerType !== "mouse"; }, { passive: true });
  // a finger on the words of a case is a reader: that case stays at its end, as one does that the visitor chose, until Play is pressed
  reading.addEventListener("pointerdown", (event) => { if (event.pointerType !== "mouse") chosen = true; }, { passive: true });
  let hand = null;           // the case in the visitor's hands
  let awake = 0;             // seconds for which the scene still answers to a touch, or comes to rest
  let turned = 0, speed = 0, drive = 0; // the ring, in degrees and degrees a second, and what an answer adds to its speed
  let due = 0;               // how long ago the silk was drawn
  let waves = [];            // the knocks that still run through the silk, whatever case is on
  const mood = { alarm: 0, open: 1, share: 0, fresh: true }; // the silk: how warm a refusal has made it, and how far it runs on past the ring. And how much of the budget its gauge shows. They follow the scene and never leap. fresh: a case has just come on
  const paint = (step = 0) => {
    const film = films[current], view = hand ? handed() : filmed(film, t), follow = resting || still.matches ? 1 : 1 - Math.exp(-step * 2.4);
    mood.alarm = mix(mood.alarm, view.alarm, follow);
    mood.open = mix(mood.open, view.open, follow);
    mood.share = mood.fresh ? view.share : mix(mood.share, view.share, resting || still.matches ? 1 : 1 - Math.exp(-step * 6));
    mood.fresh = false;
    for (const way of view.ways) if (step && way.knock >= 0 && way.knock < step) { waves.push({ at: now - way.knock, force: way.force }); drive -= 40 * way.force; } // a knock pushes the ring back a little
    waves = waves.filter((x) => now - x.at < 2.6);
    tell(view);
    put(tabs[current], "--p", hand ? "0" : clamp(t / film.ends).toFixed(3));
    const busy = new Set();
    for (const { piece, x, y, scale, shown, met, flies } of view.ways) {
      const { el } = piece;
      busy.add(piece);
      piece.x = x;
      piece.y = y;
      fade(el, shown);
      if (shown < 0.004) continue;
      put(el, "transform", `translate(${x.toFixed(2)}px, ${y.toFixed(2)}px) translate(-50%, -50%) scale(${scale.toFixed(3)})`);
      el.classList.toggle("hot", piece.no && met);
      el.classList.toggle("flies", flies);
    }
    for (const piece of film.pieces) if (!busy.has(piece)) fade(piece.el, 0);
    if (film.more) {
      const { el, slot } = film.more, before = view.ways.filter((x) => x.gone).length, text = "+" + before;
      if (before > 0 && el.textContent !== text) el.textContent = text; // new words make the browser lay out the page again, the same words too
      put(el, "transform", `translate(${slot.x.toFixed(2)}px, ${slot.y.toFixed(2)}px) translate(-50%, -50%)`);
      film.more.up = resting || still.matches ? Number(before > 0) : before > 0 ? Math.min(1, film.more.up + step / 0.8) : 0; // it comes up by the clock, while it counts on
      fade(el, glide(film.more.up));
    }
    const knock = still.matches ? 0 : Math.max(0, ...waves.map((x) => touch(now - x.at) * x.force));
    put(disc, "--knock", knock.toFixed(3));
    put(ring, "transform", `rotate(${turned.toFixed(2)}deg)`);
    put(disc, "transform", `perspective(700px) rotateY(${(clamp((push.x - place.w / 2) / 500, -1) * 14 * push.held).toFixed(2)}deg) rotateX(${(clamp((place.h / 2 - push.y) / 260, -1) * 14 * push.held).toFixed(2)}deg) scale(${(1 - knock * 0.035).toFixed(4)})`);
    // the silk is soft and slow. So it is drawn some sixty times a second at most, also on a screen that shows twice as many, and
    // the requests have the rest of the time
    due += step;
    if (silk && (silk.moves || resting || hand) && (!step || resting || due >= 0.0125 * silk.every)) { due = 0; silk.draw(view); }
    return view;
  };
  const label = () => {
    pause.querySelector("span").textContent = playing ? "Pause" : "Play";
    pause.setAttribute("aria-label", `${playing ? "Pause" : "Play"} the cases`);
    pause.classList.toggle("stopped", !playing);
    onward.hidden = !hand?.over;
    const { acts, invite, loop, steps } = films[current];
    send.textContent = !hand ? invite : hand.over ? "Start again"
      : acts[loop ? (hand.owed || hand.i >= steps.length ? 1 : hand.i ? 2 : 0) : Math.min(hand.i + hand.owed, acts.length - 1)];
  };
  const show = (i) => {
    const alone = !frame && !before; // the page has just been opened, and there is no other case to wait for
    part(films[current]);
    current = i;
    t = alone ? 0 : -LEAD;
    lingers = 0;
    resting = false;
    mood.fresh = true;
    told = "";
    cases.forEach((el, k) => el.classList.toggle("on", k === i));
    tabs.forEach((el, k) => (k === i ? el.setAttribute("aria-current", "true") : el.removeAttribute("aria-current")));
    if (stage.offsetWidth) arrange(films[i]);
    label();
    paint();
  };
  const rest = () => { resting = true; t = films[current].ends; paint(); }; // the end of a film, standing still, with the line under its tab drawn to its end
  const finish = () => { playing = false; awake = still.matches ? 0 : 1.5; label(); rest(); go(); }; // what floats comes to rest first

  // a machine that cannot keep up gets a plainer silk, then one that moves in every second frame, and then one that stands still, never a coarse one
  // It counts the late frames of every 45, so that one long pause says nothing
  let frames = 0, late = 0, lost = 0;
  const watch = (delta) => {
    if (delta <= 0 || delta > 0.5 || !silk?.moves) return;
    frames += 1;
    if (delta > 0.0215) late += 1; // fewer than 47 a second
    if (delta > 0.045) lost += 1;  // fewer than 22
    if (frames < 45) return;
    if (silk.sharp && late > 22) { silk.sharp = false; silk.size(); } else if (silk.every < 2 && late > 22) silk.every = 2; else if (lost > 22) silk.moves = false;
    frames = late = lost = 0;
  };

  // Oxy has judged a request that the visitor sent
  const judge = (step) => {
    hand.judged = step;
    hand.share = step.share;
    if (step.kind === "passed") drive += films[current].loop ? 22 : 90;
    if (refuses(step)) {
      hand.struck = now;
      navigator.vibrate?.(30);
      if (still.matches) hand.alarm = 1;
    }
    if (!films[current].loop && !(asked && refuses(step))) aloud.textContent = step.kind === "control" ? `You ${step.request}: ${step.end}` : `${step.request}: ${step.status}, ${step.end}`;
  };
  const carry = (delta) => {
    const film = films[current], no = hand.judged && refuses(hand.judged), shut = hand.judged && (hand.judged.kind === "control" || no && film.shuts);
    hand.alarm = mix(hand.alarm, no ? 1 : 0, 1 - Math.exp(-delta * 4));
    hand.open = mix(hand.open, shut ? 0 : 1, 1 - Math.exp(-delta * 5));
    for (const flight of hand.flights) {
      flight.u += delta;
      const { step } = flight, meet = step.kind === "control" ? 0.35 : flight.pace.come;
      if (!flight.met && flight.u >= meet) { flight.met = true; judge(step); }
      if (step.kind === "passed" && flight.u >= meet + WEIGH + flight.pace.go * 0.6) hand.got = Math.max(hand.got, step.got); // the provider has it when it arrives, and not when Oxy lets it through
    }
    if (hand.owed && ready()) { launch(); label(); }
    // the case is over when its last answer is there and has been seen
    if (!hand.over && hand.i >= film.steps.length && hand.flights.every((x) => x.met) && now - hand.struck > 0.8) { hand.over = true; label(); }
  };

  const tick = (stamp) => {
    frame = 0;
    if (!seen || !(playing || awake > 0)) return;
    const delta = before ? (stamp - before) / 1000 : 0, step = Math.min(delta, 0.05);
    before = stamp;
    watch(delta);
    now += step;
    awake = Math.max(0, awake - step);
    push.x = mix(push.x, push.tx, 1 - Math.exp(-step * 9));
    push.y = mix(push.y, push.ty, 1 - Math.exp(-step * 9));
    push.held = mix(push.held, push.want, 1 - Math.exp(-step * 6));
    if (hand) carry(step);
    else if (playing) {
      const film = films[current], judged = film.steps.filter((x) => t >= x.meet).length;
      t += step;
      if (film.steps.filter((x) => t >= x.meet).length > judged && film.steps[judged].kind === "passed") drive += film.loop ? 18 : 70;
      if (t > film.ends) {
        // Nobody loses the words while reading them: a case stays while the pointer rests on it. A finger leaves no pointer
        // behind, and a pointer that was forgotten on the words holds a case for half a minute and no longer. A case that the
        // visitor chose stays at its end, and so does one whose words are selected, on a touch screen too. Otherwise the cases
        // follow each other round and round, until Pause is pressed. What knocks and floats goes on for as long as a case is held.
        const picked = getSelection();
        if (!picked.isCollapsed && reading.contains(picked.anchorNode) || !touched && reading.matches(":hover") && (lingers += step) < 30) film.ends = t;
        else if (chosen) return finish();
        else { film.ends = film.done + READ; show((current + 1) % films.length); }
      }
    }
    const view = paint(step);
    drive *= Math.exp(-step * 1.6);
    speed = mix(speed, view.judged?.kind === "control" ? 0 : 14 + drive, 1 - Math.exp(-step * 3));
    turned = (turned + speed * step) % 360;
    frame = requestAnimationFrame(tick);
  };
  const go = () => { if (!frame && seen && (playing || awake > 0)) { before = 0; frame = requestAnimationFrame(tick); } };

  // ---- the visitor's hand --------------------------------------------------------------------------
  const take = () => { // owed: the requests that were asked for and wait for their turn
    part(films[current]);
    hand = { film: films[current], i: 0, owed: 0, over: false, flights: [], judged: null, sent: null, share: 0, got: 0, alarm: 0, open: 1, struck: -1 };
    playing = resting = false;
    chosen = asked = true;
    told = aloud.textContent = "";
  };
  // the requests of a loop keep a distance; in the other cases the next one waits for the answer to the last, and for a free way
  const ready = () => {
    const last = hand.flights.at(-1);
    return !last || (hand.film.loop ? last.u >= (refuses(last.step) ? AGAIN : EVERY) : last.met && (!refuses(last.step) || last.u >= last.pace.come + 0.6));
  };
  const launch = () => {
    const { film } = hand, step = film.steps[hand.i];
    hand.i += 1;
    hand.owed -= 1;
    hand.sent = step;
    hand.flights.push({ step, u: 0, met: false, pace: film.loop ? LOOP : BRISK });
    awake = 7;
  };
  const act = () => {
    const { steps, loop } = films[current];
    if (!hand || hand.over) take();
    const left = steps.length - hand.i;
    if (!left) return; // the last answer is still on its way
    // a press sets the loop going, and the next one pauses it. In the other cases a press is one request, and a quick one waits for its turn
    hand.owed = loop ? (hand.owed ? 0 : left) : Math.min(hand.owed + 1, left);
    if (loop && !hand.owed && hand.judged) aloud.textContent = `${hand.judged.request}, ${hand.judged.money}`;
    if (still.matches) { // the answer is there at once, and nothing moves on the way to it
      let turns = steps.length + 2; // the loop has an end whatever a recording holds
      do carry(9); while ((hand.owed || hand.flights.some((x) => !x.met)) && --turns > 0);
      hand.alarm = refuses(hand.judged) ? 1 : 0;
      hand.open = hand.judged.kind === "control" || refuses(hand.judged) && hand.film.shuts ? 0 : 1;
      hand.struck = -1;
      hand.over = hand.i >= steps.length;
    } else if (hand.owed && ready()) launch();
    awake = still.matches ? 0 : 7;
    label();
    paint();
    go();
  };
  send.addEventListener("click", (event) => {
    if (!(films[current].loop && event.detail > 1)) act(); // a double click starts the loop and does not pause it again
  });
  send.addEventListener("keydown", (event) => { if (event.repeat) event.preventDefault(); }); // a key held down is one press

  // ---- the cases -----------------------------------------------------------------------------------
  const inAddress = () => films.findIndex((x) => "#" + x.id === location.hash);
  const open = (i) => {
    const mine = Boolean(hand);
    hand = null;
    chosen = asked = true;
    aloud.textContent = "";
    if (mine) { current = i; take(); awake = still.matches ? 0 : 3; } else if (!still.matches) playing = true;
    show(i);
    if (playing || mine) go(); else rest();
  };
  tabs.forEach((tab, i) => tab.addEventListener("click", (event) => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return; // that click belongs to the browser
    event.preventDefault();
    open(i);
    named = i;
    if (tab.hash !== location.hash) history.pushState(null, "", tab.hash);
  }));
  // Back from another part of the page leaves the case as the visitor left it; Back to another case opens that one
  let named = inAddress();
  addEventListener("popstate", () => {
    const i = inAddress();
    if (i === named || i < 0 && location.hash) return;
    named = i;
    open(Math.max(0, i));
  });
  pause.addEventListener("click", () => {
    const again = resting || hand;
    hand = null;
    playing = !playing;
    awake = 0;
    if (playing && again) show(current);
    label();
    go();
  });

  // the silk and the ring answer to the pointer, also when the film is over
  stage.addEventListener("pointermove", (event) => {
    if (!fine.matches || still.matches) return;
    const base = stage.getBoundingClientRect();
    push.tx = event.clientX - base.left;
    push.ty = event.clientY - base.top;
    if (!push.want) { push.x = push.tx; push.y = push.ty; }
    push.want = 1;
    if (!playing && pause.classList.contains("stopped") && !resting && !hand) return; // someone pressed Pause
    awake = Math.max(awake, 2);
    go();
  });
  stage.addEventListener("pointerleave", () => { push.want = 0; });

  // the words take their places before the first paint; the silk follows as soon as it is ready
  hero.classList.add("live");
  playing = !still.matches;
  pause.hidden = send.hidden = false;
  current = Math.max(0, inAddress());
  measure();
  show(current);
  if (playing) go(); else rest();
  // The places have moved: after a turn of the phone, or when the font has come. A canvas that gets a new size is black until it
  // is painted, so the silk is painted here also where it has stopped moving. On paper there is no stage to measure.
  const settle = () => {
    if (!stage.offsetWidth) return;
    measure();
    const view = paint();
    if (silk) silk.draw(view);
  };
  new ResizeObserver(settle).observe(stage);
  new IntersectionObserver((entries) => { seen = entries.at(-1).isIntersecting; go(); }).observe(stage);
  document.fonts.ready.then(settle);
  still.addEventListener("change", () => { if (still.matches && playing && !hand) finish(); }); // less motion, asked for in the middle of a film: it stands at its end
  const hang = () => {
    // when the graphics card takes the silk away it may come back, see below, and then it is as plain as this machine needed it
    weave(() => { if (silk) worn = { sharp: silk.sharp, every: silk.every, moves: silk.moves }; silk = null; }, (made) => {
      silk = made;
      if (!silk) return;
      if (worn) Object.assign(silk, worn);
      silk.size();
      silk.draw(paint());
      canvas.classList.add("on");
    });
  };
  requestAnimationFrame(() => setTimeout(hang));
  canvas.addEventListener("webglcontextrestored", hang);
})();
