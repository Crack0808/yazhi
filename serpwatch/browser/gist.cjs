'use strict';

// Only the authenticated account menu and the new, single-file Gist page.
// Neither an existing editor nor a public byline identifies the signed-in owner.
const managed = require('./managed.cjs');
const editor = 'https://gist.github.com/';
const ui = {timeout: 3000};
const nav = {waitUntil: 'domcontentloaded', timeout: 15000};
const failed = (message, reauth = false) => ({state:'failed', url:'', message, reauth});
const uncertain = () => ({state:'pending', url:'', message:'尚未核對到公開 Gist 與完整內容，請勿重複送出。'});
const normal = text => typeof text === 'string' ? text.replace(/\r\n?/g, '\n') : null;

async function identify(page, job) {
  if (job.platform !== 'github') return '';
  const user = await managed.identify(page, job);
  if (user || job.action !== 'publish') return user;
  // Some user-menu buttons show a decorative avatar with no accessible username.
  // Only expand this particular menu. Never infer an identity from the current URL.
  if (!/^https:\/\/(?:gist\.)?github\.com\/$/.test(page.url())) return '';
  try {
    const toggle = page.locator('header, [role=banner]').getByRole('button', {
      name:/^(?:Open user navigation menu|View profile and more)$/i, expanded:false
    });
    if (await toggle.count() !== 1) return '';
    await toggle.click(ui);
    await page.getByRole('link', {name:/^Your (?:profile|gists)$/i}).first()
      .waitFor({timeout:1200}).catch(() => {});
    return await managed.identify(page, job);
  } catch { return ''; }
}

async function unique(locator) {
  const visible = locator.filter({visible:true});
  return await visible.count() === 1 ? visible : null;
}

async function fields(form) {
  const title = form.locator('input[name="gist[description]"]');
  const filename = form.locator('input[name="gist[filenames][]"],input[name="gist[files][][filename]"]');
  const body = await unique(form.locator('textarea[name="gist[contents][]"],textarea[name="gist[files][][content]"],' +
    '.cm-content[contenteditable=true],.CodeMirror:not(.CodeMirror-readonly)'));
  if (!body) return null;
  for (const field of [title, filename]) {
    if (await field.count() !== 1 || !await field.isVisible() || !await field.isEditable(ui)) return null;
  }
  // CodeMirror draws its own visible lines. Do not write to its hidden buffer.
  const codeMirror = await body.evaluate(el => el.classList.contains('CodeMirror') ||
    el.classList.contains('cm-content'), null, ui);
  if (!codeMirror && !await body.isEditable(ui)) return null;
  const matches = async (description, file, text) =>
    await title.inputValue(ui) === description && await filename.inputValue(ui) === file &&
    normal(await body.evaluate(el => {
      if (el.tagName === 'TEXTAREA') return el.value;
      const lines = el.querySelectorAll('.cm-line, .CodeMirror-line');
      if (!lines.length || el.querySelector('.cm-gap,.CodeMirror-foldmarker')) return null;
      return [...lines].map(line => line.textContent === '\u200b' ? '' : line.textContent).join('\n');
    }, null, ui)) === text;
  return {title, filename, body, codeMirror, matches};
}

const publicLabel = /^Create public gist$/i;
async function choosePublic(form) {
  const submit = form.getByRole('button', {name:publicLabel})
    .and(form.locator('button[type=submit], input[type=submit], button:not([type])'));
  if (await submit.count() === 0) {
    // GitHub defaults to a secret Gist. Only choose an explicit public menu
    // option, and do not treat that option as the final submit button.
    const group = form.locator('.BtnGroup, .ButtonGroup, [role=group]')
      .filter({hasText: /Create secret gist/i});
    const toggle = await unique(group.locator('summary, button[type=button][aria-haspopup=menu]'));
    if (!toggle) return null;
    await toggle.click(ui);
    const choice = await unique(group.locator('label, button[type=button], [role=menuitemradio]:is(div,li)')
      .filter({hasText:/^\s*Create public gist(?:\s|$)/i}));
    if (!choice || !await choice.evaluate(el => el.tagName !== 'LABEL' || el.control?.type === 'radio', null, ui))
      return null;
    await choice.click(ui);
    await submit.waitFor(ui);
  }
  return unique(submit);
}

async function ready(button) {
  if (!button || !await button.isEnabled(ui)) return false;
  return button.evaluate(el => {
    const form = el.form;
    if (el.type !== 'submit' || !form || el.closest('form') !== form || form.method !== 'post' ||
        form.action !== 'https://gist.github.com/gists' || el.hasAttribute('formaction') ||
        el.hasAttribute('formmethod') || el.hasAttribute('formtarget')) return false;
    const visibility = form.querySelectorAll('input[name="gist[public]"]:checked, input[name="public"]:checked');
    if ([...visibility].some(input => !['1', 'true', 'public'].includes(input.value))) return false;
    return !['gist[public]', 'public'].includes(el.name) || ['1', 'true', 'public'].includes(el.value);
  }, null, ui);
}

// A secret Gist is also readable by URL, so a redirect is insufficient.
// Require the owner's signed-out listing, the description, and the raw file.
async function verify(browser, job, url) {
  const owner = job.identity.slice('https://github.com/'.length);
  const profile = editor + owner;
  if (!url.startsWith(profile + '/') || !/^[a-f0-9]{20,40}$/.test(url.slice(profile.length + 1))) return false;
  const reader = await browser.newContext({serviceWorkers:'block'});
  try {
    const page = await reader.newPage();
    const entry = page.getByRole('link', {name:'README.md', exact:true})
      .and(page.locator('a[href$="/' + url.slice(profile.length + 1) + '"]'));
    let listed = false;
    // The public listing can lag behind the creation redirect. Recheck just
    // this new ID on the signed-out page and never resubmit the form.
    for (const timeout of [1000, 2000, 3000]) {
      if (!(await page.goto(profile, {...nav, timeout:6000}))?.ok() || page.url() !== profile) return false;
      await entry.first().waitFor({timeout}).catch(() => {});
      if (await entry.evaluateAll((nodes, target) => nodes.some(node => node.href === target), url)) {
        listed = true;
        break;
      }
    }
    if (!listed || page.url() !== profile) return false;
    if (!(await page.goto(url, nav))?.ok() || page.url() !== url) return false;
    if (!await page.getByText(job.headline, {exact:true}).first().isVisible()) return false;
    const raw = await unique(page.getByRole('link', {name:'Raw', exact:true}));
    if (!raw) return false;
    const target = await raw.evaluate(a => a.href, null, ui);
    const path = url.slice(editor.length) + '/raw/';
    const prefixes = [editor + path, 'https://gist.githubusercontent.com/' + path];
    const prefix = prefixes.find(value => target.startsWith(value));
    if (!prefix || !/^(?:[0-9a-f]{40}\/)?README\.md$/.test(target.slice(prefix.length))) return false;
    const reply = await page.goto(target, nav);
    if (!reply?.ok() || !prefixes.some(value => page.url() === value + target.slice(prefix.length))
        || !/^text\/plain\b/i.test(reply.headers()['content-type'])) return false;
    return normal(await page.locator('body pre').textContent(ui)) === normal(job.content);
  } finally {
    await reader.close();
  }
}

async function publish(page, job, report = () => {}) {
  if (job.platform !== 'github' || job.manual || job.operation !== 'create' || job.update ||
      job.target || job.target_url || job.media_url || job.video_path)
    return failed('GitHub 僅支援已驗證帳號建立公開的 Markdown Gist。');
  if (![job.headline, job.content].every(value => typeof value === 'string' && value.trim() && !value.includes('\0')) ||
      /[\r\n]/.test(job.headline)) return failed('請填寫單行標題與技術筆記或程式碼。');
  const bound = async () => job.identity && await identify(page, job) === job.identity;
  const verified = async () => page.url() === editor && await bound() && page.url() === editor;
  let attempted = false;
  try {
    if (!await bound()) return failed('無法核對 GitHub 帳號，請重新登入。', true);
    await page.goto(editor, nav);
    if (!await verified()) return failed('Gist 登入身分不符，請重新登入 GitHub。', true);
    const form = await unique(page.locator('form[method=post i][action="/gists"],' +
      'form[method=post i][action="https://gist.github.com/gists"]'));
    const controls = form && await fields(form);
    if (!controls || !await controls.matches('', '', '')) return failed('找不到唯一且空白的 Gist 編輯器，未送出。');
    report('正在核對 GitHub 帳號與 README.md 內容。');
    const {title, filename, body, codeMirror, matches} = controls;
    await title.fill(job.headline, ui);
    await filename.fill('README.md', ui);
    if (!await verified() || !await matches(job.headline, 'README.md', '')) return failed('編輯器或帳號已變更，未送出。');
    const text = normal(job.content);
    if (codeMirror) {
      await body.click(ui);
      if (!await body.evaluate(el => el.contains(el.ownerDocument.activeElement), null, ui))
        return failed('無法確認 GitHub 文字編輯器，未送出。');
      await page.keyboard.insertText(text);
    } else {
      await body.fill(text, ui);
    }
    const submit = await choosePublic(form);
    if (!await verified() || !await matches(job.headline, 'README.md', text) ||
        !await ready(submit) || page.url() !== editor) return failed('無法確認公開設定或稿件內容，未送出。');
    attempted = true;
    // A click timeout can happen after the form was accepted. The only
    // permitted next action is to inspect this submission's result.
    await submit.click(ui).catch(() => {});
    report('正在核對公開 Gist 與原始檔案。');
    await page.waitForURL(url => url.href !== editor && url.href !== editor + 'gists', nav);
    const url = page.url();
    if (await verify(page.context().browser(), job, url))
      return {state:'published', url, message:'已核對公開 Gist、帳號與 README.md 內容。'};
    return uncertain();
  } catch {
    return attempted ? uncertain() : failed('無法確認 GitHub 編輯器或登入狀態，未送出。');
  }
}

module.exports = {identify, publish};
