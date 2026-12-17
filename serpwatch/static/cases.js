(() => {
  const input = document.getElementById("case-query");
  const table = document.querySelector(".cases");
  if (input && table) {
    const body = table.tBodies[0];
    const compact = matchMedia("(max-width: 420px)");
    const hint = input.placeholder;
    const fitHint = () => { input.placeholder = compact.matches ? "搜尋案件" : hint; };
    input.title = hint;
    fitHint();
    compact.addEventListener("change", fitHint);
    const index = Array.from(body.rows, row => [
      row, [row.innerText, row.dataset.keywords, row.querySelector(".source-line a").title].join(" ").toLowerCase()
    ]);
    input.addEventListener("input", () => {
      const parts = input.value.toLowerCase().trim().split(/\s+/);
      let count = 0;
      index.forEach(([row, text]) => {
        row.hidden = !parts.every(word => text.includes(word));
        if (!row.hidden) count++;
      });
      document.getElementById("result-count").textContent = count;
      document.querySelector(".list-empty").hidden = count !== 0;
      if (index.length && !count) {
        const box = document.querySelector(".list-empty");
        box.querySelector("h3").textContent = "找不到符合的案件";
        const reset = box.querySelector("a");
        reset.textContent = "清除搜尋";
        reset.onclick = e => {
          e.preventDefault();
          input.value = "";
          input.dispatchEvent(new Event("input"));
          input.focus();
        };
      }
    });
    document.addEventListener("keydown", e => {
      if (e.key === "/" && !e.metaKey && !e.ctrlKey && !e.altKey && !e.target.closest("input, textarea, select, [contenteditable]")) {
        e.preventDefault();
        input.focus();
      }
    });
    const picker = document.getElementById("case-sort");
    const sortRows = (key, desc) => {
      const th = table.querySelector('[data-sort="' + key + '"]').parentElement;
      picker.value = key + (desc ? "-desc" : "-asc");
      table.querySelectorAll("[aria-sort]").forEach(h => h.removeAttribute("aria-sort"));
      th.setAttribute("aria-sort", desc ? "descending" : "ascending");
      const sorted = Array.from(body.rows).sort((a,b) => {
        const x = a.dataset[key], y = b.dataset[key];
        if (!x || !y) return Number(!x) - Number(!y);
        const order = key === "rank" ? Number(x)-Number(y) : x.localeCompare(y);
        return desc ? -order : order;
      });
      sorted.forEach(row => body.append(row));
    };
    picker.hidden = false;
    picker.addEventListener("change", () => {
      const [key, order] = picker.value.split("-");
      sortRows(key, order === "desc");
    });
    table.querySelectorAll("[data-sort]").forEach(button => button.addEventListener("click", () => {
      const key = button.dataset.sort, th = button.parentElement;
      sortRows(key, th.getAttribute("aria-sort") === "ascending" || (key === "date" && !th.hasAttribute("aria-sort")));
    }));
    body.addEventListener("click", e => {
      if (e.target.closest("a") || window.getSelection().toString()) return;
      e.target.closest("tr")?.querySelector(".case-name").click();
    });
  }
  document.querySelectorAll("[data-busy]").forEach(form => form.addEventListener("submit", e => {
    const b = form.querySelector("button");
    if (b.getAttribute("aria-busy")) { e.preventDefault(); return; }
    b.setAttribute("aria-busy", "true");
    const label = b.lastChild, old = label.textContent;
    label.textContent = form.dataset.busy;
    window.addEventListener("pageshow", () => {
      b.removeAttribute("aria-busy");
      label.textContent = old;
    }, {once:true});
  }));
})();
