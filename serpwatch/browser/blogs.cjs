'use strict';

const {setTimeout: delay} = require('node:timers/promises');
const HOME = {medium: 'https://medium.com/', pixnet: 'https://www.pixnet.net/'};
const PANEL = 'https://panel.pixnet.tw/';
const NAV = {waitUntil: 'domcontentloaded', timeout: 12000};
const UI = {timeout: 2500};
const plain = text => text.replace(/\s+/gu, ' ').trim();
const owns = (page, origin) => !page.isClosed() && page.url().startsWith(origin);
const pending = () => ({state: 'pending', url: '', message: '尚未核實公開文章，請先確認是否已發佈並回填網址，勿重複發送。'});

function https(raw) {
  if (typeof raw !== 'string' || !raw.startsWith('https://') || /[\s\\]/.test(raw)
      || /\/(?:\.|%2e){1,2}(?:\/|[?#]|$)/i.test(raw)) return null;
  try {
    const u = new URL(raw);
    return u.protocol === 'https:' && !u.username && !u.password && !u.port ? u : null;
  } catch { return null; }
}

function profile(raw, platform) {
  const u = https(raw);
  if (!u) return '';
  if (platform === 'medium') {
    if (u.hostname === 'medium.com' && /^\/@[A-Za-z0-9_.-]+\/?$/.test(u.pathname))
      return u.origin + u.pathname.replace(/\/$/, '');
    const subdomain = /^([a-z0-9-]+)\.medium\.com$/.exec(u.hostname);
    if (subdomain && !/^(www|help|blog|policy|about|support|cdn)$/.test(subdomain[1]) && u.pathname === '/')
      return HOME.medium + '@' + subdomain[1];
  }
  if (platform === 'pixnet' && /^[a-z0-9][a-z0-9-]*\.pixnet\.net$/.test(u.hostname)
      && !/^(?:www|panel|login|member|accounts|api)\./.test(u.hostname) && /^\/blog\/?$/.test(u.pathname))
    return u.origin + '/blog';
  return '';
}

// Only a personal blog permalink can be associated with this account. Never
// turn an editor/preview/sharing token into proof of a public post.
function permalink(raw, job) {
  const u = https(raw);
  if (!u || !job.identity || profile(job.identity, job.platform) !== job.identity) return '';
  if ([...u.searchParams.keys()].some(key => !/^(source|utm_\w+)$/.test(key))) return '';
  if (u.hash) return '';
  const path = u.pathname.replace(/\/$/, '');
  if (job.platform === 'pixnet') {
    if (u.origin + '/blog' !== job.identity || !/^\/blog\/posts?\/\d+(?:-[^/]+)?$/.test(path)) return '';
    try {
      if (/[\u0000-\u001f\u007f/\\?#]/.test(decodeURIComponent(path.split('/').pop()))) return '';
    } catch { return ''; }
    return u.origin + path;
  }
  const owner = job.identity.slice(HOME.medium.length + 1);
  const prefix = u.hostname === 'medium.com' ? '/@' + owner + '/' : '/';
  if (prefix === '/' && u.hostname !== owner.toLowerCase() + '.medium.com') return '';
  const slug = path.slice(prefix.length);
  if (!path.startsWith(prefix) || !/^(?:[^/]+-)?[a-f0-9]{12}$/.test(slug) || /%2f|%5c/i.test(slug)) return '';
  return u.origin + path;
}

async function unique(locator, wait = 0) {
  const visible = locator.filter({visible: true});
  if (wait) await visible.first().waitFor({timeout: wait}).catch(() => {});
  return await visible.count() === 1 ? visible : null;
}

async function action(page, origin, name, wait = 1500) {
  const control = await unique(page.getByRole('button', {name}).or(page.getByRole('link', {name})), wait);
  if (!control || !owns(page, origin) || !await control.isEnabled(UI)) return false;
  const href = await control.getAttribute('href', UI);
  if (href) {
    const target = new URL(href, page.url());
    if (!target.href.startsWith(origin) || /\/(?:posts|drafts)\/\d+/.test(target.pathname)) return false;
  }
  await control.click(UI);
  return true;
}

async function openLogin(page, job) {
  if (!Object.hasOwn(HOME, job.platform) || !owns(page, HOME[job.platform])) return false;
  const name = job.platform === 'medium' ? /^Sign in$/i : /^登入$/;
  return action(page, HOME[job.platform], name, 2600);
}

// Medium documents /me as the redirect to the current account. Probe in a
// separate tab so an unfinished sign-in or verification dialog is untouched.
const retryAt = new WeakMap();
async function mediumAccount(page) {
  if (!owns(page, HOME.medium) || /^https:\/\/medium\.com\/m\/(?:signin|register)/.test(page.url())) return '';
  const context = page.context();
  if (Date.now() < (retryAt.get(context) || 0)) return '';
  if (await page.locator('[role=dialog]:visible').count() ||
      await page.getByText(/^Sign in$/i).filter({visible: true}).count()) return '';
  retryAt.set(context, Date.now() + 9000);
  const probe = await context.newPage();
  try {
    const response = await probe.goto(HOME.medium + 'me', NAV);
    if (!response?.ok()) return '';
    const account = profile(probe.url(), 'medium');
    if (account) retryAt.delete(context);
    return account;
  } finally {
    await probe.close().catch(() => {});
  }
}

// On the homepage the "部落格" link is meaningful only in the account
// menu alongside 後台 and 帳號設定. The editor must independently identify
// the selected blog in panel navigation; never trust a feed or post byline.
async function pixnetAccount(page, panel = false) {
  const origin = panel ? PANEL : HOME.pixnet;
  if (!owns(page, origin)) return '';
  const links = await page.locator('a[href*=".pixnet.net/blog"]:visible').evaluateAll((nodes, panel) =>
    nodes.filter(a => {
      if (a.closest('article,[role=article],[contenteditable=true]')) return false;
      const name = (a.getAttribute('aria-label') || a.getAttribute('title') || a.innerText).trim();
      if (panel) return a.closest('header,nav,aside,[role=banner],[role=navigation]') &&
        /^(?:我的部落格|查看部落格|前往部落格|部落格前台|前往前台|查看前台)$/.test(name);
      if (!/^(?:我的)?部落格$/.test(name)) return false;
      for (let p = a.parentElement; p && !p.matches('body,main'); p = p.parentElement) {
        const text = p.innerText;
        if (text.length > 600) break;
        if (text.includes('後台') && (text.includes('帳號設定') || text.includes('登出'))) return true;
      }
      return false;
    }).map(a => a.href), panel);
  const accounts = new Set(links.map(url => profile(url, 'pixnet')));
  return owns(page, origin) && accounts.size === 1 ? [...accounts][0] : '';
}

async function identify(page, job) {
  try {
    if (job.platform === 'medium') return await mediumAccount(page);
    if (job.platform !== 'pixnet' || !owns(page, HOME.pixnet)) return '';
    const direct = await pixnetAccount(page);
    if (direct || await page.getByRole('button', {name: /^登入$/}).count()) return direct;
    const avatar = await unique(page.locator('header,nav,[role=banner]').locator(
      'button:has(img[alt*="avatar" i]),button:has(img[alt*="頭像"]),[aria-label="頭像選單"],[aria-label="帳號選單"]'
    ));
    if (!avatar || await avatar.getAttribute('aria-expanded', UI) === 'true') return '';
    await avatar.click(UI);
    await page.getByText(/^帳號設定$/).first().waitFor({timeout: 1200}).catch(() => {});
    return await pixnetAccount(page);
  } catch { return ''; }
}

const TITLE = 'input[placeholder*="標題"],textarea[placeholder*="標題"],input[aria-label*="標題"]';
const BODY = '[contenteditable=true]:is(.ProseMirror,.ql-editor,.ck-editor__editable,[role=textbox]),' +
  'textarea[placeholder*="內文"],textarea[placeholder*="正文"]';
const read = control => control.evaluate(el => el.value ?? el.innerText, null, UI);

async function newPixnetPost(page) {
  await page.goto(PANEL, NAV);
  if (!owns(page, PANEL) || /\/(?:posts|drafts)\/\d+/.test(page.url())) return false;
  const create = /^(?:新增文章|新增一篇文章|寫文章|建立文章|發表新文章|撰寫文章)$/;
  if (await action(page, PANEL, create, 3200)) return true;
  if (!await action(page, PANEL, /^我的文章$/)) return false;
  return action(page, PANEL, create);
}

// The official settings default to private. Only change the labelled
// reading-permission field, with an unambiguous exact option.
async function makePublic(page) {
  const field = await unique(page.getByRole('combobox', {name: /^文章閱讀權限/}));
  if (!field || !owns(page, PANEL)) return false;
  const current = () => field.evaluate(el =>
    (el.selectedOptions?.[0]?.label ?? el.value ?? el.innerText).trim(), null, UI);
  const before = await current();
  if (before === '公開') return true;
  if (before !== '私密') return false;
  if (await field.evaluate(el => el.tagName === 'SELECT', null, UI)) {
    if (await field.getByRole('option', {name: '公開', exact: true, includeHidden: true}).count() !== 1) return false;
    await field.selectOption({label: '公開'}, UI);
  } else {
    await field.click(UI);
    const option = await unique(page.getByRole('option', {name: '公開', exact: true}), 1200);
    if (!option || !owns(page, PANEL)) return false;
    await option.click(UI);
  }
  return owns(page, PANEL) && await current() === '公開';
}

async function fillPixnet(page, job, report, onAttempt) {
  const title = await unique(page.locator(TITLE), 3200);
  const body = await unique(page.locator(BODY));
  const editor = page.url();
  if (!title || !body || !owns(page, PANEL) || /\/(?:posts|drafts)\/\d+/.test(editor)) return false;
  if (await pixnetAccount(page, true) !== job.identity) return false;
  if (!/^(?:未命名文章|無標題)?$/.test((await read(title)).trim()) || (await read(body)).trim()
    || await body.locator('img,figure,iframe,video,audio,embed,hr,table,[contenteditable=false]').count()) return false;
  await title.fill(job.headline, UI);
  if (page.url() !== editor || (await read(body)).trim()) return false;
  await body.fill(job.content, UI);
  await body.blur(UI);
  report('已填入痞客邦文章，正在核對發佈權限。');
  if (page.url() !== editor) return false;
  const category = await unique(page.getByRole('combobox', {name: /^全站文章分類\s*[(（]主要[)）]/}));
  if (category && await category.evaluate(el => el.tagName === 'SELECT' && !el.value, null, UI)) {
    if (await category.getByRole('option', {name: '不設分類', exact: true, includeHidden: true}).count() !== 1) return false;
    await category.selectOption({label: '不設分類'}, UI);
  }
  if (!await makePublic(page)) return false;
  if (await page.getByRole('checkbox', {name: /排程|預約|協作/, checked: true}).count()) return false;
  if (await pixnetAccount(page, true) !== job.identity || page.url() !== editor ||
      (await read(title)).trim() !== job.headline.trim() || plain(await read(body)) !== plain(job.content)) return false;
  const submit = await unique(page.getByRole('button', {name: /^發布$/}));
  if (!submit || !await submit.isEnabled(UI) || page.url() !== editor) return false;
  onAttempt();
  await submit.click(UI);
  return true;
}

// A preview or unlisted link alone does not count: require both the public
// account's listing and the rendered article in a signed-out browser context.
async function verify(browser, job, url) {
  const context = await browser.newContext();
  try {
    const reader = await context.newPage();
    const visit = async target => (await reader.goto(target, {waitUntil: 'domcontentloaded', timeout: 8000}))?.ok();
    // The public listing can use the legacy slug while the editor returns a
    // numeric permalink. Compare the post ID only after checking blog ownership.
    const postId = href => permalink(href, job).match(/\/posts?\/(\d+)/)?.[1];
    const id = postId(url);
    if (!id) return false;
    const card = reader.locator('a[href*="/blog/posts/' + id + '"]:visible,a[href*="/blog/post/' + id + '"]:visible');
    let listed = false;
    for (const timeout of [1800, 3200, 5000]) {
      if (!await visit(job.identity) || profile(reader.url(), job.platform) !== job.identity) return false;
      await card.first().waitFor({timeout}).catch(() => {});
      const links = await card.evaluateAll(nodes => nodes.map(a => a.href));
      if (links.some(href => postId(href) === id)) {
        listed = true;
        break;
      }
    }
    if (!listed || profile(reader.url(), job.platform) !== job.identity ||
        !await visit(url) || postId(reader.url()) !== id) return false;
    const headline = await unique(reader.getByRole('heading', {name: job.headline.trim(), exact: true}), 1800);
    if (!headline) return false;
    const text = await headline.evaluate(el => {
      const root = el.closest('article,.article,.post,main') || document.body;
      const text = root.innerText;
      const offset = text.indexOf(el.innerText);
      return offset < 0 ? '' : text.slice(offset + el.innerText.length);
    }, null, UI);
    return plain(text).includes(plain(job.content)) && postId(reader.url()) === id &&
      permalink(reader.url(), job);
  } finally {
    await context.close();
  }
}

async function publish(page, job, report = () => {}) {
  const fail = (message, reauth = false) => ({state: 'failed', url: '', message, reauth});
  if (job.platform !== 'pixnet' || job.manual || job.operation !== 'create' || job.update || job.target || job.target_url)
    return fail('痞客邦背景發文僅限已驗證帳號新增文章。');
  if (!job.identity || profile(job.identity, 'pixnet') !== job.identity || await identify(page, job) !== job.identity)
    return fail('無法核對痞客邦帳號，請重新登入。', true);
  if (!job.headline?.trim() || !job.content?.trim()) return fail('請填寫標題與內文。');
  if (Array.from(job.headline).length > 128) return fail('痞客邦文章標題不可超過 128 字。');
  const context = page.context();
  const old = new Set(context.pages().filter(tab => tab !== page));
  let attempted = false;
  try {
    if (!await newPixnetPost(page)) return fail('找不到痞客邦新增文章的編輯器，未送出。');
    if (!await fillPixnet(page, job, report, () => { attempted = true; }))
      return fail('無法核對痞客邦帳號、空白編輯器、文章內容或公開權限，未送出。');
    report('正在核對痞客邦公開文章與帳號。');
  } catch {
    if (!attempted) return fail('痞客邦編輯作業中斷，未送出。');
    report('正在核對痞客邦發布結果，勿重複發送。');
  }
  // Check the redirect only. A missing permalink does not authorize a second click.
  for (let i = 0; i < 30; i++) {
    const tabs = context.pages().filter(tab => !old.has(tab) && !tab.isClosed());
    if (!tabs.length) break;
    const urls = new Set(tabs.map(tab => permalink(tab.url(), job)).filter(Boolean));
    if (urls.size > 1) break;
    if (urls.size === 1) {
      const [url] = urls;
      const verified = await verify(context.browser(), job, url).catch(() => false);
      if (verified) return {state: 'published', url:verified, message: '已核對公開文章、帳號與內容。'};
      break;
    }
    await delay(400);
  }
  return pending();
}

module.exports = {openLogin, identify, publish, profile, permalink};
