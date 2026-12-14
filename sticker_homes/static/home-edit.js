// Home page editor: pick the stickers (designs) a home collects, and manage
// its sheets. The layout of a sheet is edited in editor.js on its own page.
(() => {
  const root = document.getElementById("home-editor");
  if (!root) return;
  const HOME = +root.dataset.homeId;
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const $ = id => document.getElementById(id);
  const esc = s => String(s).replace(/[<>&"']/g, c => ({"<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;", "'": "&#39;"}[c]));
  const state = {
    lib: {mine: []}, stickers: [], sheets: [], scope: "mine", limits: {},
    // the public library is searched on the server (it may hold thousands), only on submit
    pub: {q: "", items: [], more: false, loaded: false, busy: false},
  };

  async function api(method, url, body, isForm) {
    const r = await fetch(url, {
      method,
      headers: {"x-csrftoken": CSRF, ...(body && !isForm ? {"Content-Type": "application/json"} : {})},
      body: body ? (isForm ? body : JSON.stringify(body)) : undefined,
      credentials: "same-origin",
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok && !data.error) data.error = `Request failed (${r.status}).`;
    return data;
  }
  const inHome = () => new Set(state.stickers.map(s => s.id));

  function adopt(d) {
    state.stickers = d.stickers; state.sheets = d.sheets;
    if (d.library) state.lib = d.library;
    paintAll();
  }
  async function change(body) {
    $("sheetmsg").textContent = "";
    const d = await api("POST", `/api/homes/${HOME}/stickers`, body);
    if (d.error) { $("sheetmsg").textContent = d.error; return; }
    adopt(d);
    if (d.problems?.length) $("sheetmsg").textContent = d.problems.join(" · ");
  }

  // ---- pick stickers
  function currentList() {
    if (state.scope === "public") return state.pub.items;
    const q = $("q").value.toLowerCase();
    return state.lib.mine.filter(s => !q || s.name.toLowerCase().includes(q) || (s.tags || "").includes(q) || (s.credit || "").toLowerCase().includes(q));
  }
  function paintGrid() {
    const have = inHome();
    const pub = state.scope === "public";
    const list = currentList();
    $("libnote").textContent = list.length ? ""
      : pub ? (state.pub.busy ? "Searching…" : state.pub.q ? `Nothing in the public library matches “${state.pub.q}”.` : "The public library is empty so far.")
      : (state.lib.mine.length ? "Nothing matches." : "No stickers yet: use + Upload.");
    $("more").classList.toggle("hidden", !(pub && state.pub.more));
    // "Select all" covers every match, including public results not loaded yet
    const fresh = list.filter(s => !have.has(s.id) && !s.hidden);
    const all = $("selectall");
    all.classList.toggle("hidden", !(fresh.length || (pub && state.pub.more)));
    all.disabled = state.adding || (pub && state.pub.busy);
    all.textContent = state.adding ? "Adding…"
      : pub && state.pub.more ? "Select all matching"
      : `Select all (${fresh.length})`;
    $("grid").replaceChildren(...list.map(s => {
      const on = have.has(s.id);
      const el = document.createElement("div");
      el.className = "sticker-tile cursor-pointer" + (on ? " ring-2 ring-primary" : "");
      el.setAttribute("role", "checkbox"); el.setAttribute("aria-checked", on); el.tabIndex = 0;
      el.title = on ? "In this home. Click to remove" : "Click to add to this home";
      el.innerHTML = `
        ${on ? `<span class="badge badge-primary badge-sm absolute top-1.5 left-1.5 z-10">✓ in home</span>` : ""}
        <div class="art checker rounded-xl"><img class="die-cut" loading="lazy" src="/img/${s.sha}.webp" alt=""></div>
        <div class="mt-1 text-xs font-semibold truncate">${esc(s.name)}</div>
        ${pub ? `<div class="text-[10px] opacity-60 truncate">${esc(s.credit || "@" + s.owner)}</div>` : ""}`;
      const toggle = () => change(on ? {remove: [s.id]} : {add: [s.id]});
      el.onclick = toggle;
      el.onkeydown = e => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggle(); } };
      return el;
    }));
  }

  async function searchPublic(append = false) {
    const p = state.pub;
    if (p.busy) return;
    p.busy = true;
    if (!append) { p.items = []; p.more = false; }
    paintGrid();
    const d = await api("GET", `/api/library?q=${encodeURIComponent(p.q)}&offset=${append ? p.items.length : 0}&limit=48`);
    p.busy = false; p.loaded = true;
    if (d.error) $("libnote").textContent = d.error;
    else { p.items = append ? p.items.concat(d.stickers) : d.stickers; p.more = d.more; }
    paintGrid();
  }

  // Every sticker matching the current search. The public library is paged, so
  // keep fetching until there are `want` new ones or no more results.
  async function matching(want) {
    const have = inHome();
    const fresh = list => list.filter(s => !have.has(s.id) && !s.hidden).map(s => s.id);
    if (state.scope !== "public") return {ids: fresh(currentList())};
    const {q, items} = state.pub;
    let all = items, more = state.pub.more;
    while (more && fresh(all).length <= want) {
      const d = await api("GET", `/api/library?q=${encodeURIComponent(q)}&offset=${all.length}&limit=100`);
      if (d.error) return {error: d.error};
      all = all.concat(d.stickers); more = d.more;
    }
    return {ids: [...new Set(fresh(all))], more};
  }
  $("selectall").onclick = async () => {
    if (state.adding) return;
    state.adding = true; paintGrid();
    $("addmsg").textContent = "";
    const room = (state.limits.stickers || 300) - state.stickers.length;
    const {ids, more, error} = await matching(room);
    if (error) $("addmsg").textContent = error;
    else {
      if (ids.length) await change({add: ids.slice(0, Math.max(room, 0))});
      if (ids.length > room) {
        const left = more ? "the rest" : `${ids.length - Math.max(room, 0)}`;
        $("addmsg").textContent = `A home holds at most ${state.limits.stickers || 300} stickers: ${left} did not fit.`;
      }
    }
    state.adding = false; paintGrid();
  };

  // ---- the home's designs, in the order the home page shows them
  function paintMembers() {
    if (drag) { drag.repaint = true; return; } // don't rebuild the tiles under a finger
    const n = state.stickers.length;
    $("homehead").textContent = n ? `In this home · ${n}` : "In this home";
    $("removeall").classList.toggle("hidden", !n);
    $("orderhint").classList.toggle("hidden", n < 2);
    const m = $("members");
    const focused = m.contains(document.activeElement) && document.activeElement.dataset.id;
    m.classList.toggle("sortable", n > 1);
    if (!n) { m.innerHTML = `<p class="text-sm text-base-content/60">Nothing yet. Pick stickers on the left.</p>`; return; }
    m.replaceChildren(...state.stickers.map((s, i) => {
      const el = document.createElement("div");
      el.className = "member checker" + (s.usable ? "" : " unusable");
      el.dataset.id = s.id;
      el.title = s.name + (s.usable ? "" : " (no longer available)");
      el.setAttribute("role", "listitem");
      el.innerHTML = `<img class="die-cut" src="/img/${s.sha}.webp" alt="${esc(s.name)}" draggable="false"><button type="button" aria-label="Remove ${esc(s.name)}">✕</button>`;
      el.querySelector("button").onclick = () => change({remove: [s.id]});
      if (n > 1) {
        el.tabIndex = 0;
        el.setAttribute("aria-label", `${s.name}, ${i + 1} of ${n}. Arrow keys move it, Home and End to the start or end.`);
        el.onkeydown = e => keyMove(e, s.id);
      }
      return el;
    }));
    if (focused) m.querySelector(`[data-id="${focused}"]`)?.focus(); // keep keyboard reordering going
  }

  // Reorder: mouse drags right away; touch and pen press and hold (HOLD_MS) first,
  // so a swipe still scrolls the page. The tile moves in the list as it's dragged,
  // and the new order is saved on release.
  const HOLD_MS = 250;
  let drag = null; // {id, el, pointerId, x, y, timer, active, repaint}
  let saveSeq = 0, saveTimer = null;

  function domOrder() { return [...$("members").children].map(c => +c.dataset.id).filter(Boolean); }
  function applyOrder(ids) {
    const byId = new Map(state.stickers.map(s => [s.id, s]));
    const moved = ids.map(id => byId.get(id)).filter(Boolean);
    const rest = state.stickers.filter(s => !ids.includes(s.id));
    const next = [...moved, ...rest];
    if (next.every((s, i) => s === state.stickers[i])) return false;
    state.stickers = next;
    return true;
  }
  function saveOrder(delay = 0) {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(async () => {
      const seq = ++saveSeq;
      $("sheetmsg").textContent = "";
      const d = await api("POST", `/api/homes/${HOME}/stickers`, {order: state.stickers.map(s => s.id)});
      if (seq !== saveSeq) return; // a newer move is on its way
      if (d.error) { $("sheetmsg").textContent = d.error; refresh(); return; }
      adopt(d);
    }, delay);
  }
  function announce(id) {
    const i = state.stickers.findIndex(s => s.id === id);
    if (i >= 0) $("orderstatus").textContent = `${state.stickers[i].name} moved to ${i + 1} of ${state.stickers.length}.`;
  }

  function keyMove(e, id) {
    const i = state.stickers.findIndex(s => s.id === id);
    const last = state.stickers.length - 1;
    const to = {ArrowLeft: i - 1, ArrowUp: i - 1, ArrowRight: i + 1, ArrowDown: i + 1, Home: 0, End: last}[e.key];
    if (to === undefined || e.target !== e.currentTarget) return; // the ✕ button keeps its keys
    e.preventDefault();
    if (to < 0 || to > last || to === i) return;
    const ids = state.stickers.map(s => s.id);
    ids.splice(to, 0, ...ids.splice(i, 1));
    applyOrder(ids); paintMembers(); announce(id); // paintMembers keeps the focus on it
    saveOrder(400); // one request after a run of key presses
  }

  // The tile under the pointer, and which side of it the dragged one should go.
  function dropTarget(x, y) {
    for (const c of $("members").children) {
      if (c === drag.el || !c.dataset.id) continue;
      const r = c.getBoundingClientRect();
      if (x >= r.left - 4 && x <= r.right + 4 && y >= r.top - 4 && y <= r.bottom + 4) {
        return {el: c, after: x > r.left + r.width / 2};
      }
    }
    return null;
  }
  function follow() {
    if (!drag?.active) return;
    const box = $("members"), r = box.getBoundingClientRect();
    // scroll the (short) list when dragging near its top or bottom edge
    const edge = 28;
    if (drag.y < r.top + edge) box.scrollTop -= 6;
    else if (drag.y > r.bottom - edge) box.scrollTop += 6;
    const t = dropTarget(drag.x, drag.y);
    if (t) {
      const ref = t.after ? t.el.nextElementSibling : t.el;
      if (ref !== drag.el) box.insertBefore(drag.el, ref);
    }
    drag.raf = requestAnimationFrame(follow);
  }
  function lift() {
    drag.active = true;
    drag.el.classList.add("dragging");
    $("members").classList.add("sorting");
    try { drag.el.setPointerCapture(drag.pointerId); } catch (e) { /* pointer already gone */ }
    navigator.vibrate?.(15);
    follow();
  }
  function endDrag(commit) {
    if (!drag) return;
    const d = drag;
    drag = null;
    clearTimeout(d.timer);
    cancelAnimationFrame(d.raf);
    if (!d.active) { if (d.repaint) paintMembers(); return; }
    d.el.classList.remove("dragging");
    $("members").classList.remove("sorting");
    const changed = commit && applyOrder(domOrder());
    paintMembers(); // back to state: the new order, or the old one if cancelled
    if (changed) { announce(d.id); saveOrder(); }
  }

  const members = $("members");
  members.addEventListener("pointerdown", e => {
    const el = e.target.closest(".member");
    if (!el || e.target.closest("button") || drag || state.stickers.length < 2) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    drag = {id: +el.dataset.id, el, pointerId: e.pointerId, x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY, active: false};
    if (e.pointerType === "mouse") e.preventDefault(); // no text selection while dragging
    else drag.timer = setTimeout(() => { if (drag && !drag.active) lift(); }, HOLD_MS);
  });
  members.addEventListener("pointermove", e => {
    if (!drag || e.pointerId !== drag.pointerId) return;
    drag.x = e.clientX; drag.y = e.clientY;
    if (drag.active) return;
    const far = Math.hypot(drag.x - drag.x0, drag.y - drag.y0);
    if (e.pointerType === "mouse") { if (far > 4) lift(); }
    else if (far > 8) endDrag(false); // moved before the hold: it's a scroll
  });
  members.addEventListener("pointerup", e => { if (drag && e.pointerId === drag.pointerId) endDrag(true); });
  members.addEventListener("pointercancel", e => { if (drag && e.pointerId === drag.pointerId) endDrag(false); });
  // Once a hold has lifted a tile, the finger drags it instead of scrolling the page,
  // and the long-press menu stays away.
  members.addEventListener("touchmove", e => { if (drag?.active) e.preventDefault(); }, {passive: false});
  members.addEventListener("contextmenu", e => { if (drag) e.preventDefault(); });

  // ---- sheets
  function paintSheets() {
    $("newsheet").disabled = !state.stickers.length || state.sheets.length >= (state.limits.sheets || 20);
    const box = $("sheets");
    if (!state.sheets.length) { box.innerHTML = `<p class="text-sm text-base-content/60">No sheets yet.</p>`; return; }
    box.replaceChildren(...state.sheets.map(sh => {
      const e = sh.export;
      const badge = !e ? `<span class="badge badge-ghost badge-sm">not built yet</span>`
        : sh.stale ? `<span class="badge badge-warning badge-sm" title="Edited since the PDF was built">changed since build</span>`
        : `<span class="badge badge-success badge-sm">up to date</span>`;
      const el = document.createElement("div");
      el.className = "sheet-card";
      el.innerHTML = `
        <a class="sheet-thumb checker" href="${esc(sh.url)}" title="Edit sheet">${e && e.previews?.length ? `<img src="${esc(e.previews[0])}" alt="">` : `<span class="text-xs opacity-60">no PDF</span>`}</a>
        <div class="min-w-0 flex-1">
          <a class="font-semibold link link-hover truncate block" href="${esc(sh.url)}">${esc(sh.title)}</a>
          <div class="text-xs text-base-content/60">${sh.copies} sticker${sh.copies === 1 ? "" : "s"} · ${sh.items} entr${sh.items === 1 ? "y" : "ies"}${e ? ` · ${e.pages} page${e.pages === 1 ? "" : "s"}` : ""}</div>
          <div class="mt-1">${badge}</div>
          <div class="flex flex-wrap gap-1 mt-2">
            <a class="btn btn-xs btn-primary" href="${esc(sh.url)}">Edit</a>
            ${e ? `<a class="btn btn-xs btn-secondary" href="${esc(e.pdf)}" target="_blank" rel="noopener">PDF</a>` : ""}
            <button class="btn btn-xs" data-dup>Duplicate</button>
            <button class="btn btn-xs btn-error btn-outline" data-del>Delete</button>
          </div>
        </div>`;
      el.querySelector("[data-dup]").onclick = async () => {
        const d = await api("POST", `/api/sheets/${sh.id}/duplicate`);
        if (d.error) $("sheetmsg").textContent = d.error; else refresh();
      };
      el.querySelector("[data-del]").onclick = async () => {
        if (!confirm(`Delete the sheet '${sh.title}' and its PDF? The stickers stay in the home.`)) return;
        const d = await api("DELETE", `/api/sheets/${sh.id}`);
        if (d.error) $("sheetmsg").textContent = d.error; else refresh();
      };
      return el;
    }));
  }
  $("newsheet").onclick = async () => {
    $("newsheet").disabled = true;
    const d = await api("POST", `/api/homes/${HOME}/sheets`, {});
    if (d.error) { $("sheetmsg").textContent = d.error; $("newsheet").disabled = false; return; }
    location.href = d.url;
  };
  $("removeall").onclick = () => { if (confirm("Take every sticker out of this home? Its sheets lose those entries.")) change({remove: state.stickers.map(s => s.id)}); };

  // ---- upload: new stickers go into My stickers and into this home
  $("upload").onchange = async ev => {
    const files = [...ev.target.files];
    if (!files.length) return;
    const out = $("uploadstatus");
    const errs = []; const ids = [];
    for (let i = 0; i < files.length; i += 5) {
      out.textContent = `Uploading ${Math.min(i + 5, files.length)} / ${files.length}…`;
      const fd = new FormData();
      for (const f of files.slice(i, i + 5)) fd.append("files", f);
      const r = await api("POST", "/api/stickers", fd, true);
      ids.push(...(r.added || []).map(s => s.id));
      errs.push(...(r.errors || []), ...(r.error && !r.errors ? [r.error] : []));
    }
    ev.target.value = "";
    out.textContent = errs.length ? `${ids.length} added. ${errs.slice(0, 3).join(" · ")}` : "";
    if (state.scope !== "mine") setScope("mine");
    if (ids.length) await change({add: ids}); else paintAll();
  };

  function syncTabs() { for (const b of document.querySelectorAll("[data-scope]")) b.classList.toggle("tab-active", b.dataset.scope === state.scope); }
  function setScope(scope) {
    state.scope = scope; syncTabs();
    $("addmsg").textContent = "";
    const pub = scope === "public";
    $("q").placeholder = pub ? "Search the public library…" : "Filter your stickers…";
    $("q").value = pub ? state.pub.q : "";
    $("searchbtn").classList.toggle("hidden", !pub);
    if (pub && !state.pub.loaded) searchPublic(); else paintGrid();
  }
  for (const b of document.querySelectorAll("[data-scope]")) b.onclick = () => setScope(b.dataset.scope);
  // My stickers filters as you type; the public library only searches on submit
  $("q").oninput = () => { $("addmsg").textContent = ""; if (state.scope === "mine") paintGrid(); };
  $("searchform").onsubmit = e => {
    e.preventDefault();
    if (state.scope !== "public") return;
    state.pub.q = $("q").value.trim().slice(0, 60);
    $("addmsg").textContent = "";
    searchPublic();
  };
  $("more").onclick = () => searchPublic(true);

  const paintAll = () => { paintGrid(); paintMembers(); paintSheets(); };
  async function refresh() {
    const d = await api("GET", `/api/homes/${HOME}`);
    if (d.error) { $("sheetmsg").textContent = d.error; return; }
    state.limits = d.limits; adopt(d);
  }
  refresh();
})();
