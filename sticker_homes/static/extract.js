// Cut out: send a photo and a short description to the image model (POST /api/extract),
// show the cut-out, and save it as a sticker (POST /api/extract/save).
// A user's own Gemini key stays in this browser (localStorage if they tick "remember",
// otherwise sessionStorage) and goes only into the x-gemini-key header of /api/extract.
(() => {
  const root = document.querySelector("[data-extract]");
  const form = root?.querySelector("[data-extract-form]");
  if (!form) return;
  const CSRF = document.querySelector('meta[name="csrf-token"]')?.content || "";
  const $ = sel => root.querySelector(sel);
  const photo = $("[data-photo]"), photoPreview = $("[data-photo-preview]");
  const prompt = $("[data-prompt]"), go = $("[data-go]"), status = $("[data-status]");
  const left = $("[data-left]"), result = $("[data-result]"), resultImg = $("[data-result-img]");
  const nameInput = $("[data-name]"), license = $("[data-license]"), saveBtn = $("[data-save]");
  const saveStatus = $("[data-save-status]");
  const keyInput = $("[data-key]"), remember = $("[data-key-remember]"), keyState = $("[data-key-state]");
  const siteKey = root.dataset.siteKey === "yes";
  const STORE = "sticker.homes.gemini-key";

  let cutout = null, photoUrl = null, resultUrl = null;

  // ------------------------------------------------------------------ own key
  function loadKey() {
    if (!keyInput) return;
    const saved = localStorage.getItem(STORE);
    keyInput.value = saved || sessionStorage.getItem(STORE) || "";
    remember.checked = Boolean(saved);
    if (keyInput.value) $("[data-key-box]").open = true;
    showKeyState();
  }
  function storeKey() {
    const key = keyInput.value.trim();
    localStorage.removeItem(STORE);
    sessionStorage.removeItem(STORE);
    if (key) (remember.checked ? localStorage : sessionStorage).setItem(STORE, key);
    showKeyState();
  }
  function showKeyState() {
    keyState.textContent = keyInput.value.trim() ? "(in use)" : "";
  }
  if (keyInput) {
    keyInput.addEventListener("input", storeKey);
    remember.addEventListener("change", storeKey);
    $("[data-key-forget]").addEventListener("click", () => {
      keyInput.value = "";
      storeKey();
    });
    loadKey();
  }
  const ownKey = () => keyInput?.value.trim() || "";

  // -------------------------------------------------------------------- photo
  function showPhoto() {
    const f = photo.files[0];
    if (photoUrl) URL.revokeObjectURL(photoUrl);
    photoUrl = f ? URL.createObjectURL(f) : null;
    photoPreview.classList.toggle("hidden", !f);
    if (f) photoPreview.src = photoUrl;
    $("[data-photo-label]").textContent = f ? f.name : "Drop a photo here or click to choose";
  }
  photo.addEventListener("change", showPhoto);
  const zone = $("[data-dropzone]");
  zone.addEventListener("dragover", e => { e.preventDefault(); zone.classList.add("border-primary"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("border-primary"));
  zone.addEventListener("drop", e => {
    e.preventDefault();
    zone.classList.remove("border-primary");
    if (e.dataTransfer?.files?.length) {
      const dt = new DataTransfer();
      dt.items.add(e.dataTransfer.files[0]);
      photo.files = dt.files;
      showPhoto();
    }
  });

  // ------------------------------------------------------------------ cut out
  async function cut() {
    if (!photo.files[0]) return say(status, "Pick a photo first.");
    if (prompt.value.trim().length < 2) return say(status, "Say what to cut out.");
    if (!siteKey && !ownKey()) return say(status, "Add your Gemini API key first.");
    const body = new FormData();
    body.append("files", photo.files[0]);
    body.append("prompt", prompt.value);
    const headers = {"x-csrftoken": CSRF};
    if (ownKey()) headers["x-gemini-key"] = ownKey();
    go.disabled = true;
    say(status, "Cutting out… this can take up to a minute.");
    try {
      const r = await fetch("/api/extract", {method: "POST", headers, credentials: "same-origin", body});
      if (!r.ok) {
        let d = {};
        try { d = await r.json(); } catch (e) { /* not JSON */ }
        return say(status, d.error || `Couldn't cut that out (${r.status}).`);
      }
      cutout = await r.blob();
      if (resultUrl) URL.revokeObjectURL(resultUrl);
      resultUrl = URL.createObjectURL(cutout);
      resultImg.src = resultUrl;
      $("[data-opaque]").classList.toggle("hidden", r.headers.get("x-cutout-transparent") !== "0");
      if (!nameInput.value || nameInput.dataset.auto === "yes") {
        nameInput.value = prompt.value.trim().replace(/^(the|a|an)\s+/i, "").slice(0, 60);
        nameInput.dataset.auto = "yes";
      }
      saveBtn.disabled = false;
      say(saveStatus, "");
      result.classList.remove("hidden");
      const n = r.headers.get("x-cutouts-left");
      if (n) left.textContent = `${n} free cut-out${n === "1" ? "" : "s"} left (per 24 hours).`;
      say(status, "Done. Check it, then add it to your stickers.");
      result.scrollIntoView({behavior: "smooth", block: "nearest"});
    } catch (e) {
      say(status, "Couldn't reach the server.");
    } finally {
      go.disabled = false;
    }
  }
  form.addEventListener("submit", e => { e.preventDefault(); cut(); });
  $("[data-retry]").addEventListener("click", cut);
  nameInput.addEventListener("input", () => { nameInput.dataset.auto = "no"; });

  // --------------------------------------------------------------------- save
  async function save() {
    if (!cutout) return;
    const body = new FormData();
    body.append("files", cutout, "cut-out.png");
    body.append("name", nameInput.value);
    body.append("license", license.value);
    saveBtn.disabled = true;
    say(saveStatus, "Saving…");
    try {
      const r = await fetch("/api/extract/save", {
        method: "POST", headers: {"x-csrftoken": CSRF}, credentials: "same-origin", body,
      });
      let d = {};
      try { d = await r.json(); } catch (e) { /* not JSON */ }
      if (!r.ok) {
        saveBtn.disabled = false;
        return say(saveStatus, d.error || `Couldn't save (${r.status}).`);
      }
      say(saveStatus, d.created ? "Added to your stickers." : "You already have this exact sticker.",
        "/library?tab=mine");
    } catch (e) {
      saveBtn.disabled = false;
      say(saveStatus, "Couldn't reach the server.");
    }
  }
  saveBtn.addEventListener("click", save);

  function say(el, text, link) {
    el.textContent = text;
    if (link) {
      el.append(" ");
      const a = document.createElement("a");
      a.href = link; a.className = "underline"; a.textContent = "View my stickers";
      el.append(a);
    }
  }
})();
