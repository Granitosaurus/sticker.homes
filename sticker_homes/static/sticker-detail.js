// Sticker detail popup: any [data-detail] link opens it (see _sticker_dialog.html.jinja).
(() => {
  const dialog = document.getElementById("stickerdetail");
  if (!dialog) return;
  const $ = name => dialog.querySelector(`[data-sd="${name}"]`);
  const row = (name, show) => { dialog.querySelector(`[data-sd-row="${name}"]`).hidden = !show; };
  const onLibrary = location.pathname === "/library";
  let current = null;

  // Cards on "My stickers" are edited in place, so what's on screen beats the page-load data.
  function live(link) {
    const d = JSON.parse(link.dataset.detail);
    const tile = link.closest("[data-sticker]");
    if (!tile) return d;
    const field = f => tile.querySelector(`[data-field="${f}"]`);
    const license = field("license").selectedOptions[0];
    const shared = tile.dataset.status === "public" && tile.dataset.hidden !== "1";
    return {
      ...d,
      name: field("name").value,
      credit: field("credit").value,
      description: field("description").value,
      tags: (tile.querySelector(".tag-box").dataset.tags || "").split(/\s+/).filter(Boolean),
      license: license.textContent,
      terms: license.title,
      public: shared,
    };
  }

  function open(link) {
    const d = current = live(link);
    const img = $("img"), full = `/img/${d.sha}.png`;
    // The thumbnail is already cached: show it at once, swap in the full image when it arrives.
    img.src = `/img/${d.sha}.webp`;
    img.alt = d.name;
    const big = new Image();
    big.onload = () => { if (current === d) img.src = full; };
    big.src = full;

    $("name").textContent = d.name;
    $("description").textContent = d.description || "";
    $("description").hidden = !d.description;
    $("credit").textContent = d.credit;
    row("credit", d.credit);
    $("owner").textContent = `@${d.owner}`;
    $("owner").href = `/user/${d.owner}`;
    $("license").textContent = d.license;
    $("terms").textContent = d.terms;
    row("license", d.license);
    $("size").textContent = `${d.w} × ${d.h} px`;
    $("tags").replaceChildren(...d.tags.map(t => {
      const a = document.createElement(d.public ? "a" : "span");
      a.className = "tag-chip";
      a.textContent = t;
      if (d.public) a.href = `/library?q=${encodeURIComponent(t)}`;
      return a;
    }));
    // Only approved stickers are in the library, so only they have a page to link to.
    $("library").href = `/s/${d.id}`;
    $("library").hidden = !d.public || onLibrary;
    $("copy").hidden = !d.public;
    $("copy").textContent = "Copy link";
    $("full").href = full;
    // Same access check as the image itself; the server sends it as <name>.png.
    $("download").href = `${full}?dl=${encodeURIComponent(d.name || "sticker")}`;
    dialog.showModal();
  }

  document.addEventListener("click", e => {
    const link = e.target.closest("[data-detail]");
    // Modified clicks keep their usual meaning (open the image in a new tab).
    if (!link || e.button || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    open(link);
  });

  $("copy").addEventListener("click", async () => {
    const url = `${location.origin}/s/${current.id}`;
    try { await navigator.clipboard.writeText(url); $("copy").textContent = "Copied!"; }
    catch (e) { prompt("Copy this link:", url); }
  });

  // /library?sticker=<id>: scroll to that sticker and open it.
  const target = document.querySelector(".sticker-tile.highlight");
  if (target) {
    target.scrollIntoView({block: "center"});
    open(target.querySelector("[data-detail]"));
  }
})();
