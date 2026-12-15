// Sticker builder: pick one part per layer, see it live, save it as a sticker.
// The saved PNG is rendered by the server from the same JSON (generators.py), so
// keep `compose` in step with `compose_svg` there.
(() => {
  const root = document.querySelector("[data-builder]");
  if (!root) return;
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const $ = sel => root.querySelector(sel);
  const preview = $("[data-preview]"), tabs = $("[data-tabs]"), colors = $("[data-colors]");
  const grid = $("[data-options]"), status = $("[data-status]"), line = $("[data-line]");
  const SVG = "http://www.w3.org/2000/svg";
  const PALETTE = ["#FFFFFF", "#FFD6E0", "#FFE9A8", "#B8E8C0", "#BFE3FF", "#D8C8FF",
    "#FF7A59", "#F4C430", "#2F9E8F", "#3B6FD4", "#7B4BB5", "#8B5A2B", "#2B2B2B"];

  let gen, active = 0;
  const sel = {parts: {}, colors: {}, stroke: "#000000", mirror: false};

  // hair, beards and glasses take their colour on their lines: keep those readable
  const INK_PALETTE = PALETTE.slice(6);

  const pick = a => a[Math.floor(Math.random() * a.length)];
  let uid = 0;
  // Fill in a part's colours (keep in step with generators.paint): {{FILL}} is
  // paper, {{INK}} the part's own colour on its lines, {{STROKE}} the line colour
  // of the whole sticker. {{UID}} names a clip path; the preview and a thumbnail
  // can show the same part, so every copy gets its own id.
  function paint(frag, L) {
    const paper = sel.colors[L.color_from || L.key] || "#FFFFFF";
    const ink = sel.colors[L.ink_from || L.key] || sel.stroke;
    return frag.replaceAll("{{FILL}}", paper).replaceAll("{{INK}}", ink)
      .replaceAll("{{STROKE}}", sel.stroke).replaceAll("{{UID}}", `part-clip-${++uid}`);
  }
  // The chosen part of one layer, coloured; "" when the layer is off.
  function fragment(L) {
    const id = sel.parts[L.key];
    if (!id) return "";
    return paint(L.options.find(o => o.id === id).svg, L);
  }

  // Default view, widened to hold every chosen part (a few poses overflow it).
  // Keep in step with generators.view_for.
  function viewFor() {
    let [x0, y0, w, h] = gen.view, x1 = x0 + w, y1 = y0 + h;
    for (const L of gen.layers) {
      const id = sel.parts[L.key];
      if (!id || L.into) continue;
      const [bx, by, bw, bh] = L.options.find(o => o.id === id).box;
      x0 = Math.min(x0, bx - 24); y0 = Math.min(y0, by - 24);
      x1 = Math.max(x1, bx + bw + 24); y1 = Math.max(y1, by + bh + 24);
    }
    return [x0, y0, x1 - x0, y1 - y0];
  }

  const option = L => L.options.find(o => o.id === sel.parts[L.key]);

  // Shrink a print into the strip of shirt an open jacket leaves.
  // Keep in step with generators.fit_print.
  function fitPrint(frag, box, slot) {
    if (!slot) return frag;
    const [bx, by, bw, bh] = box, [sx, sy, sw, sh] = slot;
    const k = Math.min(1, sw / bw, sh / bh);
    const cx = sx + sw / 2;
    const cy = Math.min(Math.max(by + bh / 2, sy + k * bh / 2), sy + sh - k * bh / 2);
    const tx = cx - k * (bx + bw / 2), ty = cy - k * (by + bh / 2);
    return `<g transform="translate(${tx.toFixed(2)} ${ty.toFixed(2)}) scale(${k.toFixed(4)})">${frag}</g>`;
  }

  function compose(view) {
    const [x, , w] = view;
    let body = "";
    for (const L of gen.layers) {
      let frag = L.into ? "" : fragment(L);
      if (!frag) continue;
      for (const S of gen.layers) {
        if (S.into !== L.key) continue;
        let inner = fragment(S);
        if (inner) inner = fitPrint(inner, option(S).box, option(L).slot);
        frag = frag.replaceAll(`{{${S.key}}}`, inner);
      }
      body += L.transform ? `<g transform="${L.transform}">${frag}</g>` : frag;
    }
    return sel.mirror ? `<g transform="translate(${2 * x + w} 0) scale(-1 1)">${body}</g>` : body;
  }

  function drawPreview() {
    const view = viewFor();
    preview.setAttribute("viewBox", view.join(" "));
    preview.innerHTML = compose(view);
  }

  function thumb(L, o) {
    // frame on the layer's usual box, widened for parts that overflow it
    const [lx, ly, lw, lh] = L.box, pad = 10;
    const x = Math.min(lx, o ? o.box[0] : lx), y = Math.min(ly, o ? o.box[1] : ly);
    const w = Math.max(lx + lw, o ? o.box[0] + o.box[2] : 0) - x;
    const h = Math.max(ly + lh, o ? o.box[1] + o.box[3] : 0) - y;
    const s = document.createElementNS(SVG, "svg");
    s.setAttribute("viewBox", `${x - pad} ${y - pad} ${w + 2 * pad} ${h + 2 * pad}`);
    s.setAttribute("class", "w-full h-16");
    s.setAttribute("aria-hidden", "true");
    // a print takes its colour from the outfit it's on, so show it in line colour here
    if (L.into) s.setAttribute("color", sel.stroke);
    let frag = o ? paint(o.svg, L) : "";
    frag = frag.replace(/\{\{[a-z_]+\}\}/g, ""); // empty slots
    s.innerHTML = L.transform ? `<g transform="${L.transform}">${frag}</g>` : frag;
    return s;
  }

  function tile(L, o) {
    const b = document.createElement("button");
    b.type = "button";
    const on = (sel.parts[L.key] || null) === (o ? o.id : null);
    b.className = "rounded-xl border-2 p-1 bg-white text-neutral-900 hover:border-primary text-xs " +
      (on ? "border-primary ring-2 ring-primary" : "border-neutral-300");
    b.title = o ? o.label : "None";
    b.setAttribute("aria-pressed", on ? "true" : "false");
    if (o) b.append(thumb(L, o));
    else {
      const none = document.createElement("div");
      none.className = "h-16 flex items-center justify-center text-neutral-500";
      none.textContent = "None";
      b.append(none);
    }
    const label = document.createElement("div");
    label.className = "truncate";
    label.textContent = o ? o.label : "";
    b.append(label);
    b.addEventListener("click", () => { sel.parts[L.key] = o ? o.id : null; render(); });
    return b;
  }

  function swatch(color, current, onPick) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "w-6 h-6 rounded-full border-2 " + (current === color ? "border-primary ring-2 ring-primary" : "border-base-content/30");
    b.style.background = color;
    b.title = color;
    b.setAttribute("aria-label", color);
    b.addEventListener("click", () => onPick(color));
    return b;
  }

  function colourRow(label, current, onPick) {
    const wrap = document.createElement("div");
    wrap.className = "flex flex-wrap items-center gap-1.5";
    const t = document.createElement("span");
    t.className = "text-sm font-semibold mr-1";
    t.textContent = label;
    wrap.append(t);
    for (const c of PALETTE) wrap.append(swatch(c, current.toUpperCase(), onPick));
    const custom = document.createElement("input");
    custom.type = "color";
    custom.value = current;
    custom.className = "w-7 h-7 p-0 border-0 bg-transparent cursor-pointer";
    custom.setAttribute("aria-label", `${label}: custom colour`);
    custom.addEventListener("input", () => onPick(custom.value.toUpperCase(), true));
    wrap.append(custom);
    return wrap;
  }

  function render() {
    drawPreview();
    const L = gen.layers[active];
    tabs.replaceChildren(...gen.layers.map((l, i) => {
      const a = document.createElement("button");
      a.type = "button";
      a.setAttribute("role", "tab");
      a.className = "tab " + (i === active ? "tab-active" : "");
      a.textContent = l.label;
      a.addEventListener("click", () => { active = i; render(); });
      return a;
    }));
    // a part's own colour sits with its parts; the line colour is the whole sticker's
    // only when the chosen part shows it (Bald has no hair to colour)
    const o = option(L), own = L.fill && o &&
      (o.svg.includes("{{INK}}") || (!L.color_from && o.svg.includes("{{FILL}}")));
    colors.replaceChildren(...(own ? [colourRow(`${L.fill_label || L.label} colour`, sel.colors[L.key], c => { sel.colors[L.key] = c; render(); })] : []));
    colors.hidden = !own;
    line.replaceChildren(colourRow("Line colour", sel.stroke, c => { sel.stroke = c; render(); }));
    grid.replaceChildren(...(L.required ? [] : [tile(L, null)]), ...L.options.map(o => tile(L, o)));
  }

  function randomise() {
    for (const L of gen.layers) {
      sel.parts[L.key] = Math.random() < (L.chance ?? 1) ? pick(L.options).id : null;
      if (L.fill) sel.colors[L.key] = pick(L.ink ? INK_PALETTE : PALETTE);
    }
    sel.mirror = Math.random() < 0.5;
    $("[data-mirror]").checked = sel.mirror;
  }

  function say(text, link) {
    status.textContent = text || "";
    if (link) {
      status.append(" ");
      const a = document.createElement("a");
      a.href = link; a.className = "underline"; a.textContent = "View my stickers";
      status.append(a);
    }
  }

  async function save() {
    const btn = $("[data-save]");
    btn.disabled = true;
    say("Saving…");
    try {
      const r = await fetch(`/api/build/${gen.id}`, {
        method: "POST",
        headers: {"x-csrftoken": CSRF, "Content-Type": "application/json"},
        credentials: "same-origin",
        body: JSON.stringify({...sel, name: $("[data-name]").value}),
      });
      let d = {};
      try { d = await r.json(); } catch (e) { /* not JSON */ }
      if (!r.ok) say(d.error || `Couldn't save (${r.status}).`);
      else say(d.created ? "Saved to your stickers." : "You already have this exact sticker.", "/library?tab=mine");
    } catch (e) {
      say("Couldn't reach the server.");
    } finally {
      btn.disabled = false;
    }
  }

  $("[data-random]").addEventListener("click", () => { randomise(); render(); });
  $("[data-mirror]").addEventListener("change", e => { sel.mirror = e.target.checked; render(); });
  $("[data-save]")?.addEventListener("click", save);

  fetch(root.dataset.src, {credentials: "same-origin"})
    .then(r => r.json())
    .then(g => {
      gen = g;
      active = g.layers.findIndex(l => l.options.length > 1); // open on a real choice
      randomise();
      render();
    })
    .catch(() => say("Couldn't load this sticker set."));
})();
