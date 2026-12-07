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

  // ---- the home's designs
  function paintMembers() {
    $("homehead").textContent = state.stickers.length ? `In this home · ${state.stickers.length}` : "In this home";
    $("removeall").classList.toggle("hidden", !state.stickers.length);
    const m = $("members");
    if (!state.stickers.length) { m.innerHTML = `<p class="text-sm text-base-content/60">Nothing yet. Pick stickers on the left.</p>`; return; }
    m.replaceChildren(...state.stickers.map(s => {
      const el = document.createElement("div");
      el.className = "member checker" + (s.usable ? "" : " unusable");
      el.title = s.name + (s.usable ? "" : " (no longer available)");
      el.innerHTML = `<img class="die-cut" src="/img/${s.sha}.webp" alt="${esc(s.name)}"><button type="button" aria-label="Remove ${esc(s.name)}">✕</button>`;
      el.querySelector("button").onclick = () => change({remove: [s.id]});
      return el;
    }));
  }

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
