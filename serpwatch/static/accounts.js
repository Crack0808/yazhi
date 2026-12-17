(() => {
  const editor = document.querySelector('.account-editor');
  const keyword = editor?.querySelector('#keyword');
  const preview = editor?.querySelector('[data-tag-preview]');
  if (keyword && preview) {
    const empty = preview.textContent;
    const present = () => {
      const tag = keyword.value;
      const shown = preview.dataset.tagPreview === 'instagram' ? '#' + tag : tag;
      preview.textContent = !tag ? empty : keyword.selectedOptions[0]?.dataset.taggable === '1'
        ? '下一步會將「' + shown + '」預選為公開標籤。請確認與作品相關，發布前可取消。'
        : '此詞僅供追蹤。公開標籤限 1 至 30 個文字、數字或底線，不含空格或標點。';
    };
    keyword.addEventListener('change', present);
    present();
  }
  const platform = document.getElementById('platform');
  if (editor && platform) {
    const mode = document.getElementById('mode');
    const guide = document.querySelector('.account-guide');
    const advanced = editor.querySelector('.account-advanced');
    const updateMode = () => {
      const option = platform.selectedOptions[0];
      const key = platform.value;
      const method = option.dataset.method;
      for (const entry of mode.options) {
        const secondary = entry.value === 'api' && option.dataset.api;
        entry.disabled = !secondary && ![method, 'webhook'].includes(entry.value);
      }
      if (mode.selectedOptions[0]?.disabled) mode.value = method;
      const label = mode.selectedOptions[0].textContent;
      document.querySelectorAll('[data-mode]').forEach(group => {
        group.hidden = group.dataset.mode !== mode.value || (group.hasAttribute('data-salon') && key !== 'vocus') ||
          (group.hasAttribute('data-permit') && option.dataset.permission !== '1') ||
          (group.tagName === 'FIELDSET' && group.dataset.mode === 'api' && !['facebook','linkedin'].includes(key));
        if (group.tagName === 'FIELDSET') group.disabled = group.hidden;
      });
      editor.querySelector('[data-page-label]').textContent = key === 'linkedin' ? '組織 ID' : '粉絲專頁 ID';
      editor.querySelector('[data-target-hint]').textContent = key === 'linkedin' ?
        '留空以個人身分發布。填入公司組織 ID 以公司身分授權。' : '管理多個專頁時，請填寫要發布的專頁 ID。';
      advanced.querySelector('summary span').textContent = label;
      guide.querySelector('[data-guide-title]').textContent = label;
      guide.querySelector('[data-hint]').textContent = mode.value === method ? option.dataset.hint :
        option.dataset[mode.value] || '使用已授權的外部發布服務。';
      const link = guide.querySelector('[data-app-link]');
      const url = new URL(link.href);
      url.searchParams.set('apps', key);
      link.href = url;
    };
    editor.querySelector('#external-id').addEventListener('invalid', () => advanced.open = true);
    platform.addEventListener('change', () => {
      mode.value = platform.selectedOptions[0].dataset.method;
      advanced.open = mode.value === 'webhook';
      editor.querySelector('#page-id').value = '';
      editor.querySelector('[name=browser_permit]').checked = false;
      updateMode();
    });
    mode.addEventListener('change', updateMode);
    window.addEventListener('pageshow', updateMode);
    updateMode();
  }

  const list = document.querySelector('.account-list');
  if (list) {
    // 從外部授權頁返回時，快取中的帳號版本可能已過期。
    window.addEventListener('pageshow', event => {
      if (event.persisted) location.replace(location.href);
    });
    const search = document.getElementById('account-search');
    const byPlatform = document.getElementById('account-platform');
    const byState = document.getElementById('account-state');
    const fields = [search, byPlatform, byState];
    const key = 'sw-media-filters:' + list.dataset.client;
    try {
      const saved = JSON.parse(sessionStorage.getItem(key));
      if (Array.isArray(saved)) fields.forEach((field, index) => field.value = saved[index] || '');
    } catch {}
    const rows = Array.from(list.querySelectorAll('tbody tr'), row => ({
      row, text: (row.cells[0].textContent + ' ' + row.cells[1].textContent).toLowerCase()
    }));
    const filter = () => {
      const query = search.value.trim().toLowerCase();
      let count = 0;
      rows.forEach(({row, text}) => {
        row.hidden = !text.includes(query) ||
          !!(byPlatform.value && byPlatform.value !== row.dataset.platform) ||
          !!(byState.value && byState.value !== row.dataset.state);
        if (!row.hidden) count++;
      });
      list.querySelector('output').textContent = '顯示 ' + count + ' 筆';
      list.querySelector('.account-empty').hidden = count > 0;
      try {
        sessionStorage.setItem(key, JSON.stringify(fields.map(field => field.value)));
      } catch {}
    };
    search.addEventListener('input', filter);
    byPlatform.addEventListener('change', filter);
    byState.addEventListener('change', filter);
    list.querySelector('.account-empty button').addEventListener('click', () => {
      search.value = byPlatform.value = byState.value = '';
      filter();
      search.focus();
    });
    filter();
  }

  const pending = document.querySelector('.account-wait');
  if (pending) {
    let confirming = false;
    pending.addEventListener('submit', event => {
      if (confirming) {
        event.preventDefault();
        return;
      }
      confirming = true;
      event.target.setAttribute('aria-busy', 'true');
    });
    const poll = async () => {
      try {
        const response = await fetch(pending.dataset.status, {cache: 'no-store'});
        if (response.ok) {
          const {revision} = await response.json();
          if (!confirming && typeof revision === 'string' && revision !== pending.dataset.revision) {
            location.replace(pending.dataset.refresh);
            return;
          }
        }
      } catch { /* 暫時斷線時保留提示，稍後再試。 */ }
      setTimeout(poll, 2500);
    };
    setTimeout(poll, 2500);
  }
})();
