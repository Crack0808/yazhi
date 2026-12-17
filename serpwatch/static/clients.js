(() => {
  const $ = selector => document.querySelector(selector);
  const search = $("#client-filter");
  if (search) {
    const links = Array.from(document.querySelectorAll(".directory-list a"));
    search.addEventListener("input", () => {
      const query = search.value.trim().toLowerCase();
      for (const link of links) {
        link.hidden = !(link.querySelector("span").textContent + " " + link.dataset.id).toLowerCase().includes(query);
      }
      $(".directory-list p").hidden = links.some(link => !link.hidden);
    });
  }

  const words = $("#words");
  if (words) {
    const saved = state => new Set(Array.from(
      document.querySelectorAll("#words-" + state + " tbody input"), box => box.value
    ));
    const active = saved("active"), paused = saved("paused");
    const preview = () => {
      const incoming = words.value.split(/[\r\n\t,，、]+/).map(w => w.trim()).filter(Boolean);
      let add = 0, resume = 0;
      for (const kw of new Set(incoming)) {
        if (paused.has(kw)) resume++;
        else if (!active.has(kw)) add++;
      }
      const skip = incoming.length - add - resume;
      const parts = [];
      if (add) parts.push("新增 " + add + " 個");
      if (resume) parts.push("恢復 " + resume + " 個");
      if (skip) parts.push("略過 " + skip + " 個重複項目");
      $("#word-preview").textContent = parts.join(" · ") || "自動略過空白與重複項目";
      const button = $(".word-footer button");
      if (button) button.disabled = add + resume === 0;
    };
    preview();
    words.addEventListener("input", preview);
  }

  const filter = $("#word-filter");
  if (!filter) return;
  const tabs = document.querySelectorAll("[data-view]");
  const pageSize = 50;
  const lists = Array.from(document.querySelectorAll(".word-list"), form => {
    const rows = Array.from(form.querySelectorAll("tbody tr"), row => {
      const box = row.querySelector("input");
      return {row, box, text:box.value.toLowerCase()};
    });
    const all = form.querySelector("thead input");
    const selection = form.querySelector(".selection");
    const bulk = selection.querySelector("button");
    const note = form.querySelector(".list-note");
    const pager = form.querySelector(".pagination");
    const [prev, next] = pager.querySelectorAll("button");
    let matches = rows, page = 0;
    const updateChecks = () => {
      const chosen = matches.filter(item => item.box.checked).map(item => item.box.value);
      all.checked = matches.length > 0 && chosen.length === matches.length;
      all.indeterminate = chosen.length > 0 && !all.checked;
      all.disabled = matches.length === 0;
      selection.hidden = !chosen.length;
      selection.querySelector("span").textContent = "已選取 " + chosen.length + " 個關鍵字";
      bulk.value = JSON.stringify(chosen);
    };
    const showPage = () => {
      const start = page * pageSize;
      const end = Math.min(start + pageSize, matches.length);
      matches.forEach(({row}, i) => row.hidden = i < start || i >= end);
      note.hidden = matches.length > 0;
      if (rows.length && !matches.length) note.textContent = "沒有符合搜尋的關鍵字";
      pager.hidden = matches.length <= pageSize;
      pager.querySelector("span").textContent = (start + 1) + "–" + end + " / " + matches.length;
      prev.disabled = page === 0;
      next.disabled = end >= matches.length;
      updateChecks();
    };
    const applyFilter = () => {
      const query = filter.value.trim().toLowerCase();
      rows.forEach(({row, box}) => { row.hidden = true; box.checked = false; });
      matches = rows.filter(item => item.text.includes(query));
      page = 0;
      showPage();
    };
    all.addEventListener("change", () => {
      matches.forEach(item => item.box.checked = all.checked);
      updateChecks();
    });
    form.addEventListener("change", updateChecks);
    prev.addEventListener("click", () => { page--; showPage(); form.scrollIntoView({block:"start"}); });
    next.addEventListener("click", () => { page++; showPage(); form.scrollIntoView({block:"start"}); });
    filter.addEventListener("input", applyFilter);
    applyFilter();
    return {form, applyFilter};
  });
  tabs.forEach(tab => tab.addEventListener("click", event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    tabs.forEach(link => link.removeAttribute("aria-current"));
    tab.setAttribute("aria-current","page");
    filter.value = "";
    lists.forEach(({form, applyFilter}) => {
      form.hidden = form.id !== "words-" + tab.dataset.view;
      applyFilter();
    });
    history.replaceState(null, "", tab.href);
  }));
})();
