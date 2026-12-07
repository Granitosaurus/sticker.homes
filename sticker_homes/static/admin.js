// Library review queue: filter the cards, select all matches, approve or reject
// them together. Hidden cards have their checkbox disabled, so a bulk action
// only ever sends what is on screen.
(() => {
  const form = document.getElementById("bulkreview");
  if (!form) return;
  const filter = document.getElementById("queuefilter");
  const all = document.getElementById("queueall");
  const cards = [...document.querySelectorAll("[data-review]")];
  const box = c => c.querySelector('input[type="checkbox"]');
  const shown = () => cards.filter(c => !c.classList.contains("hidden"));
  const picked = () => shown().filter(c => box(c).checked);

  function sync() {
    const n = shown().length, k = picked().length;
    all.checked = n > 0 && k === n;
    all.indeterminate = k > 0 && k < n;
    document.getElementById("queuecount").textContent = `${k} selected · ${n} of ${cards.length} shown`;
    document.getElementById("queueempty").classList.toggle("hidden", n > 0);
  }
  function apply() {
    const words = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
    for (const c of cards) {
      const match = words.every(w => c.dataset.review.includes(w));
      c.classList.toggle("hidden", !match);
      box(c).disabled = !match;
    }
    sync();
  }
  filter.addEventListener("input", apply);
  // Enter in the filter or note field must not submit (it would mean "approve")
  for (const i of [filter, form.elements.note]) i.addEventListener("keydown", e => { if (e.key === "Enter") e.preventDefault(); });
  all.addEventListener("change", () => { for (const c of shown()) box(c).checked = all.checked; sync(); });
  for (const c of cards) box(c).addEventListener("change", sync);
  form.addEventListener("submit", e => {
    const k = picked().length;
    const verb = e.submitter?.value === "reject" ? "Reject" : "Approve";
    if (!k || !confirm(`${verb} ${k} sticker${k === 1 ? "" : "s"}?`)) e.preventDefault();
  });
  apply();
})();
