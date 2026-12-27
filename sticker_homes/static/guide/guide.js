// Runs the 3D animations on /guide.
//
// One WebGL renderer draws every scene and the result is copied to each figure's own 2D canvas:
// browsers cap the number of live WebGL contexts, and a plain canvas scrolls, clips and sits in a
// <dialog> like any image. Only figures on screen are drawn. The text on the page never depends
// on this file: without JS or WebGL the guide reads as an article.
// Same ?v= as this file, so a release never mixes old and new code.
const v = new URL(import.meta.url).search;
const root = document.getElementById("guide");
const look = {x: 0, y: 0};
const stages = new Map();
let T, clamp, renderer, makers;

class Stage {
  constructor(el) {
    this.el = el;
    this.dialog = el.closest("dialog");
    this.name = el.dataset.scene;
    this.canvas = el.querySelector("canvas");
    this.ctx = this.canvas.getContext("2d");
    this.tags = el.querySelector("[data-tags]");
    this.state = {};
    this.built = new Map();
    this.visible = false;
    this.playing = true; // for everyone, by choice; each figure has a pause button
    this.started = false; // begins at 0 when the figure first comes into view
    this.t = 0;
    this.turn = {x: 0, y: 0};
    this.button = el.querySelector("[data-play]");
    this.button.hidden = false;
    this.button.addEventListener("click", () => { this.playing = !this.playing; this.paintButton(); });
    this.paintButton();
    this.drag();
    new ResizeObserver(() => this.resize()).observe(this.canvas);
    new IntersectionObserver(es => {
      const e = es.at(-1);
      this.visible = e.isIntersecting; this.dirty = true;
      if (e.intersectionRatio >= 0.35) this.started = true;
    }, {threshold: [0, 0.35]}).observe(el);
  }

  /** On screen? A closed dialog keeps its layout, so the observer alone would say yes. */
  get showing() {
    if (this.dialog && !this.dialog.open) { this.t = 0; return false; } // starts over when opened
    return this.visible;
  }

  paintButton() {
    this.button.setAttribute("aria-label", this.playing ? "Pause animation" : "Play animation");
    this.button.dataset.play = this.playing ? "on" : "off";
  }

  resize() {
    const r = this.canvas.getBoundingClientRect(), dpr = Math.min(devicePixelRatio || 1, 2);
    this.w = r.width; this.h = r.height;
    this.canvas.width = Math.round(r.width * dpr); this.canvas.height = Math.round(r.height * dpr);
    this.dirty = this.resized = true;
  }

  /** Drag sideways to look around. Vertical swipes still scroll the page. */
  drag() {
    let from = null;
    this.canvas.addEventListener("pointerdown", e => { from = {x: e.clientX, y: e.clientY, tx: this.turn.x, ty: this.turn.y, moved: false}; this.canvas.setPointerCapture(e.pointerId); });
    this.canvas.addEventListener("pointermove", e => {
      if (!from) return;
      const dx = e.clientX - from.x, dy = e.clientY - from.y;
      if (Math.hypot(dx, dy) > 6) from.moved = true;
      this.turn.x = clamp(from.tx - dx * 0.006, -0.8, 0.8);
      if (e.pointerType === "mouse") this.turn.y = clamp(from.ty + dy * 0.004, -0.3, 0.4);
      this.dirty = true;
    });
    this.canvas.addEventListener("pointerup", e => { if (from && !from.moved) this.click(e); from = null; });
    this.canvas.addEventListener("pointercancel", () => { from = null; });
  }

  click(e) {
    const S = this.scene;
    if (!S?.pick) return;
    const r = this.canvas.getBoundingClientRect(), ray = new T.Raycaster();
    ray.setFromCamera(new T.Vector2((e.clientX - r.left) / r.width * 2 - 1, 1 - (e.clientY - r.top) / r.height * 2), this.camera);
    const hits = S.pick.map(([o], i) => [ray.intersectObject(o, true)[0]?.distance ?? Infinity, i]).sort((a, b) => a[0] - b[0]);
    if (hits[0][0] < Infinity) S.poke(hits[0][1]);
  }

  get top() {
    if (!this.built.has(this.name)) {
      const s = makers[this.name]();
      this.built.set(this.name, s);
      Object.assign(s.state, this.state);
      for (const [k, v] of Object.entries(this.state)) s.set?.(k, v);
    }
    return this.built.get(this.name);
  }
  get scene() { const s = this.top; return s.current || s; }

  /** [moment to show when paused, loop length] of what's on now. */
  get timing() {
    const s = this.top, mode = s.modes?.[this.state[s.modeKey || "mode"]] || Object.values(s.modes || {})[0];
    return mode || [this.scene.poster, this.scene.loop];
  }

  show(name) {
    if (name === this.name) return;
    this.name = name; this.t = 0; this.turn = {x: 0, y: 0}; this.dirty = this.fresh = true;
  }

  set(key, value) {
    this.state[key] = value;
    this.fresh = this.dirty = true;
    if (!makers) return;
    const s = this.top;
    s.state[key] = value;
    s.set?.(key, value);
    if (!s.keepTime) this.t = 0;
  }

  tag(S) {
    if (this.tagged === S) return;
    this.tagged = S;
    this.tags.replaceChildren(...S.labels.map(l => {
      const e = document.createElement(l.href ? "a" : "span");
      e.className = "tag" + (l.below ? " tag-below" : "") + (l.mid ? " tag-mid" : "");
      if (l.href) { e.href = l.href; e.setAttribute("aria-label", l.name); } // the text changes, the name doesn't
      const b = document.createElement("b"); e.append(b); l.b = b;
      l.el = e;
      return e;
    }));
  }

  draw(dt) {
    if (!this.w || !this.h) return;
    const S = this.scene, [poster, loop] = this.timing;
    if (this.playing) {
      if (this.started) this.t += dt;
      if (this.t > loop) this.t = 0;
    } else if (this.fresh) this.t = poster;
    this.fresh = false; this.dirty = false;
    S.t = this.t;
    S.update(this.t, this.playing ? dt : 0, look);

    // Camera: far enough back that the scene's `fit` box shows whatever the figure's shape.
    const V = S.view, cam = this.camera ||= new T.PerspectiveCamera(26, 1, 0.5, 80);
    const aspect = this.w / this.h, half = Math.tan(cam.fov * Math.PI / 360);
    const dist = Math.max(V.fit[1] / 2 / half, V.fit[0] / 2 / half / aspect) + 1.2;
    const az = V.az + this.turn.x + look.x * 0.05, el = clamp(V.el + this.turn.y + look.y * -0.02, 0.03, 1.45);
    cam.aspect = aspect; cam.updateProjectionMatrix();
    cam.position.set(V.at[0] + Math.sin(az) * Math.cos(el) * dist, V.at[1] + Math.sin(el) * dist, V.at[2] + Math.cos(az) * Math.cos(el) * dist);
    cam.lookAt(...V.at);

    const {width: w, height: h} = this.canvas, size = renderer.getSize(new T.Vector2());
    if (size.x < w || size.y < h) renderer.setSize(Math.max(size.x, w), Math.max(size.y, h), false);
    renderer.setViewport(0, 0, w, h); renderer.setScissor(0, 0, w, h);
    renderer.render(S.scene, cam);
    this.ctx.clearRect(0, 0, w, h);
    this.ctx.drawImage(renderer.domElement, 0, renderer.domElement.height - h, w, h, 0, 0, w, h);

    this.tag(S);
    if (this.resized) { for (const s of S.labels) s.size = null; this.resized = false; }
    const p = new T.Vector3();
    for (const l of S.labels) {
      const on = !l.when || l.when();
      l.el.classList.toggle("on", on);
      l.el.classList.toggle("active", !!l.active?.());
      const text = typeof l.text === "function" ? l.text() : l.text;
      if (l.shown !== text) { l.b.textContent = l.shown = text; l.size = null; }
      if (!on) continue;
      if (l.target.isObject3D) p.copy(l.off).applyMatrix4(l.target.matrixWorld); else p.set(...l.target);
      p.project(cam);
      l.size ||= [l.el.offsetWidth / 2 + 6, l.el.offsetHeight + 14]; // measured once: reading layout every frame is slow
      const [lw, lh] = l.size, y = (1 - p.y) / 2 * this.h;
      const corner = !l.below && !l.mid && Math.max(y, lh) - lh < 46 ? 42 : 0; // stay clear of the pause button
      const x = clamp((p.x + 1) / 2 * this.w, lw, Math.max(lw, this.w - lw - corner));
      l.el.style.transform = `translate(${x.toFixed(1)}px, ${(l.below || l.mid ? clamp(y, 4, this.h - lh) : clamp(y, lh, this.h - 4)).toFixed(1)}px)`;
    }
  }
}

// ------------------------------------------------------------------ page controls

/** Text that belongs to one choice: data-when="stage:key:value", or "stage:key:from:to". */
function paintNotes(name, key, value) {
  for (const n of root.querySelectorAll(`[data-when^="${name}:${key}:"]`)) {
    const [, , a, b] = n.dataset.when.split(":");
    n.hidden = b === undefined ? a !== String(value) : !(+value >= +a && +value <= +b);
  }
}
function choose(name, key, value) {
  for (const b of root.querySelectorAll(`button[data-stage="${name}"][data-key="${key}"]`)) b.setAttribute("aria-pressed", String(b.dataset.value === String(value)));
  paintNotes(name, key, value);
  stages.get(name)?.set(key, value);
}

function controls() {
  for (const b of root.querySelectorAll("button[data-stage]")) {
    b.addEventListener("click", () => choose(b.dataset.stage, b.dataset.key, b.dataset.value));
    if (b.getAttribute("aria-pressed") === "true") choose(b.dataset.stage, b.dataset.key, b.dataset.value);
  }
  for (const r of root.querySelectorAll("input[type=range][data-stage]")) {
    const out = root.querySelector(`output[for="${r.id}"]`);
    const go = () => { if (out) out.textContent = r.value.replace("-", "−") + (r.dataset.unit || ""); choose(r.dataset.stage, r.dataset.key, +r.value); };
    r.addEventListener("input", go); go();
  }
}

/** The walkthrough: the step in the middle of the screen picks the scene. */
function walkthrough() {
  const stage = stages.get("flow"), steps = [...root.querySelectorAll("[data-step]")];
  if (!stage || !steps.length) return;
  const pick = s => { for (const o of steps) o.classList.toggle("current", o === s); stage.show("step" + s.dataset.step); };
  const io = new IntersectionObserver(es => { for (const e of es) if (e.isIntersecting) pick(e.target); }, {rootMargin: "-55% 0px -44% 0px"});
  for (const s of steps) io.observe(s);
}

function webgl() {
  try {
    renderer = new T.WebGLRenderer({antialias: true, alpha: true, powerPreference: "low-power"});
  } catch { return false; }
  renderer.setPixelRatio(1); renderer.setScissorTest(true); renderer.setClearColor(0, 0);
  renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.PCFShadowMap;
  return true;
}

async function start() {
  controls(); // first: the choices switch the text too, whatever happens to the 3D
  try {
    const kit = await import("./kit.js" + v), scenes = await import("./scenes.js" + v);
    ({T, clamp} = kit);
    if (!webgl()) throw new Error("no WebGL");
    makers = scenes.make(kit);
  } catch (e) {
    console.warn("guide: showing the text only,", e.message);
    root.classList.add("no-3d");
    return;
  }
  for (const el of root.querySelectorAll("[data-scene]")) stages.set(el.dataset.name || el.dataset.scene, new Stage(el));
  for (const b of root.querySelectorAll('button[data-stage][aria-pressed="true"]')) stages.get(b.dataset.stage)?.set(b.dataset.key, b.dataset.value);
  for (const r of root.querySelectorAll("input[type=range][data-stage]")) stages.get(r.dataset.stage)?.set(r.dataset.key, +r.value);
  walkthrough();
  root.classList.add("has-3d");

  addEventListener("pointermove", e => { if (e.pointerType === "touch") return; look.x = e.clientX / innerWidth * 2 - 1; look.y = 1 - e.clientY / innerHeight * 2; }, {passive: true});
  let last = performance.now();
  const frame = now => {
    requestAnimationFrame(frame);
    if (now - last < 10) return; // skip every other frame on 120 Hz screens and faster; 60 and 90 Hz draw them all
    const dt = Math.min(0.1, (now - last) / 1000); last = now;
    if (!document.hidden) for (const s of stages.values()) if (s.showing && (s.playing || s.dirty || s.fresh)) s.draw(dt);
  };
  for (const s of stages.values()) s.fresh = true;
  requestAnimationFrame(frame);
  // Build the scenes further down while the page is idle, so none scrolls into view blank.
  const idle = window.requestIdleCallback || (f => setTimeout(f, 200)), todo = [...stages.values()];
  const warm = () => { const s = todo.shift(); if (!s) return; if (!s.started) s.draw(0); idle(warm); };
  idle(warm);
  root.stages = stages; // for tests and for poking at from the console
}
start();
