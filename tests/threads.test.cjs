'use strict';

const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {identify, publish} = require('../serpwatch/browser/threads.cjs');
const home = 'https://www.threads.com/';
const owner = home + '@owner';
const result = owner + '/post/Q1_w-123';
const job = {platform:'threads', operation:'create', action:'publish', identity:owner,
  headline:'標題', content:'正文\n第二段'};
const caption = job.headline + '\n\n' + job.content;
let chrome;
before(async () => {
  try {
    const {chromium} = require('playwright-core');
    chrome = await chromium.launch({channel:'chrome', headless:true, chromiumSandbox:true});
  } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND' && !/not found|doesn't exist/.test(error.message)) throw error;
  }
});
after(async () => { if (chrome) await chrome.close(); });

test('Threads rejects manual logins, replies, edits, media and oversized text before browsing', async () => {
  const page = {url:() => assert.fail('not allowed')};
  assert.equal(await identify(page, {...job, manual:true}), '');
  for (const change of [{action:'login'}, {operation:'delete'}, {platform:'x'}, {manual:true},
    {identity:''}, {identity:'https://www.threads.com.evil.test/@owner'}, {target:result}, {target_url:result},
    {operation:'update'}, {reply_to:result}, {image_path:'photo.jpg'}, {content:' '}, {content:'😀'.repeat(497)}]) {
    assert.equal((await publish(page, {...job,...change})).state, 'failed');
  }
});

function homeFixture(options) {
  const {account='owner', author='owner', draft='', extra='', privacy='公開', before='', oninput='',
    href=result, redirect=false, field='editable'} = options;
  return '<nav><a href="/@' + account + '">Profile</a></nav>' + before +
    '<button onclick="document.querySelector(\'[role=dialog]\').hidden=false">Create</button>' +
    '<div role=dialog aria-label="New thread" hidden><a href="/@' + author + '">' + author + '</a>' +
    '<span id=privacy>' + privacy + '</span>' + extra +
    (field === 'editable' ? '<div role=textbox contenteditable=true style="white-space:pre-wrap" oninput="' +
      oninput + '">' + draft + '</div>' : '<textarea></textarea>') +
    '<button onclick="submitPost()">Post</button></div>' +
    '<aside role=status hidden>Posted<a href="' + href + '">View</a></aside>' +
    '<script>window.count=0;function submitPost(){window.count++;' +
    (redirect ? 'history.pushState({}, "", ' + JSON.stringify(result) + ');' :
      'document.querySelector("aside").hidden=false;') + '}</script>';
}

// Both contexts have networking disabled, no saved profile and every request intercepted.
async function run(options={}) {
  const seen = [];
  const task = {...job,...options.job};
  const context = async loggedIn => {
    const ctx = await chrome.newContext({offline:true, serviceWorkers:'block'});
    await ctx.route('**/*', route => {
      const url = route.request().url();
      seen.push([loggedIn, url]);
      const html = body => route.fulfill({contentType:'text/html; charset=utf-8',body});
      if (loggedIn && url === home) return html(homeFixture(options));
      if (!loggedIn && url === result && !options.offline)
        return html('<main><article><a href="/@' + (options.readerAuthor || 'owner') + '">owner</a>' +
          '<span style="white-space:pre-wrap">' + (options.readerText ?? caption) + '</span></article></main>');
      return route.abort();
    });
    return ctx;
  };
  const session = await context(true);
  try {
    const tab = await session.newPage();
    await tab.goto(home);
    const page = new Proxy(tab, {get(target,key) {
      if (key === 'context') return () => ({browser: () => ({newContext: () => context(false)})});
      const value = target[key];
      return typeof value === 'function' ? value.bind(target) : value;
    }});
    const receipt = await publish(page,task, () => { if (options.revoke) task.manual = true; });
    const clicks = await tab.evaluate(() => window.count);
    return {receipt, clicks, seen};
  } finally { await session.close(); }
}

test('Threads publishes once, checking an explicit notification or redirect in an anonymous page', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{}, {redirect:true,field:'textarea'}, {job:{content:'😀'.repeat(496)},
    readerText:job.headline + '\n\n' + '😀'.repeat(496)}]) {
    const {receipt, clicks, seen} = await run(options);
    assert.equal(receipt.state, 'published', JSON.stringify({receipt,clicks,seen}));
    assert.equal(receipt.url,result);
    assert.equal(clicks,1);
    assert.deepEqual(seen,[[true,home],[false,result]]);
  }
});

test('Threads rejects draft, reply, wrong author, unclear audience, account or session changes', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{account:'other'}, {draft:'原有草稿'}, {author:'other'}, {extra:'<span>Replying to someone</span>'},
    {privacy:'Anyone can reply'}, {privacy:'<span role=radio aria-checked=false>Public</span>'},
    {extra:'<textarea></textarea>'}, {extra:'<button>Post</button>'},
    {before:'<input autocomplete=one-time-code>'}, {before:'<aside role=status>Posted</aside>'}, {revoke:true},
    {oninput:"document.querySelector('nav a').href='/@other'"}, {oninput:"this.innerText='replacement'"},
    {oninput:"document.querySelector('#privacy').innerText='Private'"}]) {
    const {receipt, clicks, seen} = await run(options);
    assert.equal(receipt.state,'failed',JSON.stringify(options));
    assert.equal(clicks,0);
    assert.deepEqual(seen,[[true,home]]);
  }
});

test('Threads never retries after an invalid or unverified receipt', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{href:result.replace('owner','other')}, {href:result.replace('.com/','.com.invalid/')},
    {href:result + '?preview=1'}, {readerText:'標題'}, {readerAuthor:'other'}, {offline:true}]) {
    const {receipt,clicks,seen} = await run(options);
    assert.equal(receipt.state,'pending',JSON.stringify(options));
    assert.equal(receipt.url,'');
    assert.equal(clicks,1);
    assert.ok(seen.every(([,url]) => url === home || url === result));
  }
});

test('two isolated worker launches retain only the dedicated login and publish once', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  const {run:worker} = require('../serpwatch/browser/worker.cjs');
  const {chromium} = require('playwright-core');
  const {mkdtemp,rm} = require('node:fs/promises');
  const folder = await mkdtemp(require('node:path').join(require('node:os').tmpdir(),'sw-local-'));
  const seen = [], launches = [];
  const launch = async (profile, options) => {
    launches.push(options.headless);
    const ctx = await chromium.launchPersistentContext(profile,{
      ...options, headless:true, serviceWorkers:'block', offline:true,
    });
    await ctx.route('**/*', route => {
      const url = route.request().url();
      seen.push(url);
      const html = body => route.fulfill({contentType:'text/html; charset=utf-8',body});
      if (url === home + 'login')
        return html('<script>localStorage.setItem("fixture", "owner")</script><nav><a href="/@owner">Profile</a></nav>');
      if (url === home) return html(homeFixture({}) +
        '<script>if(localStorage.getItem("fixture")!=="owner")document.body.innerHTML="no profile";</script>');
      return route.abort();
    });
    const browser = ctx.browser();
    assert.ok(browser, 'persistent context must allow a signed-out receipt check');
    const create = browser.newContext.bind(browser);
    browser.newContext = async opts => {
      const reader = await create({...opts, offline:true, serviceWorkers:'block'});
      await reader.route('**/*', route => {
        seen.push(route.request().url());
        if (route.request().url() !== result) return route.abort();
        return route.fulfill({contentType:'text/html; charset=utf-8', body:
          '<article><a href="/@owner">owner</a><span style="white-space:pre-wrap">' + caption + '</span></article>' +
          '<script>if(localStorage.getItem("fixture"))document.body.innerHTML="session leak";</script>'});
      });
      return reader;
    };
    return ctx;
  };
  try {
    const login = await worker({platform:'threads', profile:folder, action:'login'},
      launch, null, () => {}, {finished:true});
    assert.deepEqual(login, {state:'connected',identity:owner});
    const published = await worker({...job,profile:folder},launch,null,()=>{});
    assert.equal(published.state, 'published', JSON.stringify({published,seen}));
    assert.equal(published.url,result);
    assert.deepEqual(launches,[false,true]);
    assert.deepEqual(seen,[home+'login',home,result]);
  } finally {
    await rm(folder,{recursive:true,force:true});
  }
});
