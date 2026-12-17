'use strict';

// Community text posts only. Uploads, scheduling and channel switching are
// deliberately outside this adapter. All actions use visible YouTube controls.
const managed = require('./managed.cjs');
const home = 'https://www.youtube.com/';
const ui = {timeout:3500};
const failed = (message, reauth=false) => ({state:'failed', url:'', message, reauth});
const pending = () => ({state:'pending', url:'', message:'尚未確認 YouTube 公開貼文與全文，請勿再次送出。'});
const visible = locator => locator.filter({visible:true});
const normalize = text => text.replace(/\r\n?/g, '\n');
const allowed = job => job.platform === 'youtube' && job.permitted === true;
const header = page => page.locator('ytd-masthead,header,[role=banner]');
const menu = page => visible(page.locator('ytd-active-account-header-renderer'));
const title = /^(?:Create (?:a )?post|建立貼文|建立社群貼文|發佈貼文|创建帖子|发布帖子|发帖)$/i;
const audience = /^(?:(?:Visibility|Audience|瀏覽權限|公開範圍|受眾|可见性|受众)\s*[:：]\s*)?(?:Public|公開|公开)$/i;
const postButton = /^(?:Post|發佈|發布|張貼|发布|发帖)$/i;

function official(value) {
  if (typeof value !== 'string' || /[\\\s]|(?:^|\/)(?:\.|%2e){1,2}(?:[/?#]|$)/i.test(value)) return '';
  if (/^\/(?!\/)/.test(value)) value = home.slice(0,-1) + value;
  if (!value.startsWith(home)) return '';
  return home.slice(0,-1) + new URL(value).pathname.replace(/\/$/, '');
}

function receipt(value) {
  const path = official(value);
  return /^https:\/\/www\.youtube\.com\/post\/[\w-]+$/.test(path) ? path : '';
}

async function blocked(page) {
  return await visible(page.locator('input[type=password],input[autocomplete=one-time-code],iframe[src*="captcha" i],' +
    '[role=alertdialog],[role=dialog]')).count() || await page.getByRole('heading', {
    name:/^(?:Verify (?:it’s|it's) you|Sign in|確認你的身分|確認您的身分|验证您的身份|登录|登入)$/i
  }).count();
}

async function active(page, job) {
  const start = page.url();
  if (!official(start) || await blocked(page)) return '';
  if (!await menu(page).count() && job.action === 'publish') {
    const avatar = visible(header(page).locator('button#avatar-btn').or(header(page).getByRole('button', {
      name:/^(?:Account menu|Account|Avatar image|帳戶選單|帳戶|個人資料相片|账号菜单|帐号菜单|账号|头像)$/i
    })));
    if (await avatar.count() !== 1) return '';
    await avatar.click(ui);
    await menu(page).waitFor(ui);
  }
  if (await menu(page).count() !== 1) return '';
  const id = await managed.identify(page, job);
  return start === page.url() && !await blocked(page) ? id : '';
}

async function identify(page, job) {
  if (!allowed(job) || page.url() !== home) return '';
  try { return await active(page, job); } catch { return ''; }
}

async function closeMenu(page) {
  await page.keyboard.press('Escape');
  await menu(page).waitFor({...ui, state:'hidden'});
}

async function create(page) {
  const button = visible(header(page).getByRole('button', {name:/^(?:Create|建立|創建|创建|制作)$/i}));
  if (page.url() !== home || await blocked(page) || await button.count() !== 1) return false;
  await button.click(ui);
  const choices = page.locator('ytd-menu-popup-renderer,ytd-multi-page-menu-renderer,[role=menu]');
  const action = visible(choices.getByRole('menuitem', {name:title})
    .or(choices.getByRole('link', {name:title})).or(choices.getByRole('button', {name:title})));
  await action.waitFor(ui);
  if (page.url() !== home || await blocked(page) || !await action.isEnabled(ui)) return false;
  await action.click(ui);
  return true;
}

function notices(page) {
  return visible(page.locator('yt-notification-action-renderer,[role=status],[role=alert]').filter({
    hasText:/^\s*(?:Post (?:published|created)|Your post (?:was|has been) published|已(?:發佈|發布|建立)貼文|貼文已(?:發佈|發布|建立)|帖子已(?:发布|创建)|已发布帖子)/i
  }));
}

async function value(field) {
  const text = await field.evaluate(el => {
    if (el.tagName === 'TEXTAREA') return el.value;
    if (el.childNodes.length === 1 && el.firstChild.tagName === 'BR') return '';
    // Chromium uses a BR placeholder for a blank editable paragraph.
    const lines = [...el.childNodes];
    if (!lines.length || !lines.every((n, i) => (!i && n.nodeType === 3) ||
        ['DIV','P'].includes(n.tagName))) return el.innerText;
    return lines.map(n => n.nodeType === 3 ? n.textContent :
      n.childNodes.length === 1 && n.firstChild.tagName === 'BR' ? '' : n.innerText).join('\n');
  }, null, ui);
  return normalize(text);
}

async function ready(page, job, editor, field, expected) {
  const channel = () => [job.identity + '/posts', job.identity + '/community'].includes(official(page.url()));
  if (!channel() || await blocked(page) || await editor.count() !== 1 || await field.count() !== 1 ||
      !await field.isEditable(ui) || await notices(page).count()) return false;
  // Reopen the active channel menu to catch an account change while writing.
  if (await active(page, job) !== job.identity) return false;
  await closeMenu(page);
  const publicControl = visible(editor.getByRole('button', {name:audience})
    .or(editor.getByRole('combobox', {name:audience})).or(editor.getByRole('option', {name:audience, selected:true})));
  if (await publicControl.count() !== 1 || await visible(editor.locator('video,[aria-checked=true],input:checked,' +
      '[aria-pressed=true],ytd-backstage-image-renderer,ytd-backstage-poll-renderer,ytd-backstage-video-renderer')).count())
    return false;
  const authors = await visible(editor.locator('a#author-text[href],a#author-thumbnail[href]'))
    .evaluateAll(links => links.map(link => link.getAttribute('href')));
  if (authors.some(url => official(url) !== job.identity)) return false;
  return await value(field) === expected && !await blocked(page) && channel();
}

// Follow only the link in this submission's success notice. A feed item or a
// success toast without a verifiable public post is not a publication receipt.
async function verify(browser, url, identity, text) {
  const context = await browser.newContext({serviceWorkers:'block'});
  try {
    const page = await context.newPage();
    const response = await page.goto(url, {waitUntil:'domcontentloaded', timeout:15000});
    if (!response?.ok() || receipt(page.url()) !== url || await blocked(page)) return false;
    const post = visible(page.locator('ytd-backstage-post-renderer,ytd-post-renderer'));
    const body = visible(post.locator('#content-text'));
    await body.waitFor(ui);
    if (await post.count() !== 1) return false;
    const author = visible(post.locator('a#author-text[href],#author-text a[href],a#author-thumbnail[href]'));
    const links = await author.evaluateAll(nodes => nodes.map(node => node.getAttribute('href')));
    return links.length > 0 && links.every(href => official(href) === identity) &&
      normalize(await body.innerText(ui)) === text && !await blocked(page) && receipt(page.url()) === url;
  } finally { await context.close(); }
}

async function publish(page, job, report=()=>{}) {
  if (!allowed(job) || job.action !== 'publish' || !job.identity || job.manual || job.update || job.target ||
      job.target_url || job.operation !== 'create' || job.media_url || job.video_path || job.image_path)
    return failed('僅限已取得 YouTube 事先書面許可的頻道建立公開文字貼文。');
  if (![job.headline, job.content].every(s => typeof s === 'string' && s.trim() && !s.includes('\0')) ||
      /[\r\n]/.test(job.headline)) return failed('請填寫單行標題與貼文內容。');
  const text = job.headline + '\n\n' + normalize(job.content);
  let attempted = false;
  try {
    if (await identify(page, job) !== job.identity) return failed('無法核對已綁定的 YouTube 頻道，請重新登入。', true);
    await closeMenu(page);
    if (!await create(page)) return failed('找不到建立貼文的選項，請確認頻道發文權限。');
    const editor = visible(page.locator('ytd-backstage-post-creation-renderer,ytd-backstage-post-creation-box-renderer'))
      .filter({hasNot:page.locator('ytd-backstage-post-creation-box-renderer')});
    const field = visible(editor.locator('textarea,[contenteditable=true][role=textbox],#contenteditable-root[contenteditable=true]'));
    await field.waitFor(ui);
    if (!await ready(page, job, editor, field, '')) return failed('無法確認本人頻道、公開受眾或空白貼文，未送出。');
    report('正在核對 YouTube 頻道、公開受眾與貼文全文。');
    await field.fill(text, ui);
    const submit = visible(editor.getByRole('button', {name:postButton}));
    if (!await ready(page, job, editor, field, text) || await submit.count() !== 1 ||
        !await submit.isEnabled(ui) || await notices(page).count()) return failed('頻道、受眾或內容未通過核對，未送出。');
    attempted = true;
    await submit.click(ui);
    const notice = notices(page);
    await notice.waitFor({timeout:9000});
    const link = visible(notice.getByRole('link', {
      name:/^(?:View(?: post)?|查看(?:貼文|帖子)?|檢視(?:貼文)?)$/i
    }));
    if (!official(page.url()) || await blocked(page) || await link.count() !== 1) return pending();
    const url = receipt(await link.getAttribute('href',ui));
    if (!url || !await verify(page.context().browser(), url, job.identity, text)) return pending();
    return {state:'published', url, message:'已核對 YouTube 公開社群貼文、頻道及全文。'};
  } catch {
    return attempted ? pending() : failed('未能核對 YouTube 發文介面或頻道，未送出。');
  }
}

module.exports = {identify, publish};

