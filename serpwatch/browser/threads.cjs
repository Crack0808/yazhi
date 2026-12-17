'use strict';

const social = require('./social.cjs');
const home = 'https://www.threads.com/';
const ui = {timeout:3500};
const failed = (message, reauth=false) => ({state:'failed', url:'', message, reauth});
const pending = () => ({state:'pending', url:'', message:'尚未核對公開串文與全文，請勿重複送出。'});
const allowed = job => job.platform === 'threads' && !job.manual;
const clean = value => value.replace(/\r\n?/g, '\n');
const visible = locator => locator.filter({visible:true});
const one = async locator => await visible(locator).count() === 1;
const compose = /^(?:Create(?: (?:a )?(?:new )?(?:thread|post))?|New thread|建立(?:新?串文|貼文)?|新串文|新增串文|创建(?:新?串文|帖子)?|新建串文)$/i;
const audience = /^(?:Public(?: profile| post)?|公開(?:個人檔案|串文|貼文)?|公开(?:个人主页|串文|帖子)?)$/i;
const danger = /^(?:Reply(?:ing)?(?: to .*)?|Quote|Drafts?|Private(?: profile)?|Followers only|Close friends|Scheduled|Also (?:share|post) to .+|回覆.*|回[复応].*|引用.*|草稿|不公開|僅限粉絲|仅限粉丝|私人(?:個人檔案|账号)?|已排[程定]|同[時时]發佈.*)$/i;

async function blocked(page) {
  return await visible(page.locator('iframe[src*="captcha" i],iframe[title*="captcha" i],[role=alertdialog],' +
    'input[type=password],input[autocomplete=one-time-code]')).count() || await page.getByRole('heading', {
    name:/^(?:Log in|Security check|Confirm your identity|Verify your account|安全檢查|確認你的身分|驗證帳號|登入|安全检查|登录)$/i
  }).count();
}

async function identify(page, job) {
  if (!allowed(job)) return '';
  try {
    if (!page.url().startsWith(home) || await blocked(page)) return '';
    return await social.identify(page, job);
  } catch { return ''; }
}

function permalink(raw, owner) {
  if (typeof raw !== 'string') return '';
  const href = /^\/(?!\/)/.test(raw) ? home.slice(0,-1) + raw : raw;
  const base = owner + '/post/';
  return href.startsWith(base) && /^[\w-]+\/?$/.test(href.slice(base.length)) ? href.replace(/\/$/, '') : '';
}

function notices(page) {
  return visible(page.locator('[role=status],[role=alert],[aria-live=polite]').filter({
    hasText:/^(?:Posted|Thread posted|Post published|Your thread was posted|已發[布佈](?:串文|貼文)?|串文已發[布佈]|已发布(?:串文|帖子)?|帖子已发布)/i
  }));
}

async function value(field) {
  return clean(await field.evaluate(el => {
    if (el.tagName === 'TEXTAREA') return el.value;
    const nodes = [...el.childNodes];
    // A blank line between two blocks may be represented by a single BR.
    if (!nodes.length || !nodes.every((n,i) => (!i && n.nodeType === 3) || ['DIV','P'].includes(n.tagName)))
      return el.innerText;
    return nodes.map(n => n.nodeType === 3 ? n.textContent :
      n.childNodes.length === 1 && n.firstChild.tagName === 'BR' ? '' : n.innerText).join('\n');
  }, null, ui));
}

async function ready(page, job, dialog, field, start, owner, text) {
  if (!allowed(job) || job.identity !== owner || page.url() !== start || await identify(page, job) !== owner ||
      !await one(page.getByRole('dialog')) || !await one(dialog) || !await one(field) ||
      !await one(dialog.getByRole('textbox')) || !await field.isEditable(ui) || await notices(page).count()) return false;
  const handle = owner.slice(home.length);
  const author = visible(dialog.getByText(handle, {exact:true}).or(dialog.getByText(handle.slice(1), {exact:true})));
  if (!await one(author) || !await author.evaluate((el, identity) => {
    const link = el.closest('a');
    return !el.closest('[contenteditable],textarea,article,[role=article]') &&
      (!link || link.href.replace(/\/$/, '') === identity);
  }, owner, ui)) return false;
  // Reply controls do not prove that the account/post is public.
  const marker = visible(dialog.getByText(audience).or(dialog.getByLabel(audience)));
  if (!await one(marker) || await marker.evaluate(el => !!el.closest(
    '[contenteditable],textarea,[role=option],[role=menuitem],[aria-checked=false],[aria-selected=false],label:has(input:not(:checked))'
  ), null, ui) ||
      await dialog.getByText(danger).count() || await dialog.getByLabel(danger).count() ||
      await visible(dialog.locator('article,[role=article],video,canvas,figure,iframe,input:checked,' +
        '[aria-checked=true],[aria-pressed=true],[role=listbox],img:not([alt*="profile" i],[alt*="大頭貼"],[alt*="头像"])')).count() ||
      await field.locator('img,video,[contenteditable=false]').count()) return false;
  return await value(field) === text && page.url() === start && allowed(job);
}

async function receipt(page, owner) {
  const toast = notices(page);
  const result = () => permalink(page.url(), owner);
  await Promise.any([toast.waitFor({timeout:10000}),
    page.waitForURL(url => !!permalink(url.href, owner), {timeout:10000})]);
  if (await blocked(page) || ![home,owner].includes(page.url()) && !result()) return '';
  const redirect = result();
  if (!await toast.count()) return redirect;
  const link = visible(toast.getByRole('link', {name:/^(?:View(?: (?:thread|post))?|查看(?:串文|貼文|帖子)?)$/i}));
  if (!await one(toast) || !await one(link)) return '';
  const target = permalink(await link.getAttribute('href',ui), owner);
  return !redirect || redirect === target ? target : '';
}

// Only load the new permalink from this submission. No timeline or profile search.
async function verify(browser, url, owner, text) {
  const reader = await browser.newContext({serviceWorkers:'block'});
  try {
    const page = await reader.newPage();
    const response = await page.goto(url, {waitUntil:'domcontentloaded', timeout:15000});
    if (!response?.ok() || permalink(page.url(), owner) !== url || await blocked(page)) return false;
    const article = visible(page.getByRole('article')).first();
    await article.waitFor(ui);
    const author = visible(article.locator('a[href]').filter({hasText:owner.slice(home.length+1)}));
    if (!await one(author) || !await author.evaluate((a, identity) =>
      a.href.replace(/\/$/, '') === identity && a.innerText.trim().replace(/^@/, '') === identity.split('@').pop(),
    owner, ui)) return false;
    const body = visible(article.getByText(text, {exact:true}));
    return await one(body) && clean(await body.innerText(ui)) === text && permalink(page.url(), owner) === url;
  } finally { await reader.close(); }
}

async function publish(page, job, report=()=>{}) {
  const owner = job.identity;
  if (!allowed(job) || !/^https:\/\/www\.threads\.com\/@[\w.]{1,30}$/.test(owner) || owner.includes('..') ||
      job.action !== 'publish' || job.operation !== 'create' || job.update || job.target || job.target_url || job.reply_to ||
      job.media_url || job.video_path || job.image_path)
    return failed('Threads 僅支援使用已驗證帳號發布單篇公開文字串文。');
  if (![job.headline, job.content].every(s => typeof s === 'string' && s.trim() && !s.includes('\0')) ||
      /[\r\n]/.test(job.headline)) return failed('請填寫單行標題與正文。');
  const text = job.headline + '\n\n' + clean(job.content);
  if (Array.from(text).length > 500) return failed('標題、空行與正文合計不可超過 500 字。');
  let attempted = false;
  try {
    const start = page.url();
    if (![home,owner].includes(start) || await identify(page, job) !== owner)
      return failed('無法核對 Threads 登入身分，請重新登入。', true);
    const open = visible(page.getByRole('button', {name:compose}));
    if (!await one(open) || await page.getByRole('dialog').count() || await notices(page).count() ||
        await open.evaluate(el => !!el.closest('article,[role=article],[role=feed],form,a'), null, ui))
      return failed('找不到唯一的新串文入口，未送出。');
    await open.click(ui);
    const dialog = visible(page.getByRole('dialog', {name:compose}).or(
      page.getByRole('dialog').filter({has:page.getByRole('heading', {name:compose})})));
    const field = visible(dialog.locator('[role=textbox][contenteditable=true],textarea'));
    await field.waitFor(ui);
    if (!await ready(page, job, dialog, field, start, owner, ''))
      return failed('無法確認空白新串文、發文帳號與公開範圍，未送出。');
    report('正在核對 Threads 帳號與單篇串文內容。');
    await field.fill(text, ui);
    const post = visible(dialog.getByRole('button', {name:/^(?:Post|發佈|發布|发布)$/i}));
    if (!await one(post) || !await post.isEnabled(ui) ||
        await post.evaluate(el => !!el.closest('a,form,[formaction],[contenteditable]'), null, ui) ||
        !await ready(page, job, dialog, field, start, owner, text) ||
        !allowed(job)) return failed('串文內容、公開範圍或帳號已變更，未送出。');
    attempted = true;
    await post.click(ui).catch(() => {});
    report('正在核對 Threads 公開串文與全文。');
    const url = await receipt(page, owner);
    if (url && await verify(page.context().browser(), url, owner, text))
      return {state:'published', url, message:'已核對公開串文、作者與全文。'};
  } catch {
    if (!attempted) return failed('無法確認 Threads 編輯器或驗證狀態，未送出。');
  }
  return pending();
}

module.exports = {identify, publish};
