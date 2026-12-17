'use strict';

const path = require('node:path');
const fs = require('node:fs/promises');
const social = require('./social.cjs');

const ui = {timeout: 3500};
const origin = 'https://www.instagram.com';
const home = origin + '/';
const failed = (message, reauth = false) => ({state:'failed', url:'', message, reauth});
const pending = () => ({state:'pending', url:'', message:'已嘗試分享，尚未確認 Instagram 公開貼文與內容，請勿重送。'});
const normalize = text => text.replace(/\r\n?/g, '\n');
const allowed = job => job?.platform === 'instagram' && !job.manual;
const captionName = /^(?:write a caption|新增說明文字|撰寫說明文字|撰寫說明|寫下說明文字|写下说明文字|添加说明文字|填写说明文字)[.…。\s]*$/i;
const nextName = /^(?:next|下一步)$/i;
const shareName = /^(?:share|分享)$/i;
const createName = /^(?:create|new post(?: create)?|建立|新增貼文(?: 建立)?|建立貼文|创建|新帖子|发布新帖)$/i;
const title = /^(?:create new post|建立新貼文|新增貼文|创建新帖子|新建帖子)$/i;

async function unique(locator) {
  const visible = locator.filter({visible:true});
  return await visible.count() === 1 ? visible : null;
}

async function identify(page, job) {
  if (!allowed(job)) return '';
  return social.identify(page, job);
}

async function ready(page) {
  const url = page.url();
  if (url !== home && url !== origin + '/create/select/' && url !== origin + '/create/details/' &&
      url !== origin + '/create/crop/' && url !== origin + '/create/style/') return false;
  return !await page.locator('iframe[src*="captcha" i],input[autocomplete="one-time-code"],input[type="password"]')
    .filter({visible:true}).count() &&
    !await page.getByText(/^(?:confirm it.s you|security check|驗證你的身分|確認你的身分|安全檢查|安全检查)$/i)
      .filter({visible:true}).count();
}

async function dialog(page, name) {
  const dialogs = page.getByRole('dialog');
  await dialogs.getByText(name).first().waitFor(ui);
  const only = await unique(dialogs);
  return only && await ready(page) && await unique(only.getByText(name)) ? only : null;
}

async function openEditor(page, job) {
  // Restrict the entry point to navigation. Never click buttons on feed posts.
  const entry = await unique(page.getByRole('button', {name:createName}).or(page.getByRole('link', {name:createName})));
  if (!entry || !await ready(page) || !await entry.evaluate(el =>
    !el.closest('article,main,[role=article],[role=feed],[contenteditable=true]') &&
    !!(el.closest('nav,header,[role=navigation],[role=banner]') ||
      el.querySelector('svg[aria-label="New post"],svg[aria-label="新增貼文"],svg[aria-label="建立"]')), null, ui))
    return false;
  await entry.click(ui);
  const menu = page.locator('nav,[role=navigation],[role=menu],[role=menubar]');
  const post = menu.getByRole('menuitem', {name:/^(?:post|貼文|帖子)$/i})
    .or(menu.getByRole('link', {name:/^(?:post|貼文|帖子)$/i}))
    .or(menu.getByRole('button', {name:/^(?:post|貼文|帖子)$/i}));
  await page.getByRole('dialog').or(post).first().waitFor(ui);
  if (!await page.getByRole('dialog').count()) {
    const select = await unique(post);
    if (!select || !await ready(page)) return false;
    await select.click(ui);
  }
  const composer = await dialog(page, title);
  if (!composer || await composer.locator('canvas,video').filter({visible:true}).count()) return false;
  const pick = await unique(composer.getByRole('button', {
    name:/^(?:select from computer|從電腦中?選擇|從電腦選取|从电脑中?选择)$/i
  }));
  if (!pick || !await ready(page)) return false;
  const current = await identify(page, job);
  if (current && current !== job.identity) return false;
  const [chooser] = await Promise.all([page.waitForEvent('filechooser', ui), pick.click(ui)]);
  if (!await ready(page)) return false;
  await chooser.setFiles(job.image_path, ui);
  // The crop and edit steps must be distinct. Never repeat Next blindly.
  for (const stage of [/^(?:crop|裁切|裁剪)$/i, /^(?:edit|編輯|编辑)$/i]) {
    const step = await dialog(page, stage);
    const next = step && await unique(step.getByRole('button', {name:nextName}));
    if (!next || !await ready(page)) return false;
    await next.click(ui);
  }
  return true;
}

async function audience(composer) {
  // A public default cannot be inferred from an absent private indicator.
  const publicOnly = /^(?:(?:audience|who can see your post|分享對象|受眾|分享对象|受众)[:：]?\s*)?(?:public|everyone|所有人|所有用戶|公開|公开)$/i;
  const visible = await unique(composer.getByText(publicOnly).or(composer.getByRole('button', {name:publicOnly})));
  if (!visible || await composer.getByText(/^(?:close friends|private|摯友|密友|僅限好友|私人|不公開|私密)$/i).count())
    return false;
  const only = /^(?:only (?:on )?instagram|instagram only|僅(?:在|分享到)?\s*instagram(?:\s*分享)?|仅(?:在|分享到)?\s*instagram(?:\s*分享)?)$/i;
  const switches = composer.getByRole('switch').or(composer.getByRole('checkbox')).filter({visible:true});
  const states = await switches.evaluateAll(nodes => nodes.map(el => ({
    off: el.matches('input[type=checkbox]') ? !el.checked : el.getAttribute('aria-checked') === 'false',
    label: el.getAttribute('aria-label') || el.closest('label')?.innerText || el.parentElement?.innerText || ''
  })));
  if (states.some(item => !item.off)) return false;
  // A collapsed cross-posting panel or a destination without a matching off
  // switch leaves the other destination's state unknown.
  const targets = composer.getByText(/^(?:(?:also )?share to |同時分享到|分享到)?(?:facebook|threads)$/i)
    .filter({visible:true});
  const names = (await targets.allInnerTexts()).map(text => text.match(/facebook|threads/i)[0].toLowerCase());
  if (!names.length) return Boolean(await unique(composer.getByText(only))) ||
    states.some(item => /facebook|threads/i.test(item.label));
  return names.every(name => states.some(item => item.label.toLowerCase().includes(name)));
}

async function finalCheck(page, composer, field, job, caption) {
  const name = job.identity.slice(home.length);
  const owner = await unique(composer.getByText(name, {exact:true}));
  if (!owner || await owner.evaluate(el => Boolean(el.closest('[contenteditable],textarea')))) return false;
  const bound = await identify(page, job);
  if (bound && bound !== job.identity) return false;
  const preview = await unique(composer.locator('canvas,img:not([alt*="profile" i]):not([alt*="大頭貼"]):not([alt*="头像"])')
    .filter({visible:true}));
  if (!preview || !await audience(composer) || !await ready(page)) return false;
  const text = await field.evaluate(el => {
    if (el.tagName === 'TEXTAREA') return el.value;
    if (!el.isContentEditable || el.querySelector('img,video,[contenteditable=false]')) return null;
    // An empty contenteditable may render a placeholder line break.
    if (!el.textContent && el.querySelectorAll('br').length === 1) return '';
    // Chromium represents a blank line as <div><br></div>. Reading the full
    // innerText double-counts that break. Compare the visible lines instead.
    const lines = [...el.childNodes];
    if (lines.length > 1 && lines.every((line, index) =>
      (index === 0 && line.nodeType === Node.TEXT_NODE) ||
      (line.nodeName === 'DIV' && line.getClientRects().length && !line.querySelector('div,p')))) {
      return lines.map(line => line.nodeType === Node.TEXT_NODE ? line.textContent :
        line.innerHTML === '<br>' ? '' : line.innerText).join('\n');
    }
    return el.innerText;
  }, null, ui);
  if (text === null) return false;
  return normalize(text) === caption && await page.getByRole('dialog').count() === 1;
}

async function verify(page, job, caption) {
  const confirmation = page.getByRole('dialog').filter({hasText:/your post has been shared|已分享你的貼文|你的貼文已分享|帖子已分享|已分享你的帖子/i});
  const link = confirmation.locator('a[href^="/p/"],a[href^="https://www.instagram.com/p/"]');
  const valid = /^https:\/\/www\.instagram\.com\/p\/[\w-]+\/?$/;
  await Promise.race([page.waitForURL(valid, {timeout:15000}), confirmation.waitFor({timeout:15000})]);
  let url = page.url();
  if (!valid.test(url)) {
    const one = await unique(link);
    if (!one) return '';
    url = await one.evaluate(a => a.href, null, ui);
  }
  if (!valid.test(url)) return '';
  const canonical = url.replace(/\/?$/, '/');
  // Verify the single receipt without the account's login. Never search the
  // timeline, read other posts or infer success from the success toast.
  const reader = await page.context().browser().newContext({serviceWorkers:'block'});
  try {
    const post = await reader.newPage();
    const response = await post.goto(canonical, {waitUntil:'domcontentloaded', timeout:15000});
    if (!response?.ok() || post.url() !== canonical) return '';
    const article = post.locator('article,[role=article]');
    await article.waitFor(ui);
    const author = await unique(article.locator('header').getByRole('link', {name:job.identity.slice(home.length), exact:true}));
    if (!author || !await author.evaluate((el, identity) => el.href.replace(/\/$/, '') === identity, job.identity, ui))
      return '';
    const match = await unique(article.getByText(caption, {exact:true}));
    return match && normalize(await match.innerText(ui)) === caption && post.url() === canonical ? canonical : '';
  } finally {
    await reader.close();
  }
}

async function publish(page, job, report = () => {}) {
  if (!allowed(job) || job.action !== 'publish' || job.operation !== 'create' || job.update || job.target || job.target_url ||
      job.media_url || job.video_path || !/^https:\/\/www\.instagram\.com\/[\w.]{1,30}$/.test(job.identity) ||
      typeof job.image_path !== 'string' || !path.isAbsolute(job.image_path) || !/\.jpe?g$/i.test(job.image_path))
    return failed('Instagram 僅支援使用已驗證帳號發布一張本機 JPEG 圖片。');
  if (![job.headline, job.content].every(v => typeof v === 'string' && v.trim() && !v.includes('\0')))
    return failed('請填寫標題與正文。');
  const caption = normalize(job.headline + '\n\n' + job.content);
  if (Array.from(caption).length > 2200) return failed('標題、空行及正文合計不可超過 2,200 字。');
  let attempted = false;
  try {
    const info = await fs.lstat(job.image_path);
    if (!info.isFile() || !info.size) return failed('無法讀取 JPEG 圖片。');
    if (!await ready(page) || await identify(page, job) !== job.identity) return failed('請重新驗證 Instagram 帳號。', true);
    report('正在核對 Instagram 帳號並載入單張 JPEG。');
    if (!await openEditor(page, job)) return failed('無法核對單張圖片編輯器，未分享。');
    const composer = await dialog(page, title);
    const field = composer && await unique(composer.getByRole('textbox', {name:captionName}));
    if (!field || !await finalCheck(page, composer, field, job, '')) return failed('無法確認發文帳號、公開範圍或跨平台分享設定，未分享。');
    await field.fill(caption, ui);
    const share = await unique(composer.getByRole('button', {name:shareName}));
    if (!share || !await share.isEnabled(ui) || !await finalCheck(page, composer, field, job, caption))
      return failed('帳號、說明文字或分享設定不符，未分享。');
    report('正在分享 Instagram 貼文。');
    attempted = true;
    await share.click(ui);
    const url = await verify(page, job, caption);
    if (url) return {state:'published', url, message:'已核對 Instagram 公開貼文、帳號與說明文字。'};
  } catch {
    if (!attempted) return failed('無法確認 Instagram 編輯器或驗證狀態，未分享。');
  }
  return pending();
}

module.exports = {identify, publish};
