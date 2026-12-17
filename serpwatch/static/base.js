(() => {
  const root = document.documentElement;
  const $ = (selector, scope = document) => scope.querySelector(selector);
  const $$ = (selector, scope = document) => Array.from(scope.querySelectorAll(selector));
  const svg = path => '<svg class="ico" aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" ' +
    'stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="' + path + '"/></svg>';
  const CHECK = svg('m5 12 5 5 10-11');
  const ALERT = svg('M10.2 4a2 2 0 0 1 3.6 0l8 14a2 2 0 0 1-1.8 3H4a2 2 0 0 1-1.8-3z M12 9v4 M12 17v.1');

  // 成功訊息改成右上角通知，自動消失（滑鼠停留時暫停）；錯誤與含操作連結的訊息保留到手動關閉。
  const toasts = document.createElement('div');
  toasts.className = 'toasts';
  toasts.setAttribute('aria-live', 'polite');
  document.body.append(toasts);
  const dismiss = flash => {
    if (!flash || flash.classList.contains('leaving')) return;
    flash.classList.add('leaving');
    setTimeout(() => flash.remove(), 190);
  };
  document.addEventListener('click', e => {
    const close = e.target.closest('.flash > button');
    if (close) dismiss(close.closest('.flash'));
  });
  $$('.flash').forEach(flash => {
    if (flash.getAttribute('role') === 'alert') return;
    if (!flash.querySelector('.ico')) flash.insertAdjacentHTML('afterbegin', CHECK);
    toasts.append(flash);
    if (flash.querySelector('a, form') || !flash.animate) return;
    const bar = document.createElement('i');
    bar.className = 'life';
    flash.append(bar);
    const life = bar.animate([{transform: 'scaleX(1)'}, {transform: 'scaleX(0)'}], {duration: 5000, fill: 'forwards'});
    life.onfinish = () => dismiss(flash);
    const holds = new Set();
    const hold = (key, on) => {
      if (life.playState === 'finished') return;
      on ? holds.add(key) : holds.delete(key);
      holds.size ? life.pause() : life.play();
    };
    flash.addEventListener('mouseenter', () => hold('hover', true));
    flash.addEventListener('mouseleave', () => hold('hover', false));
    flash.addEventListener('focusin', () => hold('focus', true));
    flash.addEventListener('focusout', e => { if (!flash.contains(e.relatedTarget)) hold('focus', false); });
    hold('hidden', document.hidden);
    document.addEventListener('visibilitychange', () => hold('hidden', document.hidden));
  });
  try {
    const url = new URL(location.href);
    if (url.searchParams.has('msg') || url.searchParams.has('form_error')) {
      url.searchParams.delete('msg');
      url.searchParams.delete('form_error');
      history.replaceState(history.state, '', url);
    }
  } catch {}

  // 顯示模式：記住手動選擇，未選擇時跟隨系統。
  const toggle = $('.theme');
  const scheme = matchMedia('(prefers-color-scheme: dark)');
  const theme = mode => {
    root.dataset.theme = mode;
    if (!toggle) return;
    toggle.title = mode === 'dark' ? '切換至淺色模式' : '切換至深色模式';
    toggle.setAttribute('aria-label', toggle.title);
  };
  const stored = () => { try { return localStorage.getItem('sw-theme'); } catch { return null; } };
  theme(root.dataset.theme || (scheme.matches ? 'dark' : 'light'));
  toggle?.addEventListener('click', () => {
    theme(root.dataset.theme === 'dark' ? 'light' : 'dark');
    try { localStorage.setItem('sw-theme', root.dataset.theme); } catch {}
  });
  scheme.addEventListener?.('change', e => { if (!stored()) theme(e.matches ? 'dark' : 'light'); });
  addEventListener('storage', e => {
    if (e.key === 'sw-theme' && e.newValue) theme(e.newValue);
  });

  // 離線開啟的報告：選單連回本機工作台。
  if (location.protocol === 'file:') {
    const anchor = $('a[href^="http://127.0.0.1:"]');
    const origin = anchor ? anchor.origin : 'http://127.0.0.1:8765';
    $$('.sitebar a[href^="/"], .topbar a[href^="/"]').forEach(a => a.href = origin + a.getAttribute('href'));
    const label = $('.local-label span');
    if (label) label.textContent = '離線報告';
  } else {
    // 子頁面（找宿主）在選單中單獨標示，上層項目保留淡色提示。
    const sub = $$('.sections a.sub').find(a => location.pathname.startsWith(new URL(a.href).pathname));
    if (sub) {
      $$('.sections a[aria-current=page]').forEach(a => a.setAttribute('aria-current', 'true'));
      sub.setAttribute('aria-current', 'page');
    }
  }

  // 窄螢幕抽屜式選單。
  const menu = $('.topbar .menu');
  const scrim = $('.scrim');
  const narrow = matchMedia('(max-width: 959px)');
  const setNav = (open, restore = true) => {
    if (!menu || root.classList.contains('nav-open') === open) return;
    root.classList.toggle('nav-open', open);
    scrim.hidden = !open;
    menu.setAttribute('aria-expanded', String(open));
    if (open) requestAnimationFrame(() => $('.side-close')?.focus());
    else if (restore) menu.focus();
  };
  menu?.addEventListener('click', () => setNav(true));
  scrim?.addEventListener('click', () => setNav(false));
  $('.side-close')?.addEventListener('click', () => setNav(false));
  narrow.addEventListener?.('change', e => { if (!e.matches) setNav(false, false); });

  // 彈出選單：點外面或按 Esc 關閉。
  document.addEventListener('click', e => {
    $$('.pop[open]').forEach(el => {
      if (!el.contains(e.target)) el.open = false;
    });
  });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    $$('.pop[open]').forEach(el => {
      el.open = false;
      el.querySelector('summary').focus();
    });
    if (root.classList.contains('nav-open')) setNav(false);
  });

  // 按 / 聚焦頁面上的搜尋框（頁面已有自訂快捷鍵時不重複處理）。
  addEventListener('keydown', e => {
    if (e.defaultPrevented || e.key !== '/' || e.metaKey || e.ctrlKey || e.altKey) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
    const search = $$('main input[type=search]').find(input => input.offsetParent !== null);
    if (!search) return;
    e.preventDefault();
    search.focus();
    search.select();
  });


  // 複製按鈕：短暫顯示結果後恢復原本的文字與圖示。
  $$('[data-copy]').forEach(button => {
    const original = button.innerHTML;
    let timer;
    button.addEventListener('click', async () => {
      const field = document.getElementById(button.dataset.copy);
      try {
        await navigator.clipboard.writeText(field.value);
        button.innerHTML = CHECK + '已複製';
        button.classList.add('copied');
      } catch {
        field.select();
        button.textContent = '已選取，請手動複製';
      }
      clearTimeout(timer);
      timer = setTimeout(() => {
        button.innerHTML = original;
        button.classList.remove('copied');
      }, 1800);
    });
  });

  // 確認對話框：data-sw-confirm 放在按鈕或表單上，確認後才送出。
  let dialog;
  const ask = (message, okLabel, danger) => new Promise(resolve => {
    if (!window.HTMLDialogElement) return resolve(confirm(message));
    if (!dialog) {
      dialog = document.createElement('dialog');
      dialog.className = 'sw-dialog';
      dialog.innerHTML = '<div class="sw-dialog-body"><h2>' + ALERT + '<span>請確認</span></h2><p></p>' +
        '<footer><button type="button" value="">取消</button><button type="button" class="primary" value="ok"></button></footer></div>';
      dialog.addEventListener('click', e => {
        const button = e.target.closest('button');
        if (button) dialog.close(button.value);
        else if (e.target === dialog) dialog.close('');
      });
      document.body.append(dialog);
    }
    dialog.querySelector('p').textContent = message;
    const ok = dialog.querySelector('[value=ok]');
    ok.textContent = okLabel || '確定';
    ok.classList.toggle('danger', danger);
    dialog.returnValue = '';
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok'), {once: true});
    dialog.showModal();
    dialog.querySelector('button').focus();
  });

  // 送出中狀態：防止重複送出，並在按鈕上顯示進度（頁面已有自訂處理的表單不重複套用）。
  const clearBusy = () => {
    $$('form[data-sw-busy]').forEach(form => delete form.dataset.swBusy);
    $$('button.is-loading').forEach(button => button.classList.remove('is-loading'));
  };
  addEventListener('submit', e => {
    if (e.target.dataset?.swBusy) {
      e.preventDefault();
      e.stopImmediatePropagation();
    }
  }, true);
  addEventListener('submit', e => {
    const form = e.target, button = e.submitter;
    const message = button?.dataset.swConfirm || form.dataset?.swConfirm;
    if (!message) return;
    if (form.dataset.swConfirmed) {
      delete form.dataset.swConfirmed;
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    ask(message, button?.dataset.swOk, Boolean(button?.hasAttribute('data-sw-danger'))).then(ok => {
      if (!ok) return;
      form.dataset.swConfirmed = '1';
      button ? form.requestSubmit(button) : form.requestSubmit();
    });
  }, true);
  addEventListener('submit', e => {
    const form = e.target, button = e.submitter;
    if (e.defaultPrevented || !(form instanceof HTMLFormElement)) return;
    const target = button?.getAttribute('formtarget') || form.getAttribute('target');
    if (target && target !== '_self') return;
    const method = (button?.getAttribute('formmethod') || form.getAttribute('method') || 'get').toLowerCase();
    if (method === 'dialog') return;
    form.dataset.swSent = '1';
    if (method !== 'post' || form.matches('[aria-busy], [data-sending]') || form.querySelector('[aria-busy]')) return;
    form.dataset.swBusy = '1';
    button?.classList.add('is-loading');
    setTimeout(clearBusy, 20000);
  });
  addEventListener('pageshow', e => {
    if (!e.persisted) return;
    clearBusy();
    $$('form[data-sw-sent]').forEach(form => delete form.dataset.swSent);
  });

  // 離開提醒：含文字欄位的表單有未送出的修改時，關閉或離開頁面前先提醒。
  const serialize = form => {
    try { return new URLSearchParams(new FormData(form)).toString(); } catch { return ''; }
  };
  let guarded = [];
  addEventListener('DOMContentLoaded', () => {
    guarded = $$('form').filter(form => !form.hasAttribute('data-noguard') && (form.hasAttribute('data-guard') ||
      ((form.getAttribute('method') || '').toLowerCase() === 'post' && form.querySelector('textarea:not([readonly])'))))
      .map(form => [form, serialize(form)]);
  });
  addEventListener('beforeunload', e => {
    const dirty = guarded.some(([form, initial]) => form.isConnected && !form.dataset.swSent &&
      (serialize(form) !== initial || $$('input[type=file]', form).some(input => input.files.length)));
    if (!dirty) return;
    e.preventDefault();
    e.returnValue = '';
  });

  // 錨點目標位在收合區塊內時自動展開，例如儲存「其他路線」草稿後回到該路線。
  const reveal = () => {
    let target = null;
    try { if (location.hash) target = document.getElementById(decodeURIComponent(location.hash.slice(1))); } catch {}
    let box = target && target.closest('details:not([open])');
    if (!box) return;
    for (; box; box = box.parentElement?.closest('details:not([open])')) box.open = true;
    requestAnimationFrame(() => target.scrollIntoView({block: 'start'}));
  };
  reveal();
  addEventListener('hashchange', reveal);

  // 頁內分段導覽：捲動時標示目前所在的區塊。
  const jumps = $('.case-jumps, .plan-anchor');
  if (jumps && 'IntersectionObserver' in window) {
    const links = $$('a[href^="#"]', jumps)
      .map(a => [a, document.getElementById(decodeURIComponent(a.hash.slice(1)))])
      .filter(([, section]) => section);
    const seen = new Map();
    const mark = () => {
      // 左右兩欄同時在畫面中時，優先標示剛點選（網址錨點）的區塊。
      const current = links.find(([a, section]) => a.hash === location.hash && seen.get(section)) ||
        links.find(([, section]) => seen.get(section)) || (scrollY < 60 ? links[0] : null);
      if (current) links.forEach(([a]) => a.classList.toggle('on', a === current[0]));
    };
    const watch = new IntersectionObserver(entries => {
      entries.forEach(entry => seen.set(entry.target, entry.isIntersecting));
      mark();
    }, {rootMargin: '-25% 0px -65% 0px'});
    links.forEach(([, section]) => watch.observe(section));
  }
})();
