(() => {
  const area = document.querySelector('body.auth-page > .auth-panel, #content .auth-settings');
  if (!area) return;
  const signIn = area.querySelector('form[action="/login"], form[action="/login/verify"]');
  if (signIn) {
    const submit = signIn.querySelector('button.primary');
    const unlock = () => {
      submit.classList.remove('is-loading');
      submit.disabled = false;
      signIn.removeAttribute('aria-busy');
    };
    signIn.addEventListener('submit', () => {
      signIn.setAttribute('aria-busy', 'true');
      submit.disabled = true;
      submit.classList.add('is-loading');
      setTimeout(unlock, 30000);
    });
    window.addEventListener('pageshow', unlock);
  }
  // 返回歷史頁面時，避免顯示上一次綁定的 QR 碼或設定金鑰。
  if (area.querySelector('#auth-code')) {
    window.addEventListener('pagehide', () => area.replaceChildren());
    window.addEventListener('pageshow', event => {
      if (event.persisted) location.replace('/login');
    });
  }
  for (const button of area.querySelectorAll('.auth-show')) {
    const field = button.closest('.auth-field').querySelector('input');
    function reveal(show) {
      field.type = show ? 'text' : 'password';
      button.textContent = show ? '隱藏密碼' : '顯示密碼';
    }
    button.hidden = false;
    button.addEventListener('click', () => reveal(field.type === 'password'));
    field.form.addEventListener('submit', () => reveal(false));
    window.addEventListener('pagehide', () => {
      reveal(false);
      field.value = '';
    });
  }
})();
