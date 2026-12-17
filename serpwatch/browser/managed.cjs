'use strict';

const {setTimeout: delay} = require('node:timers/promises');
const sites = require('./platforms.json');
const failed = message => ({state:'failed', url:'', message});
const reserved = /^(?:account|accounts|create|direct|explore|features|feed|friends|groups|home|i|login|logout|marketplace|me|messages|notifications|organizations|orgs|pages|profile|reels?|search|sessions|settings|stories|users|watch|signup|pricing|security|topics|enterprise|new|discover|dashboard|issues|pulls)$/i;

function https(value) {
  if (typeof value !== 'string' || !/^https:\/\/[\w.-]+(?:[/?#]|$)/i.test(value) || /[\\\s]/.test(value)) return null;
  try { return new URL(value); } catch { return null; }
}

function profile(platform, origin, href) {
  if (typeof href !== 'string' || /(?:^|\/)(?:\.|%2e){1,2}(?:[/?#]|$)/i.test(href)) return '';
  const url = https(/^\/(?!\/)/.test(href) ? origin + href : href);
  if (!url) return '';
  const path = url.pathname.replace(/\/$/, '');
  if (platform === 'github' && ['github.com','gist.github.com'].includes(url.hostname)) {
    const name = path.slice(1);
    if (!/^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(name) || /--|-$/.test(name) || reserved.test(name)) return '';
    return 'https://github.com/' + name;
  }
  if (platform === 'youtube' && url.hostname === 'www.youtube.com') {
    if (/^\/channel\/UC[\w-]{22}$/.test(path)) return url.origin + path;
    const handle = path.startsWith('/@') && decodeURIComponent(path.slice(2));
    if (handle && /[\p{L}\p{N}]/u.test(handle) && /^[\p{L}\p{N}\p{M}_.·-]+$/u.test(handle))
      return url.origin + '/@' + encodeURIComponent(handle);
  }
  if (platform === 'wikipedia' && url.hostname === 'zh.wikipedia.org') {
    const title = path === '/w/index.php' ? url.searchParams.get('title') :
      decodeURIComponent(path.replace(/^\/(?:wiki|zh|zh-[a-z]+)\//, ''));
    const name = title && title.match(/^(?:User|用戶|用户|使用者):([^/?#:\\\u0000-\u001f\u007f]+)$/i)?.[1];
    if (name?.trim()) return url.origin + '/wiki/User:' + encodeURIComponent(name.trim().replace(/ /g, '_'));
  }
  return '';
}

async function visible(locator, attribute) {
  return locator.filter({visible:true}).evaluateAll((nodes, key) => nodes
    .filter(n => !n.closest('main,[role=main],article,[role=article],[contenteditable=true]'))
    .map(n => key ? n.getAttribute(key) : n.innerText.trim()), attribute);
}

// Only use the authenticated account menu, never a video owner, repository
// author, article attribution, or the URL of the currently viewed profile.
async function personalLinks(page, platform) {
  if (platform === 'wikipedia')
    return visible(page.locator('header #pt-userpage a[href], #p-personal #pt-userpage a[href], ' +
      '#p-personal-sticky-header #pt-userpage-2 a[href]'), 'href');
  const youtube = platform === 'youtube';
  const menu = page.locator(youtube ? 'ytd-active-account-header-renderer' :
    'header,[role=banner],nav,[role=navigation],[role=menu]');
  const name = youtube ? /^(?:(?:View )?your channel|(?:查看|檢視|浏览)?(?:你|您)的(?:頻道|频道))$/i :
    /^(?:Your (?:GitHub )?profile|Your gists|你的個人檔案|你的个人资料)$/i;
  const links = menu.getByRole('link', {name}).or(menu.getByRole('menuitem', {name}));
  const hrefs = await visible(links, 'href');
  if (youtube && !hrefs.length) {
    const handles = await visible(menu.locator('#channel-handle'));
    return handles.map(s => s.startsWith('@') ? '/' + s : '');
  }
  if (!youtube) {
    const avatars = await visible(menu.locator('button[aria-label="Open user navigation menu"] img[alt^="@"], ' +
      'summary[aria-label="View profile and more"] img[alt^="@"]'), 'alt');
    hrefs.push(...avatars.map(s => s.startsWith('@') ? '/' + s.slice(1) : ''));
  }
  return hrefs;
}

async function identify(page, job) {
  try {
    const platform = job.platform;
    if (!['github','youtube','wikipedia'].includes(platform)) return '';
    const start = page.url();
    const origin = https(start)?.origin;
    if (origin !== new URL(sites[platform].home).origin &&
        !(platform === 'github' && origin === new URL(sites.github.editor).origin)) return '';
    const links = await personalLinks(page, platform);
    const identities = new Set(links.map(link => profile(platform, origin, link)));
    return identities.size === 1 && page.url() === start ? [...identities][0] : '';
  } catch {
    return '';
  }
}

function platformHosts(job) {
  const site = sites[job.platform];
  const hosts = new Set([site.home, site.editor, site.login, job.update && job.target]
    .map(value => https(value)?.hostname).filter(Boolean));
  hosts.add(https(site.home).hostname.replace(/^www\./, ''));
  if (job.platform === 'youtube') hosts.add('studio.youtube.com');
  if (job.platform === 'podcast') hosts.add('accounts.spotify.com');
  if (job.platform === 'press') hosts.add('app.prnewswire.com');
  if (job.platform === 'pixnet') hosts.add('panel.pixnet.tw');
  return hosts;
}

async function handoff(page, job, report, guide, end) {
  const hosts = platformHosts(job);
  // For an update the caller has already validated and opened the public
  // target. Include the platform redirect destination while the user edits.
  if (job.update && https(page.url())) hosts.add(https(page.url()).hostname);
  const pending = {state:'pending', url:'', message:'請在原站核對結果。已完成請貼回公開網址，未完成請先確認原站紀錄再解除鎖定。'};
  try {
    report(guide + '完成後請複製公開網址並關閉平台分頁。視窗最多保留 7 分鐘。');
    const context = page.context();
    while (Date.now() < end && context.pages().some(tab => hosts.has(https(tab.url())?.hostname))) {
      await delay(Math.min(400, end - Date.now()));
    }
  } catch { /* The operator may have closed the whole window. */ }
  return pending;
}

async function update(page, job, report) {
  if (job.platform === 'github') return failed('GitHub 僅支援建立新的公開 Gist。');
  if (!Object.hasOwn(sites, job.platform) || !https(job.target)) return failed('找不到要更新的原始網址。');
  const guide = '請在已開啟的原始頁面核對帳號與編輯權限，確認是同一筆內容後，手動修改並儲存。';
  return handoff(page, {...job, update:true}, report, guide, Date.now() + 420000);
}

async function publish(page, job, report) {
  if (job.platform === 'github') return failed('GitHub 發布請使用專屬 Gist 編輯器。');
  if (job.update) return update(page, job, report);
  const site = sites[job.platform];
  if (site?.adapter !== 'managed') return failed('找不到這個平台的管理入口。');
  const end = Date.now() + 420000;
  if (site.editor && page.url() === site.home) {
    try {
      await page.goto(site.editor, {waitUntil:'domcontentloaded', timeout:30000});
    } catch {
      return failed('無法開啟官方編輯器，請檢查網路及登入狀態。');
    }
  }
  if (!platformHosts(job).has(https(page.url())?.hostname))
    return failed('尚未進入官方管理頁面，請先確認登入狀態。');
  return handoff(page, job, report, site.hint, end);
}

module.exports = {identify, publish, update};
