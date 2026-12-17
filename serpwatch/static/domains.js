(() => {
  const page = document.getElementById('content');
  if (!page) return;
  let results = page.querySelector('#domain-results');
  function filter(value) {
    if (!results) return;
    const select = results.querySelector('[data-filter]');
    if (value !== undefined) select.value = value;
    const rows = Array.from(results.querySelectorAll('tr[data-status]'));
    for (const row of rows) row.hidden = !!select.value && row.dataset.status !== select.value;
    if (rows.length) results.querySelector('[data-none]').hidden = rows.some(row => !row.hidden);
    results.querySelector('h2 small').textContent = (select.value ? rows.filter(r => !r.hidden).length+' / ' : '') + rows.length+' 筆';
  }
  function schedule() {
    if (!results) return;
    const busy = results.dataset.busy === '1';
    page.querySelectorAll('[data-scan]').forEach(button => button.disabled = busy);
    if (busy) setTimeout(refresh, 2400);
  }
  async function refresh() {
    if (!results || document.hidden) return schedule();
    try {
      const response = await fetch(results.dataset.url, {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const next = new DOMParser().parseFromString(await response.text(), 'text/html').querySelector('#domain-results');
      if (!next) throw new Error();
      const selected = results.querySelector('[data-filter]').value;
      results.replaceWith(next);
      results = next;
      filter(selected);
    } catch {
      results.querySelector('.scan-status').textContent = '暫時無法取得進度，稍後自動重試。';
    }
    schedule();
  }
  page.addEventListener('change', event => {
    if (results?.contains(event.target) && event.target.matches('[data-filter]')) filter();
  });
  schedule();
  let builds = page.querySelector('#build-jobs');
  async function pollBuilds() {
    if (!builds || builds.dataset.active === '0') return;
    if (document.hidden || builds.contains(document.activeElement)) return setTimeout(pollBuilds, 4200);
    try {
      const response = await fetch(builds.dataset.url, {cache: 'no-store'});
      if (!response.ok) throw new Error();
      const next = new DOMParser().parseFromString(await response.text(), 'text/html').querySelector('#build-jobs');
      if (!next) throw new Error();
      for (const row of builds.querySelectorAll('details[open][data-job]')) {
        next.querySelector('details[data-job="' + row.dataset.job + '"]')?.setAttribute('open','');
      }
      builds.replaceWith(next);
      builds = next;
    } catch {
      builds.querySelector('small').textContent = '正在重新連接…';
    }
    setTimeout(pollBuilds, 4200);
  }
  if (builds) setTimeout(pollBuilds, 4200);
  const enroll = page.querySelector('select[name=enroll]');
  if (enroll) {
    const options = enroll.form.querySelector('.registrar-settings');
    const update = () => {
      const active = enroll.value === 'godaddy';
      options.hidden = !active;
      options.querySelectorAll('input').forEach(field => { field.disabled = !active; });
    };
    enroll.addEventListener('change', update);
    update();
  }
  const automatic = page.querySelector('input[name=auto_ns]');
  if (automatic) {
    const update = () => { automatic.form.querySelector('[data-ns-step]').hidden = !automatic.checked; };
    automatic.addEventListener('change', update);
    update();
  }
  const variants = page.querySelector('input[name=variants]');
  if (variants) {
    const domains = variants.form.elements.domains;
    const example = domains.placeholder;
    const update = () => {
      domains.placeholder = variants.checked ? '例如 example、example-news（最多 10 組英數名稱）' : example;
    };
    variants.addEventListener('change', update);
    update();
  }
  const writing = page.querySelector('.writing');
  const editor = writing?.querySelector('.editor form');
  if (editor) {
    const fields = editor.elements;
    const count = editor.querySelector('[data-count]');
    const tip = writing.querySelector('.guide [data-tip]');
    let dirty = false;
    editor.addEventListener('input', () => { dirty = true; });
    window.addEventListener('beforeunload', event => {
      if (dirty && !editor.dataset.sending) {
        event.preventDefault();
        event.returnValue = '';
      }
    });
    function update() {
      const n = Array.from(fields.body.value.trim()).length;
      if (count) count.textContent = n.toLocaleString() + ' 字（含標點與換行）';
      if (tip) tip.textContent = fields.kind.value === 'long'
        ? '長文適合完整解答一個問題。先給結論，再分段說明方法、案例與出處。'
        : '短文適合分享一則新消息、一個數據或一項實用建議。讓讀者單獨閱讀也能理解。';
      fields.site_version.value = fields.site_id.selectedOptions[0]?.dataset.version || '';
    }
    editor.addEventListener('input', update);
    editor.addEventListener('change', update);
    update();
  }
  page.addEventListener('submit', async event => {
    const form = event.target;
    if (!form.matches('form[action="/domains"]')) return;
    const button = event.submitter;
    if (form.dataset.sending) return event.preventDefault();
    if (button?.dataset.confirm && !confirm(button.dataset.confirm)) return event.preventDefault();
    const setup = form.querySelector('[data-setup-ip]');
    if (setup?.dataset.setupIp) {
      const entries = form.elements.batch.value.trim();
      const change = form.elements.auto_ns?.checked
        ? '本批僅限已註冊且尚未使用的新網域。將加入 Cloudflare，並在 GoDaddy 更換整個網域的 NS。可能影響網站與郵件。\n\n' : '';
      if (!confirm(change + '將以下網域指向 ' + setup.dataset.setupIp +
        '，設定 HTTPS 並建立 WordPress 子站及專用發文帳號？\n\n' + entries)) return event.preventDefault();
    }
    if (button?.matches('[data-publish]')) {
      const fields = form.elements;
      if (!fields.site_id.value || !fields.keyword.value) {
        event.preventDefault();
        alert('發布前請選擇網站和追蹤關鍵字。尚未連結網站時可先儲存草稿。');
        (!fields.site_id.value ? fields.site_id : fields.keyword).focus();
        return;
      }
      const site = fields.site_id.selectedOptions[0].textContent;
      if (!confirm(button.textContent.trim()+'？\n'+ site +'\n「'+fields.title.value+'」將公開。')) return event.preventDefault();
    }
    const input = form.querySelector('[data-grant]');
    if (input && !form.elements.grant.value) {
      event.preventDefault();
      const file = input.files[0];
      if (!file || file.size > 65536) return alert('請選擇小於 64 KB 的 Google 服務帳戶 JSON。');
      try {
        const text = await file.text();
        JSON.parse(text);
        form.elements.grant.value = text;
      } catch {
        return alert('無法讀取 JSON 檔案。');
      }
      form.requestSubmit(button);
      return;
    }
    form.dataset.sending = '1';
    if (button) {
      button.setAttribute('aria-busy','true');
      button.textContent = '處理中…';
    }
  });
  window.addEventListener('pageshow', e => {
    if (e.persisted) location.reload();
  });
})();
