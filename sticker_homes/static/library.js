// "My stickers": every field edits in place and saves on its own.
(() => {
  const root = document.querySelector("[data-mine]");
  if (!root) return;
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";

  async function api(method, url, body) {
    const r = await fetch(url, {
      method,
      headers: {"x-csrftoken": CSRF, ...(body ? {"Content-Type": "application/json"} : {})},
      body: body ? JSON.stringify(body) : undefined,
      credentials: "same-origin",
    });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok && !data.error) data.error = `Request failed (${r.status}).`;
    return data;
  }

  const LABEL = {private: "private", pending: "in review", public: "public", rejected: "private"};
  const BADGE = {private: "badge-ghost", pending: "badge-warning", public: "badge-success", rejected: "badge-ghost"};

  function say(tile, text) {
    const m = tile.querySelector("[data-msg]");
    m.textContent = text || "";
    m.classList.toggle("hidden", !text);
  }

  function paintStatus(tile) {
    const b = tile.querySelector(".status-toggle");
    const st = tile.dataset.status;
    const down = tile.dataset.hidden === "1";
    b.className = "badge badge-sm status-toggle cursor-pointer " + (down ? "badge-error" : BADGE[st]);
    b.textContent = down ? "taken down" : LABEL[st];
    b.title = down ? "An admin took this down"
      : st === "public" ? "In the public library. Click to make private"
      : st === "pending" ? "Waiting for an admin. Click to withdraw"
      : "Only you. Click to submit to the public library";
    tile.querySelector('[data-field="license"]').disabled = false;
  }

  function adopt(tile, s) {
    tile.dataset.status = s.status;
    tile.dataset.hidden = s.hidden ? "1" : "0";
    for (const f of ["name", "credit", "description", "license"]) {
      const el = tile.querySelector(`[data-field="${f}"]`);
      if (el && document.activeElement !== el) el.value = s[f];
    }
    paintStatus(tile);
  }

  async function patch(tile, fields) {
    const d = await api("PATCH", `/api/stickers/${tile.dataset.sticker}`, fields);
    if (d.error) { say(tile, d.error); return false; }
    say(tile, "");
    adopt(tile, d.sticker);
    return true;
  }

  // ---- tag chips: the tile's tags live in data-tags (space separated)
  function tagsOf(tile) { return (tile.querySelector(".tag-box").dataset.tags || "").split(/\s+/).filter(Boolean); }

  function paintTags(tile) {
    const box = tile.querySelector(".tag-box");
    box.replaceChildren();
    for (const t of tagsOf(tile)) {
      const chip = document.createElement("span");
      chip.className = "tag-chip";
      chip.textContent = t;
      const x = document.createElement("button");
      x.type = "button"; x.textContent = "×"; x.dataset.removeTag = t;
      x.setAttribute("aria-label", `Remove tag ${t}`);
      chip.append(x);
      box.append(chip);
    }
    const inp = document.createElement("input");
    inp.className = "tag-input"; inp.placeholder = tagsOf(tile).length ? "+" : "add tags…";
    inp.maxLength = 24; inp.setAttribute("aria-label", "Add tag");
    box.append(inp);
  }

  async function setTags(tile, tags) {
    const box = tile.querySelector(".tag-box");
    const before = box.dataset.tags;
    box.dataset.tags = tags.join(" ");
    paintTags(tile);
    if (!(await patch(tile, {tags: tags.join(" ")}))) { box.dataset.tags = before; paintTags(tile); }
  }

  function commitTag(tile, input) {
    const words = input.value.toLowerCase().match(/[a-z0-9][a-z0-9-]{0,23}/g) || [];
    input.value = "";
    if (!words.length) return;
    const tags = [...new Set([...tagsOf(tile), ...words])];
    setTags(tile, tags);
    tile.querySelector(".tag-input")?.focus(); // setTags repaints synchronously
  }

  function adoptTags(tile, s) {
    tile.querySelector(".tag-box").dataset.tags = s.tags;
    paintTags(tile);
  }

  for (const tile of root.querySelectorAll("[data-sticker]")) { paintTags(tile); paintStatus(tile); }

  // ---- selection + bulk actions
  const bar = document.querySelector("[data-bulk]");
  const tiles = () => [...root.querySelectorAll("[data-sticker]")];
  const selected = () => tiles().filter(t => t.classList.contains("selected"));

  function setSel(tile, on) {
    tile.classList.toggle("selected", on);
    tile.querySelector("[data-select]")?.setAttribute("aria-checked", on ? "true" : "false");
  }
  function refreshBar() {
    const n = selected().length;
    bar.classList.toggle("hidden", n === 0);
    bar.querySelector("[data-bulk-count]").textContent = `${n} selected`;
  }
  const bulkMsg = text => {
    const m = bar.querySelector("[data-bulk-msg]");
    m.textContent = text || ""; m.classList.toggle("hidden", !text);
  };

  async function bulk(action, value = "") {
    const sel = selected();
    if (!sel.length) return;
    if (action === "delete" && !confirm(`Delete ${sel.length} sticker${sel.length === 1 ? "" : "s"}? They're removed from every home that uses them.`)) return;
    if (action === "submit" && !confirm(`Submit ${sel.length} sticker${sel.length === 1 ? "" : "s"} to the public library? An admin reviews each one.`)) return;
    const d = await api("POST", "/api/stickers/bulk", {ids: sel.map(t => +t.dataset.sticker), action, value});
    if (d.error) { bulkMsg(d.error); return; }
    const byId = Object.fromEntries(tiles().map(t => [t.dataset.sticker, t]));
    for (const id of d.deleted || []) byId[id]?.remove();
    for (const s of d.stickers || []) { const t = byId[s.id]; if (t) { adopt(t, s); adoptTags(t, s); } }
    const p = d.problems || [];
    bulkMsg(p.length ? `${p.length} skipped: ${p.slice(0, 2).join(" · ")}${p.length > 2 ? " …" : ""}` : "");
    refreshBar();
  }

  bar.addEventListener("click", e => {
    const sel = e.target.closest("[data-bulk-select]")?.dataset.bulkSelect;
    if (sel) { for (const t of tiles()) setSel(t, sel === "all"); bulkMsg(""); refreshBar(); return; }
    const act = e.target.closest("[data-bulk]")?.dataset.bulk;
    if (!act) return;
    const tag = bar.querySelector("[data-bulk-tag]");
    if (act.startsWith("tag_")) { bulk(act, tag.value).then(() => { tag.value = ""; }); } else bulk(act);
  });
  bar.querySelector("[data-bulk-tag]").addEventListener("keydown", e => {
    if (e.key === "Enter") { e.preventDefault(); bar.querySelector('[data-bulk="tag_add"]').click(); }
  });
  bar.querySelector("[data-bulk-license]").addEventListener("change", e => {
    if (e.target.value) bulk("license", e.target.value);
    e.target.value = "";
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && !e.target.matches("input, select, textarea")) {
      for (const t of tiles()) setSel(t, false);
      refreshBar();
    }
  });
  root.addEventListener("keydown", e => {
    if (e.target.matches("[data-select]") && (e.key === " " || e.key === "Enter")) {
      e.preventDefault();
      const t = e.target.closest("[data-sticker]");
      setSel(t, !t.classList.contains("selected")); refreshBar();
    }
  });

  // ---- events (delegated, so repainted chips keep working)
  root.addEventListener("keydown", e => {
    const tile = e.target.closest("[data-sticker]");
    if (!tile) return;
    if (e.target.matches(".tag-input")) {
      if (["Enter", " ", ","].includes(e.key) && e.target.value.trim()) { e.preventDefault(); commitTag(tile, e.target); }
      else if (e.key === "Backspace" && !e.target.value) { const t = tagsOf(tile); if (t.length) setTags(tile, t.slice(0, -1)); }
    } else if (e.target.matches("input[data-field], textarea[data-field]")) {
      if (e.key === "Enter") { e.preventDefault(); e.target.blur(); }
      else if (e.key === "Escape") { e.target.value = e.target.dataset.orig ?? e.target.value; e.target.blur(); }
    }
  });

  root.addEventListener("focusin", e => {
    if (e.target.matches("input[data-field], textarea[data-field]")) e.target.dataset.orig = e.target.value;
  });

  root.addEventListener("focusout", async e => {
    const tile = e.target.closest("[data-sticker]");
    if (!tile) return;
    if (e.target.matches(".tag-input")) { if (e.target.value.trim()) commitTag(tile, e.target); }
    else if (e.target.matches("input[data-field], textarea[data-field]") && e.target.value !== e.target.dataset.orig) {
      if (e.target.dataset.field === "name" && !e.target.value.trim()) { e.target.value = e.target.dataset.orig; return; }
      await patch(tile, {[e.target.dataset.field]: e.target.value});
    }
  });

  root.addEventListener("change", async e => {
    const tile = e.target.closest("[data-sticker]");
    if (tile && e.target.matches('select[data-field="license"]')) {
      const prev = e.target.dataset.prev;
      if (!(await patch(tile, {license: e.target.value})) && prev) e.target.value = prev;
    }
  });
  root.addEventListener("focusin", e => { if (e.target.matches("select")) e.target.dataset.prev = e.target.value; });

  root.addEventListener("click", async e => {
    const tile = e.target.closest("[data-sticker]");
    if (!tile) return;
    if (e.target.closest(".open-link")) return;
    if (!e.target.closest("input, select, button, a, .tag-box, [data-msg]")) {
      setSel(tile, !tile.classList.contains("selected"));
      refreshBar();
      return;
    }
    const rm = e.target.closest("[data-remove-tag]");
    if (rm) { setTags(tile, tagsOf(tile).filter(t => t !== rm.dataset.removeTag)); return; }
    if (e.target.closest(".tag-box") && !e.target.matches("button")) { tile.querySelector(".tag-input")?.focus(); return; }
    const act = e.target.closest("[data-action]")?.dataset.action;
    const id = tile.dataset.sticker;
    if (act === "toggle") {
      const st = tile.dataset.status;
      const wants = st === "public" || st === "pending" ? "withdraw" : "submit";
      const d = await api("POST", `/api/stickers/${id}/${wants}`);
      if (d.error) {
        say(tile, d.error);
        if (/credit/i.test(d.error)) tile.querySelector('[data-field="credit"]').focus();
      } else { say(tile, ""); adopt(tile, d.sticker); }
    } else if (act === "delete") {
      const name = tile.querySelector('[data-field="name"]').value;
      if (!confirm(`Delete '${name}'? It's removed from every home that uses it.`)) return;
      const d = await api("DELETE", `/api/stickers/${id}`);
      if (d.error) say(tile, d.error); else { tile.remove(); refreshBar(); }
    }
  });
})();
