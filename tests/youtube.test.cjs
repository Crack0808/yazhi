'use strict';

const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {identify, publish} = require('../serpwatch/browser/youtube.cjs');
const home = 'https://www.youtube.com/';
const job = {action:'publish', platform:'youtube', permitted:true, operation:'create',
  identity:home + '@Demo', headline:'公告', content:'第一行\n第二行'};
const url = home + 'post/Ugkx0123456789abcdef';
const text = job.headline + '\n\n' + job.content;

test('YouTube requires explicit permission and accepts only text creates', async () => {
  for (const permitted of [false, undefined, 'true']) {
    assert.equal(await identify(null, {...job, permitted}), '');
    assert.equal((await publish(null, {...job, permitted})).state, 'failed');
  }
  for (const change of [{manual:true}, {update:true}, {target:url}, {operation:'update'}, {headline:'a\nb'},
    {content:''}, {identity:''}, {media_url:'photo'}, {video_path:'movie'}]) {
    assert.equal((await publish(null, {...job, ...change})).state, 'failed');
  }
});

let chrome;
before(async () => {
  try {
    chrome = await require('playwright-core').chromium.launch({channel:'chrome', headless:true, chromiumSandbox:true});
  } catch (e) {
    if (e.code !== 'MODULE_NOT_FOUND' && !/not found|doesn't exist/.test(e.message)) throw e;
  }
});
after(async () => { if (chrome) await chrome.close(); });

// Both contexts are offline. All navigation is fulfilled locally or aborted.
async function run(options={}) {
  const labels = options.zh ? ['建立','建立貼文','公開','發佈','已發布貼文','查看貼文'] :
    ['Create','Create post','Public','Post','Post published','View post'];
  const context = async signedIn => {
    const ctx = await chrome.newContext({offline:true, serviceWorkers:'block'});
    await ctx.route('**/*', route => {
      const target = route.request().url();
      const html = body => route.fulfill({body, contentType:'text/html; charset=utf-8'});
      if (!signedIn && target === url) return html('<ytd-backstage-post-renderer><a id="author-text" href="' +
        (options.author || job.identity) + '">Demo</a><div id="content-text" style="white-space:pre-wrap">' +
        (options.receipt || text) + '</div></ytd-backstage-post-renderer>');
      if (!signedIn || target !== home) return route.abort();
      return html('<script>window.sent=0;window.opens=0;document.onkeydown=e=>{if(e.key==="Escape")account.hidden=true}</script>' +
        '<header><button id="avatar-btn" onclick="account.hidden=false;window.opens++">Account</button>' +
        '<button onclick="choices.hidden=false">' + labels[0] + '</button></header>' +
        '<ytd-active-account-header-renderer id="account" hidden><a id="channel" href="' + (options.active || '/@Demo') +
        '">View your channel</a></ytd-active-account-header-renderer>' +
        '<div role="menu" id="choices" hidden><button role="menuitem" onclick="history.pushState(null,null,\'' +
        (options.path || '/@Demo/posts') + '\');choices.hidden=true;editor.hidden=false">' + labels[1] + '</button></div>' +
        '<ytd-backstage-post-creation-renderer hidden id="editor"><button>' + (options.visibility || labels[2]) + '</button>' +
        '<div role="textbox" contenteditable="true" style="white-space:pre-wrap" oninput="' +
        (options.oninput || '') + '">' + (options.draft || '') + '</div><button ' + (options.disabled ? 'disabled' : '') +
        ' onclick="window.sent++;receipt.hidden=false;editor.hidden=true">' + labels[3] + '</button></ytd-backstage-post-creation-renderer>' +
        '<div role="status" id="receipt" ' + (options.old ? '' : 'hidden') + '>' + labels[4] + '<a href="' +
        (options.link || url + '?ref=share') + '">' + labels[5] + '</a></div>');
    });
    return ctx;
  };
  const ctx = await context(true);
  try {
    const page = await ctx.newPage();
    await page.goto(home);
    assert.equal(await identify(page, {...job, action:'login'}), '');
    assert.equal(await page.evaluate(()=>window.opens), 0);
    const id = await identify(page, job);
    assert.equal(await identify(page, {...job, action:'login'}), id);
    const wrapped = new Proxy(page, {get(target, key) {
      if (key === 'context') return () => ({browser:()=>({newContext:()=>context(false)})});
      const value = target[key];
      return typeof value === 'function' ? value.bind(target) : value;
    }});
    const result = await publish(wrapped, job);
    return {id, result, sent:await page.evaluate(()=>window.sent)};
  } finally { await ctx.close(); }
}

test('YouTube identifies from the menu and publishes once after verifying a public channel post', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{}, {zh:true, path:'/@Demo/community'}]) {
    const {id, result, sent} = await run(options);
    assert.equal(id, job.identity);
    assert.equal(result.state, 'published', JSON.stringify(result));
    assert.equal(result.url, url);
    assert.equal(sent, 1);
  }
});

test('YouTube rejects wrong channels, changed text, restricted audience, challenge, disabled buttons and old receipts', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{active:'/@Other'}, {path:'/@Other/posts'}, {visibility:'Members only'}, {disabled:true},
    {draft:'old'}, {old:true}, {oninput:"this.innerText='changed'"}, {oninput:"channel.href='/@Other'"},
    {oninput:"this.insertAdjacentHTML('afterend','<input type=password>')"}]) {
    const {result, sent} = await run(options);
    assert.equal(result.state, 'failed', JSON.stringify(options));
    assert.equal(sent, 0);
  }
});

test('YouTube leaves non-post and unverified public receipts pending without a retry', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{link:home+'watch?v=123'}, {link:'https://invalid.test/'}, {receipt:'other'}, {author:'/@Other'}]) {
    const {result, sent} = await run(options);
    assert.equal(result.state, 'pending', JSON.stringify(options));
    assert.equal(result.url, '');
    assert.equal(sent, 1);
  }
});

