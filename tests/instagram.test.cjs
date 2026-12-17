'use strict';

const {test, before, after} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join} = require('node:path');
const {identify, publish} = require('../serpwatch/browser/instagram.cjs');
const home = 'https://www.instagram.com/';
const user = home + 'owner';
const url = home + 'p/ABc_123/';
const job = {platform:'instagram', action:'publish', operation:'create', identity:user,
  headline:'新文章', content:'第一行\n第二行'};
const caption = job.headline + '\n\n' + job.content;
let chrome, root;

before(async () => {
  try {
    const {chromium} = require('playwright-core');
    chrome = await chromium.launch({channel:'chrome', headless:true, chromiumSandbox:true});
    root = await fs.mkdtemp(join(tmpdir(), 'sw-instagram-'));
    job.image_path = join(root, 'image.jpg');
    // Synthetic data is handled only by an intercepted local file picker.
    await fs.writeFile(job.image_path, Buffer.from([255,216,255,217]));
  } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND' && !/not found|doesn't exist/.test(error.message)) throw error;
  }
});
after(async () => {
  if (chrome) await chrome.close();
  if (root) await fs.rm(root, {recursive:true, force:true});
});

test('requires a verified account and one local JPEG before inspecting the site', async () => {
  const noPage = {url: () => assert.fail('no browsing')};
  assert.equal(await identify(noPage, {...job, manual:true}), '');
  for (const change of [{action:'login'}, {platform:'facebook'}, {manual:true}, {operation:'update'}, {identity:''},
    {video_path:'local'}, {media_url:'https://example.invalid/foo'}, {image_path:'x.jpg'}, {image_path:'/x.png'},
    {headline:'a'.repeat(2200)}]) {
    assert.equal((await publish(noPage, {...job, ...change})).state, 'failed');
  }
});

function html(o) {
  return '<nav><a href="/owner/">Profile</a><button onclick="dialog.hidden=false">Create</button></nav>' +
    '<div id="dialog" role="dialog" hidden><h2>Create new post</h2>' +
    '<input hidden type=file id="file" accept="image/jpeg" onchange="crop()">' +
    '<button onclick="file.click()">Select from computer</button></div>' +
    '<script>const settings=' + JSON.stringify(o) + '; let size=0;' +
    'function crop(){size=file.files.length;dialog.innerHTML=\'<h2>Crop</h2><button onclick="edit()">Next</button>\'}' +
    'function edit(){dialog.innerHTML=\'<h2>Edit</h2><button onclick="final()">Next</button>\'}' +
    'function final(){dialog.innerHTML=' + JSON.stringify('<h2>Create new post</h2><strong>' + (o.owner || 'owner') +
      '</strong><canvas></canvas><span>' + (o.audience || 'Public') + '</span>' +
      (o.cross ?? '<span>Instagram only</span>') +
      (o.rich ? '<div id="caption" contenteditable="true" role="textbox" aria-label="撰寫說明文字…" style="white-space:pre-wrap"><br></div>' :
        '<textarea aria-label="Write a caption..." id="caption" oninput="' + (o.edit || '') + '">' + (o.draft || '') +
        '</textarea>') + '<button onclick="share()">Share</button>') + '}' +
    'async function share(){const text=caption.value??Array.from(caption.childNodes,node=>node.textContent).join(String.fromCharCode(10));' +
    'await fetch("/local-only",{method:"POST",body:JSON.stringify({text,size})});' +
    'dialog.innerHTML = ' + JSON.stringify('<h2>Your post has been shared</h2>' +
      (o.noLink ? '' : '<a href="' + (o.link || url) + '">View post</a>')) + '}' +
    '</script>';
}

async function run(o) {
  const sent = [], reads = [];
  const context = async signedIn => {
    const ctx = await chrome.newContext({offline:true, serviceWorkers:'block'});
    await ctx.route('**/*', route => {
      const request = route.request(), target = request.url();
      const respond = body => route.fulfill({contentType:'text/html; charset=utf-8', body});
      if (signedIn && target === home) return respond(html(o));
      if (signedIn && target === home + 'local-only' && request.method() === 'POST') {
        sent.push(JSON.parse(request.postData()));
        return respond('');
      }
      if (!signedIn && target === url) {
        reads.push(target);
        const owner = o.receiptOwner ?? 'owner';
        return respond('<article><header><a href="/' + owner + '/">' + owner + '</a></header>' +
          '<div style="white-space:pre-wrap">' + (o.receipt ?? caption) + '</div></article>');
      }
      return route.abort();
    });
    return ctx;
  };
  const ctx = await context(true);
  try {
    const page = await ctx.newPage();
    await page.goto(home);
    assert.equal(await identify(page, job), user);
    const tab = new Proxy(page, {get(target, key) {
      if (key === 'context') return () => ({browser: () => ({newContext: () => context(false)})});
      const val = target[key];
      return typeof val === 'function' ? val.bind(target) : val;
    }});
    const result = await publish(tab, job);
    return {sent, reads, result};
  } finally {
    await ctx.close();
  }
}

test('one image and one click, verified against the signed-out receipt', async t => {
  if (!chrome) return t.skip('requires Chrome');
  for (const options of [{}, {rich:true}, {cross:'<label>Facebook<input type=checkbox></label>'}]) {
    const {sent, reads, result} = await run(options);
    assert.equal(result.state, 'published', JSON.stringify({result, sent, reads, options}));
    assert.equal(result.url, url);
    assert.deepEqual(reads, [url]);
    assert.deepEqual(sent, [{text:caption, size:1}]);
  }
});

test('unknown audience, cross-posting, altered author, challenge and draft stop before submission', async t => {
  if (!chrome) return t.skip('requires Chrome');
  for (const opts of [{owner:'different'}, {edit:"this.value='other'"}, {edit:"document.querySelector('a').href='/other'"},
    {audience:'Private'}, {audience:'Unknown'}, {cross:''}, {draft:'previous'},
    {cross:'<span>Instagram only</span><input type=checkbox checked>'},
    {cross:'<span>Instagram only</span><input autocomplete=one-time-code>'}]) {
    const {sent, result} = await run(opts);
    assert.equal(result.state, 'failed', JSON.stringify(opts));
    assert.equal(sent.length, 0);
  }
});

test('ambiguous, private or mismatched results never produce a second share', async t => {
  if (!chrome) return t.skip('requires Chrome');
  for (const opts of [{noLink:true}, {link:'https://example.invalid/p/other/'}, {receipt:'other'}, {receiptOwner:'other'}]) {
    const {sent, result} = await run(opts);
    assert.equal(result.state, 'pending', JSON.stringify(opts));
    assert.equal(sent.length, 1);
    assert.equal(result.url, '');
  }
});
