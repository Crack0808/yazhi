'use strict';

// Only the selected Page's own management view and public text composer.
// A profile URL, an Edit Profile button or a feed byline alone is insufficient.
const home = 'https://www.facebook.com/';
const ui = {timeout:3500};
const nav = {waitUntil:'domcontentloaded', timeout:15000};
const failed = (message, reauth=false) => ({state:'failed', url:'', message, reauth});
const pending = () => ({state:'pending', url:'', message:'尚未核對到這篇公開貼文的作者及全文，請勿重複送出。'});
const normalize = value => value.replace(/\r\n?/g, '\n');
const manager = /^(?:Manage Page|管理粉絲專頁|管理公共主页)$/i;
const composer = /^(?:Create (?:a )?post|建立貼文|發佈貼文|创建帖子|发帖)$/i;
const audience = /^(?:(?:Post audience|貼文受眾|帖子受众)\s*[:：]\s*)?(?:Public|公開|公开)$/i;
const profile = /^(?:Your profile|View your profile|Your Page|(?:我的|你的|您的)?(?:個人檔案|粉絲專頁|个人主页|公共主页))$/i;
const visible = locator => locator.filter({visible:true});
const one = async locator => await visible(locator).count() === 1;

function official(value) {
  if (typeof value !== 'string' || /[\\\s]|(?:^|\/)(?:\.|%2e){1,2}(?:[/?#]|$)/i.test(value)) return null;
  if (/^\/(?!\/)/.test(value)) value = home.slice(0,-1) + value;
  if (!value.startsWith(home)) return null;
  return new URL(value);
}

function owner(value) {
  const url = official(value);
  if (!url) return '';
  const name = url.pathname.slice(1).replace(/\/$/, '');
  if (name === 'profile.php') {
    const ids = url.searchParams.getAll('id');
    return ids.length === 1 && /^[1-9]\d*$/.test(ids[0]) ? home + name + '?id=' + ids[0] : '';
  }
  if (/^(?:pages|profile|settings|login|me|groups|home|feed|friends|marketplace|create|watch|reels?|search|stories|notifications|messages|logout|checkpoint)$|\.php$|\.\./i.test(name)) return '';
  return /^[a-z0-9.]+$/i.test(name) ? home + name : '';
}

function permalink(value, identity) {
  const url = official(value);
  if (!url) return '';
  const path = url.pathname.replace(/\/$/, '');
  const post = path.match(/^\/([a-z0-9.]+)\/posts\/([\w-]+)$/i);
  if (post && home + post[1] === identity) return identity + '/posts/' + post[2];
  const ids = url.searchParams.getAll('id'), stories = url.searchParams.getAll('story_fbid');
  if (/^\/(?:story|permalink)\.php$/.test(path) && ids.length === 1 && stories.length === 1 &&
      home + 'profile.php?id=' + ids[0] === identity && /^[a-z0-9]+$/i.test(stories[0]))
    return home.slice(0,-1) + path + '?story_fbid=' + stories[0] + '&id=' + ids[0];
  return '';
}

async function blocked(page) {
  return await visible(page.locator('iframe[src*="captcha" i],input[type=password],input[autocomplete=one-time-code],' +
    '[role=alertdialog]')).count() || await page.getByRole('heading', {
    name:/^(?:Security check|Confirm your identity|Log in|安全檢查|確認你的身分|登入|安全检查|登录)$/i
  }).count();
}

async function pageName(page, identity) {
  if (!identity || owner(page.url()) !== identity || await blocked(page)) return '';
  // An authenticated navigation shortcut must agree with the management
  // panel. Never take an author link from a post as the signed-in account.
  const shortcuts = page.locator('header,nav,[role=banner],[role=navigation],[role=menu]')
    .getByRole('link', {name:profile, includeHidden:true});
  const urls = await visible(shortcuts).evaluateAll(links => links.filter(a =>
    !a.closest('main,[role=main],article,[role=article],[role=feed],[role=dialog]')).map(a => a.getAttribute('href')));
  if (!urls.length || urls.some(url => owner(url) !== identity)) return '';
  const panel = visible(page.getByRole('navigation', {name:manager, includeHidden:true})
    .or(page.locator('aside,[role=complementary],nav,[role=navigation]').filter({
      has:page.getByRole('heading', {name:manager, includeHidden:true})
    })));
  if (!await one(panel)) return '';
  const settings = {name:/^(?:Page settings|Edit Page|Meta Business Suite|粉絲專頁設定|編輯粉絲專頁|公共主页设置|编辑公共主页)$/i, includeHidden:true};
  if (!await visible(panel.getByRole('link', settings).or(panel.getByRole('button', settings))).count()) return '';
  if (await visible(panel.getByRole('button', {name:/^(?:Switch|切換|切换)/i, includeHidden:true})).count()) return '';
  const title = visible(page.locator('main,[role=main]').getByRole('heading', {level:1, includeHidden:true}));
  return await one(title) && owner(page.url()) === identity ? (await title.innerText(ui)).trim() : '';
}

async function identify(page, job) {
  if (job.platform !== 'facebook' || job.manual) return '';
  try {
    if (job.action === 'publish' && page.url() === home && job.identity && owner(job.identity) === job.identity &&
        !await blocked(page)) await page.goto(job.identity, nav);
    const identity = owner(page.url());
    return await pageName(page, identity) ? identity : '';
  } catch { return ''; }
}

function notices(page) {
  return visible(page.locator('[role=status],[role=alert]').filter({
    hasText:/^(?:Your post (?:has been|was) published|Post published|已發[布佈]貼文|貼文已發[布佈]|帖子已发布)/i
  }));
}

async function author(scope, identity, name) {
  const link = visible(scope.getByRole('link', {name, exact:true}));
  return await one(link) && owner(await link.getAttribute('href', ui)) === identity;
}

async function ready(page, dialog, field, identity, name, text) {
  if (!await one(page.getByRole('dialog')) || !await one(dialog) || !await one(field) ||
      await pageName(page, identity) !== name || !await author(dialog, identity, name) ||
      !await one(dialog.getByRole('button', {name:audience})) || await notices(page).count()) return false;
  if (await dialog.locator('[aria-checked=true],input:checked,[aria-pressed=true],input[type=file]:valid[required]').count() ||
      await dialog.getByText(/^(?:Also (?:share|post) to|Schedule post|Crosspost|同步發佈|同時發佈|排定貼文|同时发布|定时发布)/i).count())
    return false;
  // Chromium renders an empty editable line as a block with a placeholder
  // BR. innerText counts the placeholder as a second line break.
  const value = await field.evaluate(el => {
    const lines = [...el.childNodes];
    if (!lines.length || !lines.every((node, index) =>
      (!index && node.nodeType === 3) || ['DIV','P'].includes(node.tagName))) return el.innerText;
    return lines.map(node => node.nodeType === 3 ? node.textContent :
      node.childNodes.length === 1 && node.firstChild.tagName === 'BR' ? '' : node.innerText).join('\n');
  }, null, ui);
  return normalize(value) === text && owner(page.url()) === identity;
}

// A success message alone is not proof. Read only the matching permalink in
// an isolated, signed-out context and require the public article to match.
async function verify(browser, url, identity, name, text) {
  const reader = await browser.newContext({serviceWorkers:'block'});
  try {
    const page = await reader.newPage();
    const response = await page.goto(url, nav);
    if (!response?.ok() || permalink(page.url(), identity) !== url || await blocked(page)) return false;
    const article = visible(page.getByRole('article')).first();
    const message = visible(article.locator('[data-ad-preview=message],[data-ad-comet-preview=message]'));
    await message.waitFor(ui);
    return await author(article, identity, name) && await one(article.getByLabel(audience)) &&
      normalize(await message.innerText(ui)) === text && permalink(page.url(), identity) === url;
  } finally { await reader.close(); }
}

async function publish(page, job, report=()=>{}) {
  if (job.platform !== 'facebook' || job.manual || !job.identity || owner(job.identity) !== job.identity ||
      job.action !== 'publish' || job.operation !== 'create' || job.update || job.target || job.target_url || job.video_path || job.media_url || job.image_path)
    return failed('僅限本人管理的 Facebook 粉絲專頁發布公開文字貼文。');
  if (![job.headline, job.content].every(s => typeof s === 'string' && s.trim() && !s.includes('\0')) ||
      /[\r\n]/.test(job.headline)) return failed('請填寫單行標題與貼文內容。');
  const identity = job.identity, text = job.headline + '\n\n' + normalize(job.content);
  let attempted = false;
  try {
    if (await identify(page, job) !== identity) return failed('無法核對粉絲專頁管理身分，請切換到綁定的專頁。', true);
    const name = await pageName(page, identity);
    const open = visible(page.getByRole('main').getByRole('button', {name:composer}));
    if (!name || !await one(open) || await page.getByRole('dialog').count() ||
        await open.evaluate(el => !!el.closest('article,[role=article],[role=feed]'), null, ui))
      return failed('找不到唯一的專頁貼文入口，未送出。');
    await open.click(ui);
    const dialog = visible(page.getByRole('dialog', {name:composer}));
    const field = visible(dialog.locator('[role=textbox][contenteditable=true]'));
    await field.waitFor(ui);
    if (!await ready(page, dialog, field, identity, name, '')) return failed('無法確認空白編輯器、發布身分或公開受眾，未送出。');
    report('正在核對 Facebook 專頁、公開受眾與貼文全文。');
    await field.fill(text, ui);
    const submit = visible(dialog.getByRole('button', {name:/^(?:Post|發佈|發布|发布)$/i}));
    if (!await one(submit) || !await submit.isEnabled(ui) || !await ready(page, dialog, field, identity, name, text))
      return failed('專頁、受眾或內容有變更，未送出。');
    attempted = true;
    await submit.click(ui);
    const notice = notices(page);
    await notice.waitFor({timeout:9000});
    const link = visible(notice.getByRole('link', {name:/^(?:View post|查看貼文|查看帖子)$/i}));
    if (!await one(notice) || !await one(link) || await blocked(page) || owner(page.url()) !== identity) return pending();
    const url = permalink(await link.getAttribute('href',ui), identity);
    if (!url || !await verify(page.context().browser(), url, identity, name, text)) return pending();
    return {state:'published', url, message:'已核對公開 Facebook 貼文、專頁與全文。'};
  } catch {
    return attempted ? pending() : failed('無法核對專頁或編輯器，未送出。');
  }
}

module.exports = {identify, publish};

