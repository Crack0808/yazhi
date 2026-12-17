'use strict';

// Synthetic forms only. Both contexts are offline with all requests intercepted.
// No persistent profile, credentials, cookies or live GitHub interactions.
const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const {publish, identify} = require('../serpwatch/browser/gist.cjs');

const user = 'https://github.com/owner';
const job = {action:'publish', platform:'github', operation:'create', identity:user,
  headline:'解析 UTF-8', content:'## 說明\n\n    print("示例")'};
const editor = 'https://gist.github.com/';
const profile = editor + 'owner';
const result = profile + '/' + 'a'.repeat(32);
const raw = result.replace('gist.github.com', 'gist.githubusercontent.com') + '/raw/' + 'b'.repeat(40) + '/README.md';

test('rejects handoffs, updates, non-text and unbound Gist jobs before navigating', async () => {
  const page = {url: () => assert.fail('should not inspect browser')};
  for (const change of [{manual:true}, {target:result}, {target_url:result}, {update:true}, {operation:'update'},
    {content:''}, {platform:'other'}, {headline:'x\ny'}, {identity:''}, {media_url:'photo.jpg'}]) {
    assert.equal((await publish(page, {...job, ...change})).state, 'failed');
  }
});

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

function form({owner='owner', body='', desc='', extra='', secret=false, selector=true,
  action='/gists', oninput='', code=false, value, override=''}) {
  const button = '<button type="submit" name="gist[public]" ' + override + ' value="' +
    (value ?? (secret ? '0' : '1')) + '">Create ' + (secret ? 'secret' : 'public') + ' gist</button>';
  const menu = '<details><summary>Visibility</summary><button type="button" ' +
    'onclick="const b=this.form.querySelector(\'button[type=submit]\'); b.textContent=\'Create public gist\';' +
    'b.value=1;this.parentNode.open=false">Create public gist</button></details>';
  return '<header><a href="/' + owner + '">Your gists</a></header>' +
    '<form action="' + action + '" method="post"><input name="gist[description]" value="' + desc + '">' +
    '<input name="gist[filenames][]">' + extra + (code ?
      '<textarea name="gist[contents][]" hidden></textarea>' +
      '<div class="cm-content" style="white-space:pre-wrap" contenteditable="true" ' +
      'oninput="this.previousElementSibling.value = [...this.children].map(line => line.textContent).join(String.fromCharCode(10))">' +
      '<div class="cm-line"><br></div></div>' :
      '<textarea name="gist[contents][]" oninput="' + oninput + '">' + body + '</textarea>') +
    '<div class="BtnGroup">' + button + (selector ? menu : '') + '</div></form>';
}

async function run(options) {
  const sent = [], seen = [];
  const context = async signedIn => {
    const ctx = await chrome.newContext({offline:true, serviceWorkers:'block'});
    await ctx.route('**/*', route => {
      const req = route.request(), url = req.url();
      seen.push([signedIn, url]);
      const html = body => route.fulfill({contentType:'text/html; charset=utf-8', body});
      if (req.method() === 'POST') {
        sent.push([url, new URLSearchParams(req.postData())]);
        if (options.abort) return route.abort();
        // Browser redirects bypass Playwright's offline route. Simulate the
        // navigation via the response page to keep all traffic intercepted.
        return html('<script>location.replace(' + JSON.stringify(options.to || result) + ')</script>');
      }
      if (signedIn && url === 'https://github.com/') return html('<header><a href="/owner">Your profile</a></header>');
      if (signedIn && url === editor) return html(form(options));
      if (!signedIn && url === profile) {
        const attempt = seen.filter(([, target]) => target === profile).length;
        const listed = !options.unlisted && attempt > (options.lag || 0);
        return html('<a href="' + (listed ? result : result.replaceAll('a', 'b')) + '">README.md</a>');
      }
      if (url === result) return html('<div>' + (options.title ?? job.headline) + '</div><a href="' +
        (options.raw ?? raw) + '">Raw</a>');
      if (!signedIn && url === raw) return route.fulfill({contentType:'text/plain; charset=utf-8',
        body:options.receipt ?? job.content});
      return route.abort();
    });
    return ctx;
  };
  const signedIn = await context(true);
  try {
    const tab = await signedIn.newPage();
    await tab.goto('https://github.com/');
    assert.equal(await identify(tab, job), user);
    const page = {url: () => tab.url(), goto: (...args) => tab.goto(...args), locator: (...args) => tab.locator(...args),
      keyboard:tab.keyboard, waitForURL: (url, opts) => tab.waitForURL(url, {...opts, timeout:1500}),
      context: () => ({browser: () => ({newContext: () => context(false)})})};
    const receipt = await publish(page, job);
    return {sent, seen, receipt};
  } finally {
    await signedIn.close();
  }
}

test('creates exactly one public README.md and verifies its signed-out listing, title and text', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{secret:true}, {selector:false}, {code:true}]) {
    const {receipt, sent, seen} = await run(options);
    assert.equal(receipt.state, 'published', JSON.stringify({receipt, options, seen, sent}));
    assert.equal(receipt.url, result);
    assert.equal(sent.length, 1);
    assert.equal(sent[0][0], editor + 'gists');
    const data = sent[0][1];
    assert.equal(data.get('gist[description]'), job.headline);
    assert.equal(data.get('gist[filenames][]'), 'README.md');
    assert.equal(data.get('gist[contents][]').replaceAll('\r\n', '\n'), job.content);
    assert.equal(data.get('gist[public]'), '1');
  }
});

test('Gist rechecks a delayed public listing without posting again', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  const {receipt, sent, seen} = await run({lag:1});
  assert.equal(receipt.state, 'published');
  assert.equal(receipt.url, result);
  assert.equal(sent.length, 1);
  assert.equal(seen.filter(([signedIn, url]) => !signedIn && url === profile).length, 2);
});

test('never overwrites a draft or submits from an ambiguous, altered or private form', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{owner:'other'}, {body:' '}, {desc:'draft'}, {extra:'<input name="gist[filenames][]">'},
    {action:'https://other.example/gists'}, {secret:true, selector:false}, {value:'0'},
    {override:'formaction="/other"'}, {oninput:"document.querySelector('header a').href='/other'"},
    {oninput:"this.value='replacement'"}]) {
    const {receipt, sent} = await run(options);
    assert.equal(receipt.state, 'failed', JSON.stringify(options));
    assert.equal(sent.length, 0);
  }
});

test('no retry after submit on lost, unlisted, wrong-account or mismatching receipts', async t => {
  if (!chrome) return t.skip('requires local Chrome and playwright-core');
  for (const options of [{abort:true}, {to:result.replace('owner', 'other')}, {unlisted:true}, {title:'changed'},
    {raw:raw.replace('gist.githubusercontent.com','other.example')}, {receipt:'different'}]) {
    const {receipt, sent, seen} = await run(options);
    assert.equal(sent.length, 1, JSON.stringify(options));
    assert.equal(receipt.state, 'pending');
    assert.equal(receipt.url, '');
    if (options.unlisted) assert.equal(seen.filter(([, url]) => url === profile).length, 3);
    assert.ok(!seen.some(([,url]) => url.startsWith('https://other.example')));
  }
});
