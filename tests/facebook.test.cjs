'use strict';

const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {identify, publish} = require('../serpwatch/browser/facebook.cjs');
const home = 'https://www.facebook.com/';
const job = {action:'publish', platform:'facebook', operation:'create',
  identity:home + 'Demo.Page', headline:'公告', content:'最新消息\n第二行'};
const url = job.identity + '/posts/pfbid0123';
const text = job.headline + '\n\n' + job.content;

test('Facebook rejects manual logins, updates and non-text jobs before inspecting the browser', async () => {
  assert.equal(await identify(null, {...job, manual:true}), '');
  for (const change of [{action:'login'}, {platform:'instagram'}, {manual:true}, {update:true}, {target:url}, {operation:'update'}, {headline:'a\nb'},
    {content:''}, {identity:home + 'groups'}, {media_url:'photo'}, {video_path:'movie'}]) {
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

// Intercept every URL in both offline contexts, with no saved user data.
async function run(options={}) {
  const context = async loggedIn => {
    const ctx = await chrome.newContext({offline:true, serviceWorkers:'block'});
    await ctx.route('**/*', route => {
      const target = route.request().url();
      const html = body => route.fulfill({body, contentType:'text/html; charset=utf-8'});
      if (!loggedIn && target === url) return html('<article><a href="' + (options.author || job.identity) +
        '">示範</a><span aria-label="Public">🌐</span><div style="white-space:pre-wrap" data-ad-preview="message">' +
        (options.receipt || text) + '</div></article>');
      if (loggedIn && target === home) return html('首頁');
      if (!loggedIn || target !== job.identity) return route.abort();
      return html('<header><a href="' + (options.active || job.identity) + '">Your profile</a></header>' +
        (options.personal ? '<button>Edit profile</button>' : '<nav aria-label="Manage Page"><button>Page settings</button></nav>') +
        '<main><h1>示範</h1><button onclick="editor.hidden=false">Create post</button></main>' +
        '<div hidden id="editor" role="dialog" aria-label="Create post"><a href="' + (options.actor || job.identity) +
        '">示範</a><button>' + (options.visibility || 'Public') + '</button>' + (options.extra || '') +
        '<div contenteditable="true" role="textbox" style="white-space:pre-wrap" oninput="' + (options.oninput || '') + '">' +
        (options.draft || '') + '</div><button onclick="window.sent++;receipt.hidden=false;editor.hidden=true">Post</button></div>' +
        '<div id="receipt" role="status" ' + (options.old ? '' : 'hidden') + '>Post published<a href="' +
        (options.link || url + '?ref=share') + '">View post</a></div><script>window.sent=0</script>');
    });
    return ctx;
  };
  const ctx = await context(true);
  try {
    const page = await ctx.newPage();
    await page.goto(home);
    const id = await identify(page, job);
    const login = await identify(page, {...job, action:'login'});
    const wrapped = new Proxy(page, {get(target, key) {
      if (key === 'context') return () => ({browser:()=>({newContext:()=>context(false)})});
      const value = target[key];
      return typeof value === 'function' ? value.bind(target) : value;
    }});
    const result = await publish(wrapped, job);
    return {id, login, result, sent:await page.evaluate(()=>window.sent)};
  } finally { await ctx.close(); }
}

test('Facebook posts once to the managed Page and verifies the signed-out public article', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  const {id, login, result, sent} = await run();
  assert.equal(id, job.identity);
  assert.equal(login, id);
  assert.equal(result.state, 'published', JSON.stringify(result));
  assert.equal(result.url, url);
  assert.equal(sent, 1);
});

test('Facebook rejects a personal profile, switched actor, audience, changed text, challenge or old receipt', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{personal:true}, {active:'/Person'}, {actor:'/Person'}, {visibility:'Friends'},
    {draft:'old'}, {old:true}, {extra:'<input type=checkbox checked>'},
    {oninput:"this.innerText='changed'"}, {oninput:"this.parentNode.firstChild.href='/Person'"},
    {oninput:"this.insertAdjacentHTML('afterend','<input type=password>')"}]) {
    const {result, login, sent} = await run(options);
    if (options.personal || options.active) assert.equal(login, '');
    assert.equal(result.state, 'failed', JSON.stringify(options));
    assert.equal(sent, 0);
  }
});

test('Facebook leaves unverified receipts pending without repeating a submission', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{link:home+'Else/posts/123'}, {link:'https://invalid.test/'}, {receipt:'other'}, {author:'/Person'}]) {
    const {result, sent} = await run(options);
    assert.equal(result.state, 'pending', JSON.stringify(options));
    assert.equal(result.url, '');
    assert.equal(sent, 1);
  }
});

