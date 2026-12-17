'use strict';

// Only inspect the signed-in profile shortcut or the owner's edit control.
// No profile crawling, form input, or submission on a social network.
const { setTimeout: delay } = require('node:timers/promises');
const sites = Object.fromEntries(Object.entries(require('./platforms.json'))
  .filter(([, entry]) => ['facebook','instagram','threads','social'].includes(entry.adapter)));

function official(site, value) {
  if (!site || typeof value !== 'string' || !/^https:\/\/[\w.-]+(?:[/?#]|$)/i.test(value) || /[\\\s]/.test(value))
    return null;
  try {
    const url = new URL(value);
    const origin = new URL(site.home).origin;
    if (url.username || url.password || ![origin, origin.replace('://www.', '://')].includes(url.origin)) return null;
    return url;
  } catch {
    return null;
  }
}

const reserved = /^(?:accounts|create|direct|explore|feed|friends|groups|home|i|login|logout|marketplace|me|messages|notifications|pages|profile|reels?|search|settings|stories|watch)$/i;

function profile(platform, href) {
  const site = sites[platform];
  if (typeof href !== 'string' || /(?:^|\/)(?:\.|%2e){1,2}(?:[/?#]|$)/i.test(href)) return '';
  const origin = new URL(site.home).origin;
  const url = official(site, /^\/(?!\/)/.test(href) ? origin + href : href);
  if (!url) return '';
  const path = url.pathname.replace(/\/$/, '');
  if (platform === 'facebook' && path === '/profile.php') {
    const ids = url.searchParams.getAll('id');
    return ids.length === 1 && /^[1-9]\d*$/.test(ids[0]) ? origin + '/profile.php?id=' + ids[0] : '';
  }
  if (platform === 'linkedin') {
    const match = path.match(/^\/in\/([^/]+)$/);
    const slug = match && decodeURIComponent(match[1]);
    return slug && /^[\p{L}\p{N}\p{M}_-]+$/u.test(slug) ? origin + '/in/' + encodeURIComponent(slug) + '/' : '';
  }
  if (platform === 'threads') {
    return /^\/@[\w.]{1,30}$/.test(path) && !path.includes('..') ? origin + path : '';
  }
  const username = path.slice(1);
  if (reserved.test(username) || username.includes('..') || /\.php$/i.test(username)) return '';
  if (platform === 'instagram' && /^(p|tv)$/i.test(username)) return '';
  const allowed = {x: /^\w{1,15}$/, instagram: /^[\w.]{1,30}$/, facebook: /^[a-z0-9.]+$/i};
  return allowed[platform].test(username) ? origin + path : '';
}

const profileName = /^(?:profile|your profile|view (?:your )?profile|(?:我的|你的|您的|查看(?:我的|你的|您的)?)?個人(?:檔案|資料|主頁)|(?:我的|你的|您的|查看)?个人(?:资料|主页))$/i;
const editName = /^(?:edit (?:profile|intro|introduction)|編輯(?:個人)?(?:檔案|資料|簡介|介紹)|编辑(?:个人)?(?:资料|简介|介绍))$/i;

async function shortcuts(page, platform) {
  let links = page.getByRole('link', {name: profileName});
  if (platform === 'x') links = links.or(page.locator('a[data-testid="AppTabBar_Profile_Link"]'));
  if (platform === 'instagram') links = links.or(page.getByRole('link', {
    name: /^(?:[\w.]{1,30}['’]s profile picture Profile|[\w.]{1,30}\s*的(?:大頭貼照|大頭貼|头像)\s*(?:個人檔案|个人主页))$/i,
  }));
  return links.filter({visible: true}).evaluateAll((nodes, network) => nodes.filter(link => {
    if (!link.matches('a[href]') || link.closest('main,[role=main],article,[role=article],[role=feed],[contenteditable=true]'))
      return false;
    if (link.closest('nav,header,[role=banner],[role=navigation],[role=menu]')) return true;
    if (network === 'x') return link.matches('[data-testid="AppTabBar_Profile_Link"]');
    return (network === 'instagram' || network === 'threads') && link.querySelector('svg[aria-label],img[alt]');
  }).map(link => link.getAttribute('href')), platform);
}

async function ownerControl(page, platform, current) {
  const main = page.locator('main,[role=main]');
  const edit = main.getByRole('button', {name: editName}).or(main.getByRole('link', {name: editName}));
  const controls = await edit.filter({visible:true}).evaluateAll(nodes => nodes
    .filter(node => !node.closest('article,[role=article],[role=feed],[contenteditable=true]'))
    .map(node => node.getAttribute('href')));
  if (controls.length !== 1) return false;
  const [href] = controls;
  if (href === null) return true;
  const link = new URL(href, current);
  if (link.origin !== new URL(current).origin || link.username || link.password) return false;
  const target = {
    instagram: '/accounts/edit', x: '/settings/profile', threads: '/settings/profile',
    linkedin: new URL(current).pathname + 'edit/intro',
  }[platform];
  return !!target && link.pathname.replace(/\/$/, '') === target;
}

async function identify(page, job) {
  try {
    const platform = job.platform;
    const start = page.url();
    if (!Object.hasOwn(sites, platform) || !official(sites[platform], start)) return '';
    const links = await shortcuts(page, platform);
    const accounts = new Set(links.map(link => profile(platform, link)));
    const current = profile(platform, start);
    if (current && await ownerControl(page, platform, current)) accounts.add(current);
    return accounts.size === 1 && page.url() === start ? [...accounts][0] : '';
  } catch {
    return ''; // The operator may be switching pages or still signing in.
  }
}

async function publish(page, job, report) {
  const site = sites[job.platform];
  if (!Object.hasOwn(sites, job.platform) || site.adapter !== 'social')
    return {state:'failed', url:'', message:'找不到此社群平台的發文入口。'};
  const end = Date.now() + 7 * 60 * 1000;
  const pending = {state:'pending', url:'', message:'請核對原站的發布結果。已發布請貼回公開貼文網址，未發布請先核對草稿再解除鎖定。'};
  let ready = false;
  try {
    if (!job.manual && (!job.identity || await identify(page, job) !== job.identity))
      return {state:'failed', url:'', message:'無法核對原綁定帳號，請重新登入並開啟自己的個人檔案。', reauth:true};
    const current = official(site, page.url());
    if (!current || current.pathname.replace(/\/$/, '') !== new URL(site.home).pathname.replace(/\/$/, ''))
      await page.goto(site.home, {waitUntil:'domcontentloaded', timeout:30000});
    if (!official(site, page.url()))
      return {state:'failed', url:'', message:'尚未進入官方網站，請先確認登入狀態。', reauth:true};
    ready = true;
    report(site.hint + '請本人核對帳號及內容後送出，複製公開貼文網址並關閉平台分頁。視窗最多保留 7 分鐘。');
    // The operator can open a second official tab via the local draft page.
    const context = page.context();
    while (Date.now() < end && context.pages().some(tab => official(site, tab.url()))) {
      await delay(Math.min(400, end - Date.now()));
    }
    return pending;
  } catch {
    if (ready) return pending;
    return {state:'failed', url:'', message:'無法開啟官方發文頁面，請檢查網路與登入狀態。'};
  }
}

module.exports = { identify, publish };
