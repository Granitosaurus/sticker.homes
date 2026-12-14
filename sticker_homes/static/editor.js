// Sheet editor: the home's stickers on the left, the sheet's entries ("cart") on
// the right, a per-sticker editor dialog, and sheet builds. Ported from sticker-sheet's
// local GUI; the cart now lives on the server (autosaved), and builds run in
// the server's export queue.
(() => {
  const root = document.getElementById("editor");
  if (!root) return;
  const SHEET = +root.dataset.sheetId;
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[<>&"']/g, c => ({"<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;"}[c]));
  const uid = () => Math.random().toString(36).slice(2, 10);

  const FXD = {flip_h: false, flip_v: false, grayscale: 0, sepia: 0, saturate: 1, hue: 0, brightness: 1, contrast: 1, invert: false};
  const BD = {shape: "contour", edge: "plain", offset: 2, width: 0.35, radius: 4, tooth: 6, depth: 2};
  const SHAPE_LABEL = {contour: "Follow art", circle: "Circle", rect: "Box"};
  const EDGE_LABEL = {plain: "Smooth", zigzag: "Zigzag", scallop: "Scallop"};
  const BSLIDERS = [  // key, label, min, max, step, display, shown when
    ["offset", "Clearance", 1, 8, .25, v => v + " mm", () => true],
    ["width", "Line", .35, 1, .05, v => v.toFixed(2) + " mm", () => true],
    ["radius", "Corners", 0, 20, 1, v => v + " mm", b => b.shape === "rect"],
    ["tooth", "Tooth length", 4, 15, .5, v => v + " mm", b => b.edge !== "plain"],
    ["depth", "Tooth depth", 1, 4, .25, v => v + " mm", b => b.edge !== "plain"],
  ];
  const COLOUR = ["grayscale", "sepia", "saturate", "hue", "brightness", "contrast", "invert"];
  const PRESETS = [
    ["Original", {}],
    ["B&W", {grayscale: 1}],
    ["Noir", {grayscale: 1, contrast: 1.5, brightness: 1.05}],
    ["Sepia", {sepia: .85}],
    ["Vivid", {saturate: 1.6, contrast: 1.1}],
    ["Pastel", {saturate: .7, brightness: 1.15, contrast: .8}],
    ["Warm", {sepia: .3, saturate: 1.3}],
    ["Invert", {invert: true}],
  ];
  const SLIDERS = [
    ["brightness", "Brightness", 0, 2, .05, v => Math.round(v * 100) + "%"],
    ["contrast", "Contrast", 0, 2, .05, v => Math.round(v * 100) + "%"],
    ["saturate", "Saturation", 0, 3, .05, v => Math.round(v * 100) + "%"],
    ["hue", "Hue", -180, 180, 5, v => (v > 0 ? "+" : "") + v + "°"],
    ["grayscale", "Grayscale", 0, 1, .05, v => Math.round(v * 100) + "%"],
    ["sepia", "Sepia", 0, 1, .05, v => Math.round(v * 100) + "%"],
  ];

  const state = {
    lib: [], byId: {}, cart: [], opts: {}, limits: {},
    defsize: +(localStorage.getItem("homes-defsize") || 50),
  };

  async function api(method, url, body, isForm) {
    const r = await fetch(url, {
      method,
      headers: {"x-csrftoken": CSRF, ...(body && !isForm ? {"Content-Type": "application/json"} : {})},
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
      credentials: "same-origin",
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* non-JSON error page */ }
    if (!r.ok && !data.error) data.error = `Request failed (${r.status}).`;
    return data;
  }

  // --- effects: CSS filters in the same order the server applies its matrices
  function fxStyle(fx) {
    fx = {...FXD, ...fx};
    const f = [];
    if (fx.grayscale) f.push(`grayscale(${fx.grayscale})`);
    if (fx.sepia) f.push(`sepia(${fx.sepia})`);
    if (fx.saturate != 1) f.push(`saturate(${fx.saturate})`);
    if (fx.hue) f.push(`hue-rotate(${fx.hue}deg)`);
    if (fx.brightness != 1) f.push(`brightness(${fx.brightness})`);
    if (fx.contrast != 1) f.push(`contrast(${fx.contrast})`);
    if (fx.invert) f.push("invert(1)");
    return {filter: f.join(" ") || "none", transform: `scale(${fx.flip_h ? -1 : 1},${fx.flip_v ? -1 : 1})`};
  }
  function presetOf(fx) {
    for (const [name, p] of PRESETS) {
      const want = {...FXD, ...p};
      if (COLOUR.every(k => want[k] == fx[k])) return name;
    }
    return null;
  }
  function borderLabel(b) {
    const s = b.shape === "contour" ? "" : SHAPE_LABEL[b.shape].toLowerCase();
    return [s, b.edge === "plain" ? "" : b.edge].filter(Boolean).join(" ");
  }
  function fxLabel(fx) {
    const b = [];
    if (fx.flip_h) b.push("mirrored");
    if (fx.flip_v) b.push("flipped");
    const p = presetOf(fx);
    if (p && p !== "Original") b.push(p);
    if (!p) b.push("custom colours");
    return b.join(" · ");
  }
  function fixBorder(b) {
    for (const [k, , min, max] of BSLIDERS) b[k] = Math.min(Math.max(+b[k], min), max);
    b.depth = Math.min(b.depth, b.tooth / 2);
    return b;
  }
  // Largest print size (mm) before plain resampling has to enlarge the source.
  const nativeMM = s => Math.max(s.w, s.h) / (state.limits.dpi || 360) * 25.4;
  function softness(it) {
    const f = it.size / nativeMM(it);
    return f > 1.15 ? f : 0;
  }
  // The size slider moves in steps of 10 mm; the number box next to it takes
  // anything in SIZE_MIN..SIZE_MAX.
  const SIZE_MIN = 5, SIZE_MAX = 270, SLIDE_MIN = 10, SLIDE_MAX = 150, SLIDE_STEP = 10;
  const clampSize = (v, fallback) => Math.min(Math.max(+v || fallback, SIZE_MIN), SIZE_MAX);
  function setSlider(el, size) {
    // An in-between size shows at the nearest step; the number box has the exact one.
    el.min = SLIDE_MIN;
    el.max = Math.max(SLIDE_MAX, Math.ceil(size / SLIDE_STEP) * SLIDE_STEP);
    el.step = SLIDE_STEP;
    el.value = size;
  }
  // A size slider and number box that follow each other. `live` runs on every
  // step, `done` once the slider is let go or the typed value is committed.
  function bindSize(range, num, item, live, done) {
    setSlider(range, item().size);
    num.value = item().size;
    range.oninput = () => { item().size = +range.value; num.value = range.value; live(); };
    num.oninput = () => { item().size = clampSize(num.value, item().size); setSlider(range, item().size); live(); };
    range.onchange = done;
    num.onchange = () => { num.value = item().size; done(); };
  }
  const thumbURL = sha => `/img/${sha}.webp`;
  const previewURL = it => `/api/preview?d=${encodeURIComponent(JSON.stringify({sticker: it.sticker, size: it.size, fx: it.fx, border: it.border}))}`;

  // --- library grid
  function paintGrid() {
    const q = $("q").value.toLowerCase();
    const list = state.lib.filter(s => !q || s.name.toLowerCase().includes(q) || (s.tags || "").includes(q));
    const n = {};
    for (const it of state.cart) n[it.sticker] = (n[it.sticker] || 0) + 1;
    $("libnote").innerHTML = state.lib.length ? ""
      : `This home has no stickers yet. <a class="link" href="${esc(root.dataset.homeEdit)}">Add some</a> first.`;
    const g = $("grid");
    g.replaceChildren(...list.map(s => {
      const el = document.createElement("div");
      el.className = "sticker-tile cursor-pointer" + (n[s.id] ? " ring-2 ring-primary" : "");
      el.title = "Click to add with effects";
      el.innerHTML = `
        ${n[s.id] ? `<span class="badge badge-primary badge-sm absolute top-1.5 left-1.5 z-10">×${n[s.id]}</span>` : ""}
        <button class="btn btn-circle btn-xs btn-primary absolute top-1.5 right-1.5 z-10" title="Quick add (${state.defsize} mm, no effects)">+</button>
        <div class="art checker rounded-xl"><img class="die-cut" loading="lazy" src="${thumbURL(s.sha)}" alt=""></div>
        <div class="mt-1 text-xs font-semibold truncate">${esc(s.name)}</div>
        ${s.mine ? "" : `<div class="text-[10px] opacity-60 truncate">${esc(s.credit || "@" + s.owner)}</div>`}`;
      el.onclick = () => openEditor(newItem(s));
      el.querySelector("button").onclick = e => { e.stopPropagation(); state.cart.push(newItem(s)); changed(); };
      return el;
    }));
  }
  function newItem(s) {
    return {id: uid(), sticker: s.id, name: s.name, sha: s.sha, w: s.w, h: s.h, size: state.defsize,
            fx: {...FXD}, border: {...BD}, usable: true};
  }

  // --- cart: one row per printed copy ("duplicate" is how you get more)
  const copyOf = it => ({...it, id: uid(), fx: {...it.fx}, border: {...it.border}});
  function subline(it) {
    const label = [fxLabel(it.fx), borderLabel(it.border)].filter(Boolean).join(" · ") || "original";
    const soft = softness(it);
    return `${it.usable ? "" : `<span class="text-error">no longer available · </span>`}${soft ? `<span class="text-warning">soft ×${soft.toFixed(1)} · </span>` : ""}${esc(label)}`;
  }
  function paintCart() {
    $("carthead").textContent = state.cart.length ? `On this sheet · ${state.cart.length}` : "On this sheet";
    const c = $("cart");
    if (!state.cart.length) {
      c.innerHTML = `<div class="text-sm text-base-content/60 py-6 text-center">Click a sticker to add it with effects and a cut line, or + to add it as is. The same sticker can go in several times with different settings.</div>`;
      return;
    }
    c.replaceChildren(...state.cart.map(it => {
      const el = document.createElement("div");
      el.className = "cart-item p-1.5 rounded-xl border-2 border-base-300 hover:border-base-content" + (it.usable ? "" : " unusable");
      el.innerHTML = `
        <div class="cart-thumb checker" title="Edit"><img src="${previewURL(it)}" alt=""></div>
        <div class="min-w-0 cursor-pointer txt" title="Edit ${esc(it.name)}">
          <div class="font-semibold text-sm truncate">${esc(it.name)}</div>
          <div class="text-xs text-base-content/60 truncate sub">${subline(it)}</div>
        </div>
        <div class="flex">
          <button class="btn btn-ghost btn-sm btn-square dup" title="Duplicate" aria-label="Duplicate">⧉</button>
          <button class="btn btn-ghost btn-sm btn-square rm" title="Remove" aria-label="Remove">✕</button>
        </div>
        <div class="cart-size">
          <input type="range" class="range range-xs range-primary flex-1 min-w-0" aria-label="Size of ${esc(it.name)}">
          <input type="number" class="input input-xs w-14 size-num" min="${SIZE_MIN}" max="${SIZE_MAX}" step="1" title="Longest side, mm" aria-label="Size of ${esc(it.name)} in mm">
          <span class="text-xs text-base-content/60">mm</span>
        </div>`;
      const thumb = el.querySelector(".cart-thumb img");
      // The preview is only re-rendered once the size settles: the server rate limits it.
      bindSize(el.querySelector("[type=range]"), el.querySelector(".size-num"), () => it, save, () => {
        el.querySelector(".sub").innerHTML = subline(it);
        thumb.src = previewURL(it);
      });
      el.querySelector(".cart-thumb").onclick = el.querySelector(".txt").onclick = () => openEditor(it);
      el.querySelector(".dup").onclick = () => { state.cart.splice(state.cart.indexOf(it) + 1, 0, copyOf(it)); changed(); };
      el.querySelector(".rm").onclick = () => { state.cart.splice(state.cart.indexOf(it), 1); changed(); };
      // The server refuses previews while it's busy (429): try again shortly.
      let tries = 0;
      thumb.onerror = () => { if (++tries <= 5) setTimeout(() => { thumb.src = previewURL(it); }, 1500 * tries); };
      return el;
    }));
  }
  function changed() { save(); paintCart(); paintGrid(); }

  // --- autosave (debounced PUT of the whole cart + sheet options)
  let saveTimer = null, saving = false, dirty = false;
  function save() {
    dirty = true;
    $("savestate").textContent = "saving…";
    clearTimeout(saveTimer);
    saveTimer = setTimeout(flush, 600);
  }
  // The server stores entries with a copy count (max 99): merge identical neighbours.
  function grouped(cart) {
    const out = [];
    let last = null;
    for (const {sticker, size, fx, border} of cart) {
      const key = JSON.stringify([sticker, size, fx, border]);
      if (key === last && out.at(-1).count < 99) out.at(-1).count++;
      else out.push({sticker, size, fx, border, count: 1});
      last = key;
    }
    return out;
  }
  async function flush() {
    if (saving) { saveTimer = setTimeout(flush, 300); return; }
    saving = true; dirty = false;
    const items = grouped(state.cart);
    const r = await api("PUT", `/api/sheets/${SHEET}/items`, {items, options: state.opts});
    saving = false;
    if (r.error) { $("savestate").innerHTML = `<span class="text-error">not saved: ${esc(r.error)}</span>`; return; }
    if (!dirty) $("savestate").textContent = "saved";
    showExport(r.export, true);
  }
  window.addEventListener("beforeunload", e => { if (dirty || saving) { e.preventDefault(); } });

  // --- sticker editor dialog
  let ed = null;
  function openEditor(src) {
    const existing = state.cart.includes(src) ? src : null;
    ed = {item: existing, d: {...src, fx: {...FXD, ...src.fx}, border: {...BD, ...src.border}}};
    $("edname").textContent = src.name;
    $("edimg").removeAttribute("src");
    bindSize($("edsizerange"), $("edsize"), () => ed.d, paintEditor, () => {});
    $("edok").textContent = existing ? "Save changes" : "Add to sheet";
    $("edcopy").style.display = existing ? "" : "none";
    $("presets").replaceChildren(...PRESETS.map(([name, p]) => {
      const b = document.createElement("button");
      b.className = "preset"; b.dataset.p = name;
      b.innerHTML = `<div class="art checker rounded-lg"><img src="${thumbURL(src.sha)}" alt=""></div>${esc(name)}`;
      Object.assign(b.querySelector("img").style, fxStyle(p));
      b.onclick = () => { for (const k of COLOUR) ed.d.fx[k] = k in p ? p[k] : FXD[k]; paintEditor(); };
      return b;
    }));
    paintEditor();
    $("ed").showModal();
    $("edok").focus();
  }
  function paintEditor() {
    const {d} = ed, fx = d.fx;
    fixBorder(d.border);
    for (const b of $("shapes").children) b.classList.toggle("btn-primary", b.dataset.v === d.border.shape);
    for (const b of $("edges").children) b.classList.toggle("btn-primary", b.dataset.v === d.border.edge);
    for (const [k, , , , , show, when] of BSLIDERS) {
      $("bsl_" + k).value = d.border[k]; $("bout_" + k).textContent = show(d.border[k]);
      $("bsl_" + k).parentElement.style.display = when(d.border) ? "" : "none";
    }
    $("bsl_depth").max = Math.min(4, d.border.tooth / 2);
    for (const b of document.querySelectorAll("[data-tog]")) b.classList.toggle("btn-primary", fx[b.dataset.tog]);
    $("fx_invert").checked = fx.invert;
    const p = presetOf(fx);
    for (const b of $("presets").children) b.classList.toggle("on", b.dataset.p === p);
    for (const [k, , , , , show] of SLIDERS) { $("sl_" + k).value = fx[k]; $("out_" + k).textContent = show(fx[k]); }
    const native = Math.floor(nativeMM(d)), soft = softness(d);
    ed.info = `${d.w}×${d.h} px source · sharp up to ${native} mm at ${state.limits.dpi} dpi`;
    $("edsoft").className = "text-xs " + (soft ? "text-warning" : "text-base-content/60");
    $("edsoft").textContent = soft
      ? `At ${d.size} mm the source is enlarged ×${soft.toFixed(1)} by plain resampling, so it will print soft. Under ${native} mm stays crisp.`
      : "";
    schedulePreview();
    showInfo();
  }
  function showInfo() {
    const im = $("edimg"), px = state.limits.preview_px || 450;
    const perMM = Math.min(px / ed.d.size, state.limits.preview_max_px_per_mm || Infinity);
    const mm = v => (v / perMM).toFixed(0);
    $("edinfo").textContent = (im.naturalWidth && im.src ? `Cut size ≈ ${mm(im.naturalWidth)} × ${mm(im.naturalHeight)} mm · ` : "") + ed.info;
  }
  let pvTimer = null;
  function schedulePreview() {
    clearTimeout(pvTimer);
    $("edimg").classList.add("loading");
    pvTimer = setTimeout(() => {
      const url = previewURL(ed.d), im = $("edimg");
      if (im.getAttribute("src") === url) { im.classList.remove("loading"); return; }
      const pre = new Image();
      pre.onload = () => { if (previewURL(ed.d) === url) { im.src = url; im.classList.remove("loading"); im.onload = showInfo; } };
      pre.onerror = () => im.classList.remove("loading");
      pre.src = url;
    }, 180);
  }
  function buildControls() {
    const slider = (pre, [k, label, min, max, step]) =>
      `<div class="slider-row"><span>${label}</span><input type="range" class="range range-xs range-primary" id="${pre}sl_${k}" min="${min}" max="${max}" step="${step}"><output id="${pre}out_${k}" title="Reset"></output></div>`;
    $("sliders").innerHTML = SLIDERS.map(s => slider("", s)).join("");
    $("bsliders").innerHTML = BSLIDERS.map(s => slider("b", s)).join("");
    $("shapes").innerHTML = Object.entries(SHAPE_LABEL).map(([v, l]) => `<button class="btn btn-xs join-item" data-v="${v}">${l}</button>`).join("");
    $("edges").innerHTML = Object.entries(EDGE_LABEL).map(([v, l]) => `<button class="btn btn-xs join-item" data-v="${v}">${l}</button>`).join("");
    for (const b of $("shapes").children) b.onclick = () => { ed.d.border.shape = b.dataset.v; paintEditor(); };
    for (const b of $("edges").children) b.onclick = () => { ed.d.border.edge = b.dataset.v; paintEditor(); };
    for (const [k] of BSLIDERS) {
      $("bsl_" + k).oninput = e => { ed.d.border[k] = +e.target.value; paintEditor(); };
      $("bout_" + k).onclick = () => { ed.d.border[k] = BD[k]; paintEditor(); };
    }
    for (const [k] of SLIDERS) {
      $("sl_" + k).oninput = e => { ed.d.fx[k] = +e.target.value; paintEditor(); };
      $("out_" + k).onclick = () => { ed.d.fx[k] = FXD[k]; paintEditor(); };
    }
    for (const b of document.querySelectorAll("[data-tog]")) b.onclick = () => { ed.d.fx[b.dataset.tog] = !ed.d.fx[b.dataset.tog]; paintEditor(); };
    $("fx_invert").onchange = e => { ed.d.fx.invert = e.target.checked; paintEditor(); };
    $("edreset").onclick = () => { ed.d.fx = {...FXD}; ed.d.border = {...BD}; paintEditor(); };
    $("edcancel").onclick = () => $("ed").close();
    $("edok").onclick = () => {
      if (ed.item) Object.assign(ed.item, ed.d); else state.cart.push({...ed.d, id: uid()});
      $("ed").close(); changed();
    };
    $("edcopy").onclick = () => {
      state.cart.splice(state.cart.indexOf(ed.item) + 1, 0, {...ed.d, id: uid()});
      $("ed").close(); changed();
    };
    $("ed").addEventListener("keydown", e => {
      if (e.key === "Enter" && e.target.tagName !== "BUTTON") { e.preventDefault(); $("edok").click(); }
    });
  }

  // --- sheet options
  function bindOpts() {
    for (const k of ["gap", "margin", "angle_step"]) {
      const el = $(k), [, min, max] = state.limits.options[k];
      el.min = min; el.max = max; el.value = state.opts[k];
      el.oninput = () => { if (el.value !== "") { state.opts[k] = Math.min(Math.max(+el.value, min), max); save(); } };
    }
    for (const k of ["rotate", "fill", "backprint"]) {
      const el = $(k);
      el.checked = !!state.opts[k];
      el.onchange = () => { state.opts[k] = el.checked; save(); };
    }
    $("defsize").value = state.defsize;
    $("defsize").oninput = e => { state.defsize = Math.min(Math.max(+e.target.value || 50, 5), 270); localStorage.setItem("homes-defsize", state.defsize); };
  }

  // --- builds
  function status(html, kind) {
    $("status").innerHTML = html;
    $("status").className = "text-sm mt-3 min-h-5 " + (kind === "err" ? "text-error" : "text-base-content/80");
  }
  function showExport(e, quiet) {
    if (!e || e.status !== "done") {
      if (quiet) { $("openpdf").classList.add("hidden"); $("pages").replaceChildren(); if (!building) status(""); }
      return;
    }
    $("openpdf").href = e.pdf; $("openpdf").classList.remove("hidden");
    status(`${e.placed} stickers on ${e.pages} page${e.pages > 1 ? "s" : ""}${e.strategy ? " · " + esc(e.strategy) : ""}`);
    $("pages").replaceChildren(...e.previews.map((src, i) => {
      const a = document.createElement("a");
      a.href = src.replace(/\.jpg$/, ".png"); a.target = "_blank"; a.rel = "noopener";
      a.innerHTML = `<img class="sheet-page" src="${src}" alt="Page ${i + 1}"><div class="text-xs text-base-content/60 mt-1">Page ${i + 1} · click for full resolution</div>`;
      return a;
    }));
  }
  let building = false;
  $("build").onclick = async () => {
    if (!state.cart.length) return status("Add at least one sticker first.", "err");
    clearTimeout(saveTimer);
    await flush();
    building = true; $("build").disabled = true;
    const t0 = Date.now();
    let e = await api("POST", `/api/sheets/${SHEET}/export`);
    while (!e.error && (e.status === "queued" || e.status === "running")) {
      const secs = Math.round((Date.now() - t0) / 1000);
      status(`<span class="loading loading-spinner loading-xs"></span> ${e.status === "queued" && e.queue ? `Waiting in line (${e.queue} ahead)…` : "Laying out stickers…"} ${secs}s`);
      await new Promise(r => setTimeout(r, 1000));
      e = await api("GET", `/api/exports/${e.id}`);
    }
    building = false; $("build").disabled = false;
    if (e.error) return status(esc(e.error), "err");
    showExport(e);
  };

  $("q").oninput = paintGrid;
  $("clear").onclick = () => { if (!state.cart.length || confirm("Remove everything from this sheet?")) { state.cart = []; changed(); } };
  $("sizeall").onclick = () => { for (const it of state.cart) it.size = state.defsize; changed(); };

  // rename the sheet in place
  const titleEl = $("sheettitle");
  titleEl.onfocus = () => { titleEl.dataset.orig = titleEl.value; };
  titleEl.onkeydown = e => { if (e.key === "Enter") titleEl.blur(); };
  titleEl.onblur = async () => {
    if (titleEl.value === titleEl.dataset.orig || !titleEl.value.trim()) { titleEl.value = titleEl.dataset.orig || titleEl.value; return; }
    const r = await api("PATCH", `/api/sheets/${SHEET}`, {title: titleEl.value});
    if (r.error) { titleEl.value = titleEl.dataset.orig; status(esc(r.error), "err"); } else titleEl.value = r.title;
  };

  async function load() {
    const r = await api("GET", `/api/sheets/${SHEET}`);
    if (r.error) return status(esc(r.error), "err");
    state.lib = r.library; state.limits = r.limits; state.opts = r.options;
    for (const s of r.library) state.byId[s.id] = s;
    state.cart = r.items.flatMap(({count, ...it}) =>
      Array.from({length: count}, () => copyOf({...it, fx: {...FXD, ...it.fx}, border: {...BD, ...it.border}})));
    buildControls(); bindOpts(); paintGrid(); paintCart();
    showExport(r.export);
  }
  load();
})();
