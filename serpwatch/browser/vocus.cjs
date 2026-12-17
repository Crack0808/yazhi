'use strict';

// The only writable surface here is a newly opened article editor. Never use
// internal APIs or browser storage. Stop before submitting on unknown controls.
const ORIGIN = 'https://vocus.cc';
const TIMEOUT = { timeout: 2200 };
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const plain = value => value.replace(/\s+/gu, ' ').trim();
const onSite = page => page.url().startsWith(ORIGIN + '/');
const NAV = 'header,nav,[role=banner],[class*="navbar" i],[class*="site-header" i],[id="header"]';

function canonical(href, kind) {
  if (typeof href !== 'string') return '';
  const path = href.startsWith(ORIGIN + '/') ? href.slice(ORIGIN.length) : href;
  const valid = kind === 'user'
    ? /^\/user\/[a-zA-Z0-9_-]+\/?$/
    : /^\/article\/[a-f0-9]{24}\/?$/;
  if (!valid.test(path)) return '';
  return ORIGIN + path.replace(/\/$/, '');
}

async function unique(locator, wait = 0) {
  const visible = locator.filter({ visible: true });
  if (wait) await visible.first().waitFor({ timeout: wait }).catch(() => {});
  return await visible.count() === 1 ? visible : null;
}

// Only personal account navigation counts as proof. A feed, author byline,
// or just being on someone else's profile can never establish identity.
async function accountMenu(page) {
  const links = await page.locator('a[href*="/user/"]:visible').evaluateAll(nodes =>
    nodes.filter(link => {
      if (link.closest('article, [role=article], [contenteditable=true]')) return false;
      const label = (link.getAttribute('aria-label') || link.innerText).trim();
      if (link.closest('header,nav,[role=banner],[role=menu]') && !link.closest('main') &&
          /^(我的個人頁面|我的個人主頁|我的主頁|個人頁面|我的頁面)$/.test(label)) return true;
      for (let p = link.parentElement; p && !p.matches('body,main'); p = p.parentElement) {
        const menu = p.innerText;
        if (menu.length > 1000) break;
        if (/^登出(?:帳號)?$/m.test(menu) && /個人資料管理|帳號設定|個人頁面/.test(menu)) return true;
      }
      return false;
    }).map(link => link.getAttribute('href')));
  const accounts = new Set(links.map(link => canonical(link, 'user')));
  return accounts.size === 1 ? [...accounts][0] : '';
}

async function identify(page) {
  try {
    if (!onSite(page)) return '';
    const direct = await accountMenu(page);
    if (direct) return direct;
    const profile = canonical(page.url(), 'user');
    if (profile && await unique(page.locator('main,[role=main]').getByRole('button', {name: /^編輯個人資料$/}))) {
      return profile;
    }
    const bar = page.locator(NAV);
    if (await bar.getByText(/^登入(?: \/ 註冊)?$/).filter({visible: true}).count()) return '';
    const avatar = await unique(bar.locator(
      'button:has(img[alt*="avatar" i]),[role=button]:has(img[alt*="avatar" i]),' +
      '[aria-label="個人選單"],[aria-label="帳號選單"],[aria-haspopup=menu]:has(img)'
    ));
    if (!avatar || await avatar.getAttribute('aria-expanded', TIMEOUT) === 'true') return '';
    await avatar.click(TIMEOUT);
    await page.getByText(/^登出(?:帳號)?$/).first().waitFor({ timeout: 900 }).catch(() => {});
    const found = onSite(page) ? await accountMenu(page) : '';
    if (found && onSite(page)) await page.keyboard.press('Escape').catch(() => {});
    return found;
  } catch {
    return ''; // navigation, closed tab, incomplete login
  }
}

const action = (root, name) => root.getByRole('button', { name })
  .or(root.getByRole('link', { name })).or(root.getByRole('menuitem', { name }));

async function click(page, control, onAttempt) {
  if (!onSite(page) || !control || !await control.isEnabled(TIMEOUT)) return false;
  const href = await control.getAttribute('href', TIMEOUT);
  if (href && new URL(href, page.url()).origin !== ORIGIN) return false;
  onAttempt?.();
  await control.click(TIMEOUT);
  return true;
}

async function createArticle(page) {
  const bar = page.locator(NAV);
  const create = await unique(action(bar, /^創作$/), 1800) || await unique(bar.getByText(/^創作$/));
  if (!await click(page, create)) return null;
  const menu = page.locator('[role=dialog],[role=menu],dialog,[class*="dropdown" i],[class*="popover" i]')
    .filter({hasText: '貼文'});
  const article = await unique(action(menu, /^文章$/)
    .or(action(page, /^(?:寫文章|撰寫文章|建立文章|新增文章|創作文章)$/)), 2500)
    || await unique(menu.getByText(/^文章$/));
  if (!article) return null;
  const href = await article.getAttribute('href', TIMEOUT);
  if (href && /\/(?:article|draft|edit)\/[a-f0-9]{24}/i.test(href)) return null;
  const before = new Set(page.context().pages());
  if (!await click(page, article)) return null;
  for (let i = 0; i < 25; i++) {
    const opened = page.context().pages().filter(tab => !before.has(tab));
    if (opened.length > 1) return null;
    const editor = opened[0] || page;
    if (onSite(editor) && await unique(editor.locator(BODY))) return editor;
    await sleep(200);
  }
  return null;
}

const TITLE = 'input[placeholder*="標題"],textarea[placeholder*="標題"],' +
  'input[aria-label*="標題"],[contenteditable=true][data-placeholder*="標題"]';
const BODY = '[contenteditable=true]:is(.ProseMirror,.ql-editor,.public-DraftEditor-content,' +
  '[role=textbox],[data-placeholder*="內文"],[data-placeholder*="正文"]):not([data-placeholder*="標題"]),' +
  'textarea[placeholder*="內文"],textarea[placeholder*="正文"]';
async function read(field) {
  return field.evaluate(el => el.value ?? el.innerText, null, TIMEOUT);
}

async function fillNewArticle(page, job) {
  const editorUrl = page.url();
  if (canonical(editorUrl, 'article') || /[/?#](?:preview|drafts?|history)(?:[/?#]|$)/i.test(editorUrl)) return null;
  const body = await unique(page.locator(BODY));
  const title = await unique(page.locator(TITLE));
  if (!onSite(page) || !body || !title || (await read(body)).trim() || (await read(title)).trim() ||
      await body.locator('img,figure,iframe,video,audio,embed,hr,table,[contenteditable=false]').count()) return null;
  await title.fill(job.headline, TIMEOUT);
  if (page.url() !== editorUrl || (await read(body)).trim()) return null;
  await body.fill(job.content, TIMEOUT);
  await body.blur(TIMEOUT);
  const matches = async () => page.url() === editorUrl && (await read(title)).trim() === job.headline.trim()
    && plain(await read(body)) === plain(job.content);
  return await matches() ? matches : null;
}

// Verify the selected value of a labelled field, never a stray occurrence
// of the salon name on the page. A duplicate option is ambiguous.
async function selected(page, name, value, choose) {
  const field = await unique(page.getByRole('combobox', { name }));
  if (!field || !onSite(page)) return false;
  const current = () => field.evaluate(el =>
    (el.selectedOptions?.[0]?.label ?? el.value ?? el.innerText).trim(), null, TIMEOUT);
  if (await current() === value) return true;
  if (!choose) return false;
  if (await field.evaluate(el => el.tagName === 'SELECT', null, TIMEOUT)) {
    if (await field.getByRole('option', {name: value, exact: true, includeHidden: true}).count() !== 1) return false;
    await field.selectOption({ label: value }, TIMEOUT);
  } else {
    if (!await click(page, field)) return false;
    const option = await unique(page.getByRole('option', { name: value, exact: true }), 1000);
    if (!await click(page, option)) return false;
  }
  return onSite(page) && await current() === value;
}

const SALON = /^(?:選擇|發佈至)?沙龍$/;
const FREE = {name: /^免費公開$/, checked: true};

async function settings(page, job, choose) {
  if (job.category && !await selected(page, /^(?:文章分類|全站分類|分類)$/, job.category, choose)) return false;
  if (!await selected(page, SALON, job.salon, choose)) return false;
  const free = await unique(page.getByRole('radio', FREE));
  return !!free && !await page.getByRole('radio', { name: /私密|排程|付費/, checked: true }).count();
}

const TAG_LABEL = /^(?:請)?(?:輸入|設定|新增|加入)?(?:文章)?(?:關鍵字|標籤|Tags?)(?:\s*(?:[(（]Tags?[)）]|\/\s*Tags?))?$/i;

// Only a committed chip in the same control counts. The title, a suggestion
// or a value still being typed in the input is not proof of selection.
function tagState(input, tag) {
  if (input.disabled || input.readOnly || input.closest('nav,header,[role=search],[contenteditable=true]') ||
      /搜尋|搜索|search/i.test(input.getAttribute('aria-label') || input.placeholder)) return null;
  const box = input.closest('fieldset,[role=group],[data-field=tags],[data-field=keywords]') || input.parentElement;
  if (box.querySelectorAll('input:not([type=hidden]),textarea,select').length !== 1) return null;
  const selected = '[aria-selected=true],[data-selected-tag]';
  const tokens = box.querySelectorAll(selected + ',[class*="chip" i],[class*="tag" i],[class*="keyword" i]');
  const removable = node => [...node.querySelectorAll('button,[role=button]')].some(btn =>
    /^(?:移除|刪除|remove|delete|×|✕)/i.test((btn.getAttribute('aria-label') || btn.innerText).trim()));
  const matches = [...tokens].filter(node => !node.contains(input) &&
    !node.closest('[role=listbox],[role=menu],[aria-hidden=true]') && node.getClientRects().length &&
    getComputedStyle(node).visibility === 'visible' && (node.matches(selected) || removable(node)) &&
    node.innerText.trim().replace(/^#/, '').replace(/\s*[×✕]$/, '') === tag);
  return {text: input.value, inForm: !!input.form,
    count: matches.filter(node => !matches.some(other => node !== other && node.contains(other))).length};
}

async function articleTag(page, tag, choose) {
  const panel = page.locator('dialog,[role=dialog],form,aside,section,[class*="publish" i]')
    .filter({has: page.getByRole('combobox', {name: SALON})})
    .filter({has: page.getByRole('radio', FREE)});
  const input = await unique(panel.getByRole('textbox', {name: TAG_LABEL})
    .or(panel.getByRole('combobox', {name: TAG_LABEL})).or(panel.getByPlaceholder(TAG_LABEL))
    .and(page.locator('input:not([type]),input[type=text]')));
  if (!input || !onSite(page)) return false;
  const state = () => input.evaluate(tagState, tag, TIMEOUT);
  const before = await state();
  if (!before || before.text) return false;
  if (before.count || !choose) return before.count === 1;
  await input.fill(tag, TIMEOUT);
  const typed = await state();
  if (!typed || !onSite(page)) return false;
  if (typed.count) return typed.count === 1 && !typed.text;
  if (typed.text !== tag) return false;
  // Never press Enter inside a form: that can submit the article prematurely.
  const add = input.locator('..').getByRole('button', {name: /^(?:新增|加入)(?:關鍵字|標籤)$/})
    .and(page.locator('button[type=button]'));
  if (await add.count()) {
    if (!await click(page, await unique(add))) return false;
  } else if (!typed.inForm) {
    await input.press('Enter', TIMEOUT);
  } else return false;
  for (let i = 0; i < 10 && onSite(page); i++) {
    const after = await state();
    if (!after || after.count > 1) return false;
    if (after.count === 1 && !after.text) return true;
    await sleep(100);
  }
  return false;
}

async function submit(page, job, matches, onAttempt) {
  const publishButton = () => unique(page.getByRole('button', {name: /^公開發[佈布]$/}));
  if (!await publishButton()) {
    const setup = await unique(action(page, /^發[佈布](?:設定|工具)$/));
    if (!await click(page, setup)) return false;
    await page.getByRole('combobox').first().waitFor(TIMEOUT);
  }
  if (!await settings(page, job, true)) return false;
  if (job.tag && !await articleTag(page, job.tag, true).catch(() => false)) return 'tag';
  // A separate tab in the same profile checks for a changed session, even
  // when the editor has no account navigation.
  const check = await page.context().newPage();
  try {
    await check.goto(ORIGIN + '/', {waitUntil: 'domcontentloaded', timeout: 10000});
    let confirmed = '';
    for (let i = 0; i < 10 && !confirmed; i++) {
      confirmed = await identify(check);
      if (!confirmed) await sleep(600);
    }
    if (confirmed !== job.identity) return 'mismatch';
  } finally {
    await check.close();
  }
  if (!await matches() || !await settings(page, job, false)) return false;
  if (job.tag && !await articleTag(page, job.tag, false).catch(() => false)) return 'tag';
  return click(page, await publishButton(), onAttempt);
}

function articleEvidence(job, evidence) {
  return evidence.title === job.headline.trim() &&
    canonical(evidence.author, 'user') === job.identity &&
    plain(evidence.text).includes(plain(job.content));
}

// A private share link may be readable while logged out. Require the exact
// URL on the author's public profile under the expected salon as well.
async function publicArticle(browser, url, job) {
  const context = await browser.newContext();
  try {
    const reader = await context.newPage();
    const visit = async target => {
      const response = await reader.goto(target, { waitUntil: 'domcontentloaded', timeout: 9000 });
      return response?.ok() && reader.url() === target;
    };
    // A redirect can precede both client-side rendering and propagation to
    // the public author listing. Only reread that listing, never the editor.
    const path = new URL(url).pathname;
    const card = reader.locator('a[href*="' + path + '"]:visible');
    const readCards = () => card.evaluateAll(links =>
      links.map(link => {
        for (let p = link.parentElement; p && p !== document.body; p = p.parentElement) {
          const articles = new Set(Array.from(p.querySelectorAll('a[href*="/article/"]'), a => a.href));
          if (articles.size !== 1) break;
          const salons = Array.from(p.querySelectorAll('a[href*="/salon/"]'))
            .filter(a => a.getClientRects().length && a.origin === location.origin)
            .map(a => a.innerText.trim()).filter(Boolean);
          if (salons.length === 1) return {href: link.href, salon: salons[0], title: link.innerText.trim()};
        }
        return {};
      }));
    let listed = false;
    for (const timeout of [1800, 3200, 5000]) {
      if (!await visit(job.identity)) return false;
      await card.first().waitFor({timeout}).catch(() => {});
      const cards = (await readCards()).filter(e => canonical(e.href, 'article') === url && e.title);
      if (reader.url() !== job.identity) return false;
      if (!cards.length) continue;
      if (!cards.every(e => e.salon === job.salon && e.title === job.headline.trim())) return false;
      listed = true;
      break;
    }
    if (!listed) return false;
    if (!await visit(url)) return false;
    const title = await unique(reader.locator('h1'), 2000);
    if (!title) return false;
    const evidence = await title.evaluate(el => {
      const after = node => el.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_FOLLOWING;
      const author = Array.from(document.querySelectorAll('a[href*="/user/"]'))
        .find(a => after(a) && a.getClientRects().length && a.innerText.trim());
      const root = el.closest('article,main') || document.body;
      return {title: el.innerText.trim(), author: author?.href, text: root.innerText};
    }, null, TIMEOUT);
    return reader.url() === url && articleEvidence(job, evidence);
  } finally {
    await context.close();
  }
}

async function publish(page, job, report = () => {}) {
  const failed = message => ({state: 'failed', url: '', message});
  if (job.platform !== 'vocus' || job.manual || job.operation !== 'create' || job.update || job.target || job.target_url)
    return failed('方格子背景發文僅限已驗證帳號新增文章。');
  if (job.tag !== undefined && job.tag !== '' &&
      (typeof job.tag !== 'string' || !/^[\p{L}\p{N}_]{1,30}$/u.test(job.tag) || /^_+$/.test(job.tag)))
    return failed('方格子標籤須為 1 至 30 個字母、數字或底線，請勿加 #。');
  if (!job.identity || canonical(job.identity, 'user') !== job.identity ||
      !job.headline?.trim() || !job.content?.trim() || !job.salon?.trim()) {
    return failed('請填寫已登入的帳號、完整沙龍名稱、標題與內文。');
  }
  if (await identify(page) !== job.identity)
    return {...failed('無法核對方格子帳號，請重新登入並確認個人頁面。'), reauth: true};
  const context = page.context();
  const otherTabs = new Set(context.pages().filter(tab => tab !== page));
  let attempted = false;
  try {
    const editor = await createArticle(page);
    if (!editor) return failed('找不到方格子新增文章的編輯器，未送出。');
    const matches = await fillNewArticle(editor, job);
    if (!matches) return failed('無法確認空白編輯器或待發內容，未送出。');
    const submitted = await submit(editor, job, matches, () => { attempted = true; });
    if (submitted === 'mismatch')
      return {...failed('登入身分已變更或無法核對，未送出。請重新登入。'), reauth: true};
    if (submitted === 'tag')
      return failed('無法確認方格子發佈設定中的關鍵字已選取，未送出。請檢查標籤設定。');
    if (!submitted) return failed('無法確認方格子沙龍、分類、免費公開設定或發布按鈕，未送出。');
    report('正在核對方格子公開文章與作者。');
  } catch {
    if (!attempted) return failed('方格子編輯作業中斷，未送出。');
    report('正在核對方格子發布結果，勿重複發送。');
  }
  // A click timeout can mean success. Inspect only this submission's redirects,
  // never resubmit, and never wait for someone to use a hidden browser.
  for (let i = 0; i < 30; i++) {
    const tabs = context.pages().filter(tab => !otherTabs.has(tab) && !tab.isClosed());
    if (!tabs.length) break;
    const candidates = new Set(tabs.map(tab => canonical(tab.url(), 'article')).filter(Boolean));
    if (candidates.size > 1) break;
    if (candidates.size === 1) {
      const [url] = candidates;
      if (await publicArticle(context.browser(), url, job).catch(() => false)) {
        return {state: 'published', url, message: '已核對方格子公開文章、作者與沙龍。'};
      }
      break;
    }
    await sleep(400);
  }
  return {state: 'pending', url: '', message: '尚未核實公開文章，請到方格子確認發佈結果並回填網址，勿重複發送。'};
}

module.exports = { identify, publish, canonical, articleEvidence };
