// page.js: the menu that shows where the reader is, the table that counts up once, and the viewer of the dashboard's pictures.
// Without it the table stands complete, and the links open the picture files themselves.
(() => {
  "use strict";

  // ---- the menu --------------------------------------------------------------
  const places = new Map([...document.querySelectorAll(".top nav a[href^='#']:not(.pill)")].map((a) => [document.querySelector(a.hash), a]));
  const watch = new IntersectionObserver((entries) => {
    for (const { target, isIntersecting } of entries) {
      if (isIntersecting) places.get(target).setAttribute("aria-current", "true");
      else places.get(target).removeAttribute("aria-current");
    }
  }, { root: self === top ? null : document, rootMargin: "-40% 0px -59% 0px" }); // a line across the page: only one part lies on it. In a frame, as in a preview, the margin counts only with a root
  for (const part of places.keys()) watch.observe(part);

  // ---- old runs: a page that is no longer rebuilt says so itself, without asking anybody ----
  for (const words of document.querySelectorAll(".stale")) words.hidden = Date.now() - Date.parse(words.dataset.at) <= words.dataset.days * 864e5;

  const still = matchMedia("(prefers-reduced-motion: reduce)");

  // ---- the table: its requests are counted up once, when it comes into sight, in under five seconds ----
  // The page holds it complete: every row, every figure, and a mark for each request. Here the marks come in one after the
  // other in the order of the recording, the figures count up to what the page says, and the row that a mark belongs to lights
  // up. Then it stands. A pointer on a mark shows its row. Without this script, with reduced motion and on paper it simply stands.
  {
    const board = document.querySelector(".board"), marks = [...board.querySelectorAll(".marks li")];
    const counts = new Map([...board.querySelectorAll("[data-count]")].map((e) => [e.dataset.count, { el: e, row: e.closest("tr"), all: e.textContent }]));
    const light = (kind) => { for (const [name, { row }] of counts) row.classList.toggle("now", name === kind); };
    let timer = 0, done = still.matches, came = 0;
    const end = () => { // as the page was written
      clearTimeout(timer);
      done = true;
      for (const { el, all } of counts.values()) el.textContent = all;
      for (const mark of marks) mark.classList.remove("waits");
      light(null);
    };
    const step = () => {
      if (came === marks.length) { timer = setTimeout(end, 500); return; }
      const mark = marks[came++], count = counts.get(mark.dataset.kind);
      mark.classList.remove("waits");
      count.el.textContent = Number(count.el.textContent) + 1;
      light(mark.dataset.kind);
      timer = setTimeout(step, Math.min(210, 4000 / marks.length)); // however many a recording holds, it is over in under five seconds
    };
    if (!done) {
      for (const { el } of counts.values()) el.textContent = "0";
      for (const mark of marks) mark.classList.add("waits");
      new IntersectionObserver((entries, seen) => { // its rows are in sight, or as much of it as fills half the screen
        const { isIntersecting, intersectionRatio, intersectionRect } = entries.at(-1);
        if (!isIntersecting || intersectionRatio < 0.55 && intersectionRect.height < innerHeight / 2) return;
        seen.disconnect();
        if (!done) timer = setTimeout(step, 250);
      }, { threshold: [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6] }).observe(board.querySelector(".ledger"));
      addEventListener("beforeprint", end);
      still.addEventListener("change", () => { if (still.matches) end(); });
    }
    const list = board.querySelector(".marks");
    list.addEventListener("pointerover", (event) => { if (done) light(event.target.dataset.kind ?? null); });
    list.addEventListener("pointerleave", () => { if (done) light(null); });
  }

  // ---- a link to a recorded case opens it: each is folded under its number ----
  const unfold = () => { const folded = /-record$/.test(location.hash) && document.querySelector(location.hash + " > details"); if (folded) folded.open = true; };
  addEventListener("hashchange", unfold);
  unfold();

  // ---- each part settles into its place like a feather, once, when it comes into sight ----
  // It takes its own time and not that of the wheel. What comes into sight together follows one after the other. What is on the
  // screen when the page opens is simply there, and so is what a jump has passed over.
  if (!still.matches) {
    const root = self === top ? null : document, waiting = new Set();
    const settle = async (el, after) => {
      waiting.delete(el);
      if (el.matches(".face")) { // a portrait comes up when its picture is there, and does not pop into an empty ring
        await Promise.race([Promise.allSettled([...el.querySelectorAll("img")].map((img) => img.decode())), new Promise((go) => { setTimeout(go, 1500); })]);
      }
      el.classList.remove("waits-below");
      if (!still.matches) el.animate([{ opacity: 0, translate: "0 1.25rem" }, { opacity: 1, translate: "0 0" }], { duration: 1300, delay: after, easing: "cubic-bezier(0.3, 0.5, 0.25, 1)", fill: "backwards" });
    };
    const comes = (entries, sight) => {
      const here = entries.filter((x) => x.isIntersecting).map((x) => x.target);
      here.forEach((el, i) => { sight.unobserve(el); settle(el, Math.min(i, 6) * 90); });
      if (here.length) for (const el of [...waiting]) if (el.getBoundingClientRect().bottom < 0) { waiting.delete(el); el.classList.remove("waits-below"); }
    };
    const inPage = new IntersectionObserver(comes, { root, rootMargin: "0px 0px -7% 0px" }), atEnd = new IntersectionObserver(comes, { root }); // the last lines of the page never rise above its lower edge
    const parts = [...document.querySelectorAll(`.opening > *, .band > :not(.opening, .risks, .path, .records, .makers, .proofs), .risks > li, .path > li, .records > *,
      .proofs > thead, .proofs > tbody > tr, .makers > li, .makers > li > *, .panel > :not(.opening, .ways), .ways > li, footer > *`)];
    const below = parts.filter((el) => el.getBoundingClientRect().top > innerHeight);
    for (const el of below) {
      waiting.add(el);
      el.classList.add("waits-below");
      (el.closest("footer") ? atEnd : inPage).observe(el);
    }
    // and the ring of the planted bugs draws itself
    const ring = document.querySelector(".barbs"), line = ring && ring.querySelector("mask circle:not(.faint)");
    if (line && ring.getBoundingClientRect().top > innerHeight) {
      ring.classList.add("undrawn");
      new IntersectionObserver((entries, sight) => {
        if (!entries.at(-1).isIntersecting) return;
        sight.disconnect();
        const drawn = () => ring.classList.remove("undrawn");
        line.animate([{ strokeDashoffset: 1 }, { strokeDashoffset: 0 }], { duration: 2400, easing: "cubic-bezier(0.45, 0, 0.25, 1)", fill: "forwards" }).finished.then(drawn, drawn);
      }, { root, threshold: 0.3 }).observe(ring);
    }
  }

  // ---- the light round the makers' portraits: once round each time they come into sight, and on for as long as a mouse is on the card ----
  for (const face of document.querySelectorAll(".face")) {
    new IntersectionObserver((entries) => face.classList.toggle("lit", entries.at(-1).isIntersecting), { threshold: 0.6 }).observe(face);
    const card = face.closest("li");
    card.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") face.classList.add("held"); }); // a finger leaves no pointer behind that could go away
    card.addEventListener("pointerleave", () => face.classList.remove("held"));
  }

  // ---- the commands: one press copies them ----
  for (const copier of document.querySelectorAll(".copier")) {
    if (!navigator.clipboard) continue; // a page that is not served over HTTPS has none, and then there is no button
    const heard = copier.nextElementSibling;
    let back = 0;
    copier.hidden = false;
    copier.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(copier.previousElementSibling.textContent);
        copier.textContent = heard.textContent = "Copied";
      } catch {
        copier.textContent = heard.textContent = "Not copied: select the lines";
      }
      clearTimeout(back);
      back = setTimeout(() => { copier.textContent = "Copy the commands"; heard.textContent = ""; }, 2400);
    });
  }

  // ---- the audit log of a case opens at the request that Oxy refused: that row is what the case is about ----
  for (const log of document.querySelectorAll(".log")) {
    log.closest("details").addEventListener("toggle", (event) => {
      const no = log.querySelector("tr.no");
      if (event.target.open && no) log.scrollTop += no.getBoundingClientRect().top - log.getBoundingClientRect().top - (log.clientHeight - no.offsetHeight) / 2;
    });
  }

  // ---- the ring of the planted bugs: its silk parts under a pointer ----
  // It gives way just where the pointer is, and only there. A petal is long: it was moved as a whole by the place of its pearl,
  // so the silk parted a good way beside the pointer. Now every point of a petal, of its edge and of a pearl slides round the
  // middle of the ring by how near it is to the pointer: the silk bends, opens under it and closes behind it. At the pointer itself
  // nothing moves and there is no step from one side to the other. The opening follows the pointer a little late, and swings
  // shut on a spring when it has gone. A finger that touches the ring parts it for a moment. Nothing here moves by itself.
  const ringOf = document.querySelector(".count");
  if (ringOf && ringOf.querySelector(".barbs")) {
    const WIDE = 18, FAR = 13; // in the ring's own 200 by 200: how wide the opening is to each side, and how far a point gives way at most. FAR has to stay below 1.3 times WIDE, or the petals would pass one another
    const lines = [...ringOf.querySelectorAll(".petals path, .edges path")].map((el) => ({ el, own: el.getAttribute("d"), now: "" }));
    const pearls = [...ringOf.querySelectorAll(".pearls circle")].map((el) => ({ el, own: el.getAttribute("cx") + " " + el.getAttribute("cy"), now: "" }));
    for (const part of [...lines, ...pearls]) part.now = part.own;
    let over = null, swing = 0, lift = 0, before = 0, held = 0, speed = 0; // held: how far the silk is open, from nothing to one
    const eye = { x: 100, y: 100 }; // the middle of the opening, on its way to the pointer
    const bend = () => {
      const angle = Math.atan2(eye.y - 100, eye.x - 100), reach = Math.max(40, Math.hypot(eye.x - 100, eye.y - 100));
      const slide = (same, a, b) => {
        const x = a - 100, y = b - 100, pull = held * Math.exp(0.5 - ((a - eye.x) ** 2 + (b - eye.y) ** 2) / (2 * WIDE * WIDE));
        if (Math.abs(pull) < 0.004) return same;
        const apart = Math.atan2(y, x) - angle, turn = Math.atan2(Math.sin(apart), Math.cos(apart)) * FAR / WIDE * pull, c = Math.cos(turn), s = Math.sin(turn); // the shorter way round
        return (100 + x * c - y * s).toFixed(2) + " " + (100 + x * s + y * c).toFixed(2);
      };
      for (const part of [...lines, ...pearls]) {
        const now = Math.abs(held) < 0.002 ? part.own : part.own.replace(/(-?[\d.]+) (-?[\d.]+)/g, slide);
        if (now === part.now) continue;
        part.now = now;
        if (part.el.localName === "path") part.el.setAttribute("d", now);
        else { const [x, y] = now.split(" "); part.el.setAttribute("cx", x); part.el.setAttribute("cy", y); }
      }
    };
    const sway = (stamp) => {
      const step = before ? Math.min((stamp - before) / 1000, 1 / 30) : 1 / 60;
      before = stamp;
      if (over) {
        const near = Math.abs(held) < 0.02 ? 1 : 1 - Math.exp(-step * 14);
        eye.x += (over.x - eye.x) * near;
        eye.y += (over.y - eye.y) * near;
      }
      speed += ((over ? 1 : 0) - held) * 80 * step - speed * 12 * step;
      held += speed * step;
      const rests = Math.abs((over ? 1 : 0) - held) < 0.002 && Math.abs(speed) < 0.01 && (!over || Math.hypot(over.x - eye.x, over.y - eye.y) < 0.05);
      if (rests) { held = over ? 1 : 0; speed = before = 0; }
      bend();
      swing = rests ? 0 : requestAnimationFrame(sway);
    };
    const touch = (event) => { // where the pointer is, in the ring's own 200 by 200
      const box = ringOf.getBoundingClientRect();
      over = { x: (event.clientX - box.left) / box.width * 200, y: (event.clientY - box.top) / box.height * 200 };
      if (!swing) swing = requestAnimationFrame(sway);
    };
    const away = () => { over = null; if (!swing) swing = requestAnimationFrame(sway); };
    ringOf.addEventListener("pointermove", (event) => { if (event.pointerType === "mouse" && !still.matches) touch(event); });
    ringOf.addEventListener("pointerleave", away);
    ringOf.addEventListener("pointerdown", (event) => {
      if (event.pointerType === "mouse" || still.matches) return;
      touch(event);
      clearTimeout(lift);
      lift = setTimeout(away, 260);
    }, { passive: true });
  }

  // ---- the mark at the end: it is weighed once, when it comes into sight, and leans to a pointer ----
  // The text beside it tells of a heart weighed against the feather. So the feather tips like the pan of a scale and comes
  // to rest, in under three seconds, once. After that only a pointer moves it.
  const maat = document.querySelector(".maat"), feather = maat && maat.querySelector("img");
  if (feather) {
    new IntersectionObserver((entries, seen) => {
      if (!entries.at(-1).isIntersecting) return;
      if (!still.matches) feather.classList.add("weighed");
      seen.disconnect();
    }, { threshold: 0.8 }).observe(feather);
    let lean = 0, x = 0, y = 0, tx = 0, ty = 0;
    const tilt = () => {
      lean = 0;
      x += (tx - x) * 0.12;
      y += (ty - y) * 0.12;
      const rests = Math.abs(tx - x) + Math.abs(ty - y) < 0.002;
      feather.style.transform = rests && !tx && !ty ? "" : `perspective(40rem) rotateX(${(-y * 14).toFixed(2)}deg) rotateY(${(x * 16).toFixed(2)}deg)`;
      if (!rests) lean = requestAnimationFrame(tilt);
    };
    maat.addEventListener("pointermove", (event) => {
      if (event.pointerType !== "mouse" || still.matches) return;
      const box = feather.getBoundingClientRect();
      tx = Math.max(-1, Math.min(1, (event.clientX - box.left - box.width / 2) / box.width));
      ty = Math.max(-1, Math.min(1, (event.clientY - box.top - box.height / 2) / box.height));
      if (!lean) lean = requestAnimationFrame(tilt);
    });
    maat.addEventListener("pointerleave", () => { tx = ty = 0; if (!lean) lean = requestAnimationFrame(tilt); });
  }

  // ---- the viewer ------------------------------------------------------------
  const viewer = document.querySelector(".viewer");
  const table = viewer.querySelector(".table");
  const says = viewer.querySelector(".says");
  const picks = [...viewer.querySelectorAll("[data-shot]")];
  const zooms = Object.fromEntries([...viewer.querySelectorAll("[data-zoom]")].map((b) => [b.dataset.zoom, b]));
  const STEP = 1.5;
  let img, full, wide = 0, goal = 0, moving = 0, atHome = true;

  // The widths of the picture that matter: all of it on the screen, the one it opens with,
  // and the closest. "full" is its size in the dashboard. A picture that would be small print
  // when all of it is on the screen, as on a phone, opens in the size of the dashboard.
  const range = () => {
    const box = getComputedStyle(table);
    const w = table.clientWidth - parseFloat(box.paddingLeft) - parseFloat(box.paddingRight);
    const h = table.clientHeight - parseFloat(box.paddingTop) - parseFloat(box.paddingBottom);
    const whole = Math.max(80, Math.min(w, h * full.w / full.h, full.w * 2));
    return { whole, home: whole < full.w * 0.8 ? full.w : whole, most: Math.max(full.w * 3, whole) };
  };
  const label = () => {
    const { whole, home, most } = range();
    zooms.out.setAttribute("aria-disabled", goal <= whole + 1);
    zooms.fit.setAttribute("aria-disabled", Math.abs(goal - whole) < 1);
    zooms.in.setAttribute("aria-disabled", goal >= most - 1);
    table.classList.toggle("near", goal > home * 1.05);
  };
  // the picture gets a width, and its point (fx, fy) comes to lie at (x, y) on the screen
  const place = (to, { fx, fy, x, y }) => {
    wide = to;
    img.style.width = to + "px";
    img.style.height = to * full.h / full.w + "px";
    const at = img.getBoundingClientRect();
    table.scrollLeft += at.left + fx * at.width - x;
    table.scrollTop += at.top + fy * at.height - y;
  };
  const point = (x, y) => {
    const at = img.getBoundingClientRect();
    return { fx: Math.min(1, Math.max(0, (x - at.left) / at.width)), fy: Math.min(1, Math.max(0, (y - at.top) / at.height)), x, y };
  };
  const middle = () => {
    const at = table.getBoundingClientRect();
    return point(at.left + at.width / 2, at.top + at.height / 2);
  };
  const zoom = (to, about = middle(), glide = !still.matches) => {
    const { whole, home, most } = range();
    goal = Math.min(most, Math.max(whole, to));
    atHome = Math.abs(goal - home) < 1;
    cancelAnimationFrame(moving);
    label();
    if (!glide) return place(goal, about);
    const from = wide, target = goal;
    let begin;
    const step = (now) => {
      begin ??= now;
      const k = Math.min(1, (now - begin) / 220);
      place(from + (target - from) * (1 - (1 - k) ** 3), about);
      if (k < 1) moving = requestAnimationFrame(step);
    };
    moving = requestAnimationFrame(step);
  };

  const show = (id) => {
    const link = document.getElementById(id), opening = !viewer.open;
    full = { w: Number(link.dataset.width), h: Number(link.dataset.height) };
    img = new Image();
    img.src = link.href;
    img.alt = link.dataset.alt;
    img.draggable = false;
    table.replaceChildren(img);
    says.textContent = link.dataset.says;
    for (const pick of picks) pick.setAttribute("aria-pressed", pick.dataset.shot === id);
    if (opening) viewer.showModal();
    wide = goal = range().home;
    atHome = true;
    img.style.width = wide + "px";
    img.style.height = wide * full.h / full.w + "px";
    table.scrollTo(0, 0);
    label();
    if (opening && !still.matches) img.animate([{ transform: "scale(0.96)" }, { transform: "none" }], { duration: 280, easing: "cubic-bezier(0.16, 1, 0.3, 1)" });
  };

  // Back closes the viewer and leaves the reader on the page, as people expect of anything
  // that lies over a page. So opening it adds a step to the history, and closing takes it away.
  let leaving = false;
  const open = (id) => { show(id); history.pushState({ shot: id }, ""); };
  addEventListener("popstate", (event) => {
    const id = event.state?.shot;
    if (!id && !viewer.open && !leaving) return;
    event.stopImmediatePropagation(); // the film on the first screen does not start again
    leaving = false;
    if (id) show(id);
    else if (viewer.open) viewer.close();
  }, { capture: true }); // before live.js, which hears the same event and stands before this file
  viewer.addEventListener("close", () => {
    cancelAnimationFrame(moving);
    if (viewer.open || !history.state?.shot) return; // the event comes late: Forward may have opened it again
    leaving = true;
    history.back();
  });
  if (history.state?.shot) show(history.state.shot); // the page was loaded again with the viewer open

  for (const link of document.querySelectorAll("a.shot")) {
    link.addEventListener("click", (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return; // a tab of its own, as with any link
      event.preventDefault();
      open(link.id);
    });
  }
  for (const pick of picks) {
    pick.addEventListener("click", () => {
      if (pick.getAttribute("aria-pressed") === "true") return;
      show(pick.dataset.shot);
      history.replaceState({ shot: pick.dataset.shot }, "");
    });
  }
  viewer.querySelector(".close").addEventListener("click", () => viewer.close());
  const nearer = { in: () => zoom(goal * STEP), out: () => zoom(goal / STEP), fit: () => zoom(range().whole) };
  for (const [name, button] of Object.entries(zooms)) button.addEventListener("click", nearer[name]);
  table.addEventListener("keydown", (event) => {
    const act = !event.ctrlKey && !event.metaKey && !event.altKey && { "+": "in", "=": "in", "-": "out", 0: "fit" }[event.key];
    if (!act) return;
    event.preventDefault();
    nearer[act]();
  });
  table.addEventListener("wheel", (event) => { // a pinch on a touchpad arrives as a wheel with Ctrl
    if (!event.ctrlKey && !event.metaKey) return;
    event.preventDefault();
    zoom(goal * Math.exp(-Math.max(-60, Math.min(60, event.deltaY)) * 0.01), point(event.clientX, event.clientY), false);
  }, { passive: false });

  // a mouse drags the picture; a press that did not move is a click
  let grip = null, dragged = false;
  table.addEventListener("pointerdown", (event) => {
    dragged = false;
    if (event.pointerType === "mouse" && event.button === 0 && event.target === img) grip = { x: event.clientX, y: event.clientY, left: table.scrollLeft, top: table.scrollTop };
  });
  addEventListener("pointermove", (event) => {
    if (!grip) return;
    const dx = event.clientX - grip.x, dy = event.clientY - grip.y;
    if (!dragged && Math.hypot(dx, dy) < 5) return;
    dragged = true;
    table.classList.add("held");
    table.scrollTo(grip.left - dx, grip.top - dy);
  });
  const release = () => { grip = null; table.classList.remove("held"); };
  addEventListener("pointerup", release);
  addEventListener("pointercancel", release);
  table.addEventListener("click", (event) => {
    if (dragged || event.detail > 1) return; // the second press of a double click changes nothing
    if (event.target !== img) return viewer.close();
    const { home } = range();
    zoom(goal < home * 0.98 ? home : goal < home * 1.2 ? home * 2 : home, point(event.clientX, event.clientY));
  });

  // two fingers
  let pinch = null;
  const fingers = ({ touches: [a, b] }) => ({ x: (a.clientX + b.clientX) / 2, y: (a.clientY + b.clientY) / 2, apart: Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY) });
  table.addEventListener("touchstart", (event) => {
    if (event.touches.length !== 2) return;
    event.preventDefault();
    const now = fingers(event);
    pinch = { ...point(now.x, now.y), apart: now.apart, wide };
  }, { passive: false });
  table.addEventListener("touchmove", (event) => {
    if (!pinch || event.touches.length !== 2) return;
    event.preventDefault();
    const now = fingers(event);
    zoom(pinch.wide * now.apart / pinch.apart, { ...pinch, x: now.x, y: now.y }, false);
  }, { passive: false });
  for (const kind of ["touchend", "touchcancel"]) table.addEventListener(kind, () => { pinch = null; });

  // a turned phone or a new window size
  new ResizeObserver(() => { if (viewer.open) zoom(atHome ? range().home : goal, middle(), false); }).observe(table);
})();
