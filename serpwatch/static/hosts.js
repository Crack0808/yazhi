(() => {
  const root = document.querySelector('.host-view');
  if (!root) return;
  const keyword = root.querySelector('#author-keyword');
  if (keyword) {
    const copy = root.querySelector(`[data-copy="${keyword.id}"]`);
    const update = () => { copy.disabled = !keyword.value.trim(); };
    keyword.addEventListener('input', update);
    update();
  }
  const controls = root.querySelector('.entry-controls');
  if (controls) {
    const choices = controls.querySelectorAll('select[name="rounds"]');
    const mode = controls.querySelector('.host-modes a[aria-current]');
    for (const choice of choices) {
      choice.addEventListener('change', () => {
        for (const other of choices) other.value = choice.value;
        const url = new URL(mode.href);
        url.searchParams.set('rounds', choice.value);
        mode.href = url.href;
      });
    }
    const filters = controls.querySelector('.topic-select');
    const activeTopic = filters.elements.topic.value;
    filters.addEventListener('formdata', event => {
      if (event.formData.get('topic') !== activeTopic) return;
      event.formData.set('rounds', choices[0].value);
    });
    const once = controls.querySelector('.host-once form');
    once.addEventListener('formdata', () => {
      if (once.dataset.sending) once.elements.api_key.value = '';
    });
  }
  for (const form of root.querySelectorAll('form[method="get"], .host-switch')) {
    form.addEventListener('change', () => form.requestSubmit());
    form.querySelector('button').hidden = true;
  }
  root.addEventListener('submit', event => {
    const form = event.target;
    if (controls?.dataset.running) {
      event.preventDefault();
      return;
    }
    if (form.method !== 'post') return;
    const button = event.submitter || form.querySelector('button');
    const rounds = form.elements.rounds;
    let prompt = button?.dataset.confirm;
    if (rounds) prompt += '\n' + rounds.selectedOptions[0].textContent;
    if (form.dataset.sending || (prompt && !confirm(prompt))) {
      event.preventDefault();
      return;
    }
    form.dataset.sending = '1';
    if (rounds) {
      controls.dataset.running = '1';
      controls.querySelector('.host-modes').inert = true;
      controls.querySelector('.host-status').textContent =
        '正在搜尋，預計執行 ' + rounds.value + ' 輪。完成後會自動顯示合併結果。';
      controls.querySelectorAll('button, .topic-select select').forEach(el => { el.disabled = true; });
    }
    if (button) {
      button.textContent = rounds ? '搜尋中…' : '處理中…';
      button.setAttribute('aria-busy','true');
    }
  });
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
})();
