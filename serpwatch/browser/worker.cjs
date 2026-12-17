'use strict';

const {setTimeout: delay} = require('node:timers/promises');
const sites = require('./platforms.json');
const send = event => process.stdout.write(JSON.stringify(event) + '\n');
const progress = message => send({progress: message});
const fail = (message, reauth = false) => ({state: 'failed', message, reauth});

function official(site, raw) {
  try {
    const url = new URL(raw);
    const origin = new URL(site.home).origin;
    return !url.username && !url.password && (url.origin === origin ||
      url.origin === origin.replace('://www.', '://') ||
      (site === sites.press && url.origin === 'https://app.prnewswire.com') ||
      (site === sites.github && url.origin === 'https://gist.github.com') ||
      (site === sites.pixnet && url.origin === 'https://panel.pixnet.tw') ||
      (site === sites.youtube && url.origin === 'https://studio.youtube.com'));
  } catch { return false; }
}

async function locateUser(ctx, adapter, job, site, control, first) {
  const login = job.action === 'login';
  const end = Date.now() + (login ? 540000 : 12000);
  do {
    const pages = ctx.pages();
    if (!pages.length) break;
    // A restored tab is never a publishing destination.
    for (const page of login ? pages.reverse() : [first]) {
      if (!official(site, page.url())) continue;
      const identity = await adapter.identify(page, job);
      if (identity && (!adapter.canonical || adapter.canonical(identity, 'user') === identity))
        return {page, identity};
    }
    if (login && control.finished) {
      const page = ctx.pages().find(p => official(site, p.url()));
      if (page && !job.identity && !site.verified_login) return {page, manual:true};
      break;
    }
    await delay(login ? 1250 : 500);
  } while (Date.now() < end);
  return {};
}

async function run(job, launch, adapter, report = progress, control = {}) {
  const login = job.action === 'login';
  if (!login && job.action !== 'publish') return fail('未知操作。');
  const platform = job.platform;
  if (!Object.hasOwn(sites, platform)) return fail('找不到對應的官方平台。');
  const site = sites[platform];
  if (site.permission && job.permitted !== true) return fail('尚未確認平台自動化許可。');
  if (!login) {
    if (site.capability !== 'auto' ||
        job.operation !== 'create' || job.update || job.target || job.target_url)
      return fail('此平台不支援透過瀏覽器發布此類內容。');
    if (job.media_url || job.video_path || (platform !== 'instagram' && job.image_path))
      return fail('所選的瀏覽器發布方式不接受此附件。');
    if (job.manual || !job.identity) return fail('請先完成媒體帳號身分驗證。', true);
    if (![job.headline, job.content].every(value => typeof value === 'string' && value.trim()))
      return fail('請填寫標題與內文。');
  }
  adapter ??= require('./' + site.adapter + '.cjs');
  let ctx, publishing = false;
  try {
    ctx = await launch(job.profile, {
      channel: 'chrome', headless: !login, chromiumSandbox: true, locale: 'zh-TW',
      viewport: login ? null : {width:1440, height:1000},
      ignoreDefaultArgs: ['--password-store=basic', '--use-mock-keychain']
    });
    const first = ctx.pages()[0] || await ctx.newPage();
    await first.goto(login ? site.login : site.home, {waitUntil:'domcontentloaded', timeout: 30000});
    if (login) {
      report(site.login_hint + ' 核對完成後此視窗會自動關閉。');
      if (adapter.openLogin) await adapter.openLogin(first, job).catch(() => {});
      if (!site.verified_login && !job.identity) control.ready?.();
    } else {
      report('正在核對 ' + site.name + ' 登入身分。');
    }
    const found = await locateUser(ctx, adapter, job, site, control, first);
    if (login && found.manual) return {state:'manual'};
    if (!found.identity)
      return fail('未辨識到登入身分。請在媒體帳號重新登入。', true);
    if (job.identity && job.identity !== found.identity)
      return fail('登入身分與原綁定帳號不符。請使用原帳號登入，或另建媒體帳號。', true);
    if (login) return {state:'connected', identity:found.identity};
    publishing = true;
    return await adapter.publish(first, job, report);
  } catch {
    if (publishing) return {state:'pending', message:'發布作業中斷。請先核對原站是否已發布，勿重複發送。'};
    return fail(ctx ? '無法開啟 ' + site.name + '，請檢查網路及登入狀態。' :
      '無法啟動獨立 Chrome。請確認已安裝 Google Chrome，並關閉該帳號先前的專屬視窗。');
  } finally {
    if (ctx) await ctx.close().catch(() => {});
  }
}

if (require.main === module) {
  const input = require('node:readline').createInterface({input:process.stdin, crlfDelay:Infinity});
  const control = {finished:false, ready() { send({ready:true}); }};
  let started = false;
  input.on('line', line => {
    if (started) {
      if (line === 'finish') control.finished = true;
      return;
    }
    started = true;
    (async () => {
      const {chromium} = require('playwright-core');
      const job = JSON.parse(line);
      send(await run(job, chromium.launchPersistentContext.bind(chromium), null, progress, control));
    })().catch(() => send(fail('無法啟動瀏覽器元件，請確認 Node.js 版本並於專案執行 npm ci。')))
      .finally(() => { input.close(); process.stdin.destroy(); });
  });
}
module.exports = {run, official};
