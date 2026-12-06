// Site-wide progressive enhancement. Everything works without it; the CSP
// forbids inline scripts and handlers, so behaviour hangs off data-* attributes.
(() => {
  // light / dark toggle
  const toggle = document.querySelector("[data-theme-toggle]");
  if (toggle) {
    const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: dark)").matches ? "homesdark" : "homes")) === "homesdark";
    toggle.checked = dark();
    toggle.addEventListener("change", () => {
      const t = toggle.checked ? "homesdark" : "homes";
      document.documentElement.dataset.theme = t;
      try { localStorage.setItem("theme", t); } catch (e) {}
    });
  }

  // <form data-confirm="..."> asks first
  for (const f of document.querySelectorAll("form[data-confirm]")) {
    f.addEventListener("submit", e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); });
  }

  // [data-open=id] opens a <dialog>, [data-close] closes the enclosing one
  for (const b of document.querySelectorAll("[data-open]")) {
    b.addEventListener("click", () => document.getElementById(b.dataset.open)?.showModal());
  }
  for (const b of document.querySelectorAll("[data-close]")) {
    b.addEventListener("click", () => b.closest("dialog")?.close());
  }

  for (const i of document.querySelectorAll("select[data-autosubmit]")) i.addEventListener("change", () => i.form.submit());

  for (const i of document.querySelectorAll("[data-select-on-focus]")) {
    i.addEventListener("focus", () => i.select());
  }

  // Close other <details class="dropdown"> when one opens
  document.addEventListener("toggle", e => {
    if (e.target.matches?.("details.dropdown") && e.target.open) {
      for (const d of document.querySelectorAll("details.dropdown[open]")) if (d !== e.target) d.open = false;
    }
  }, true);

  // Like buttons on public homes: [data-like=<like url>] toggles via the API
  for (const b of document.querySelectorAll("[data-like]")) {
    b.addEventListener("click", async () => {
      const on = b.getAttribute("aria-pressed") === "true";
      b.disabled = true;
      try {
        const r = await fetch(b.dataset.like, {
          method: on ? "DELETE" : "POST",
          headers: {"x-csrftoken": document.querySelector('meta[name="csrf-token"]')?.content || ""},
          credentials: "same-origin",
        });
        const d = await r.json();
        if (r.ok) {
          b.setAttribute("aria-pressed", d.liked ? "true" : "false");
          b.title = d.liked ? "Remove your like" : "Like";
          b.querySelector("[data-like-heart]").textContent = d.liked ? "♥" : "♡";
          b.querySelector("[data-like-count]").textContent = d.count;
        }
      } finally { b.disabled = false; }
    });
  }

  // Upload form: choosing or dropping files uploads them straight away, in
  // batches (one request per batch keeps us under the per-minute write limit).
  const form = document.querySelector("[data-upload-form]");
  if (form) {
    const input = form.querySelector("[data-file-input]");
    const zone = form.querySelector("[data-dropzone]");
    const status = form.querySelector("[data-upload-status]");
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content || "";
    const BATCH = 5;
    let busy = false;
    const send = async (files, url) => {
      const fd = new FormData();
      for (const f of files) fd.append("files", f);
      if (url) fd.append("url", url);
      if (!files.length) fd.append("files", new File([], ""));
      const r = await fetch("/api/stickers", {method: "POST", body: fd, headers: {"x-csrftoken": csrf}, credentials: "same-origin"});
      let data = {};
      try { data = await r.json(); } catch (e) { /* not JSON */ }
      if (r.status === 429) data.errors = ["Slow down a little: too many uploads this minute. Try the rest again shortly."];
      else if (!r.ok && !data.errors) data.errors = [data.error || `Upload failed (${r.status}).`];
      return data;
    };
    const run = async (files, url = "") => {
      if (busy) return;
      busy = true;
      const errors = [];
      let added = 0, done = 0;
      const total = files.length || 1;
      const batches = [];
      for (let i = 0; i < files.length; i += BATCH) batches.push(files.slice(i, i + BATCH));
      if (!batches.length) batches.push([]);
      for (const b of batches) {
        status.textContent = `Uploading ${Math.min(done + b.length, total)} / ${total}…`;
        status.classList.remove("text-error");
        const d = await send(b, b === batches[0] ? url : "");
        added += (d.added || []).length;
        errors.push(...(d.errors || []));
        done += b.length;
        if (d.errors && d.errors.length === 1 && /Slow down/.test(d.errors[0])) break;
      }
      busy = false;
      input.value = "";
      if (errors.length) {
        status.textContent = `${added} added. ${errors.slice(0, 4).join(" · ")}`;
        status.classList.add("text-error");
        if (added) setTimeout(() => location.reload(), 2500);
      } else {
        status.textContent = `${added} added.`;
        location.reload();
      }
    };
    input.addEventListener("change", () => { if (input.files.length) run([...input.files]); });
    form.addEventListener("submit", e => {
      e.preventDefault();
      const url = form.querySelector('input[name="url"]').value.trim();
      if (input.files.length) run([...input.files], url);
      else if (url) run([], url);
    });
    for (const ev of ["dragenter", "dragover"]) zone.addEventListener(ev, e => { e.preventDefault(); zone.classList.add("border-primary"); });
    for (const ev of ["dragleave", "drop"]) zone.addEventListener(ev, () => zone.classList.remove("border-primary"));
    zone.addEventListener("drop", e => {
      e.preventDefault();
      const files = [...e.dataTransfer.files].filter(f => f.type.startsWith("image/"));
      if (files.length) run(files);
    });
  }
})();
