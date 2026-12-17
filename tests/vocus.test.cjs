'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { identify, publish, canonical, articleEvidence } = require('../serpwatch/browser/vocus.cjs');

const home = 'https://vocus.cc/';
const url = home + 'article/6b0698b1fd8978000197ff49';
const job = {platform:'vocus', operation:'create', identity: home + 'user/account-a', salon: '我的沙龍', category: '學習',
  headline: '練習文章', content: '第一行\n第二行'};

test('only accepts a canonical profile or a complete article permalink', () => {
  assert.equal(canonical('/user/account-a/', 'user'), job.identity);
  assert.equal(canonical(url, 'article'), url);
  for (const href of [url + '?preview=1', url + '/edit', url + '#preview',
    url.replace('cc/', 'cc.example.com/'), '/article/draft', '/post/foo', '//vocus.cc/user/me',
    '/user/../editor', 'https://vocus.cc@evil.test/user/me', '/user/%2e', '']) {
    assert.equal(canonical(href, 'article'), '');
    assert.equal(canonical(href, 'user'), '');
  }
});

test('a public article must match the entire text, author and title', () => {
  const evidence = {title: job.headline, author: job.identity, text: '第一行\n\n第二行'};
  assert.equal(articleEvidence(job, evidence), true);
  for (const change of [{author: '/user/other'}, {title: '其他內容'}, {text: '第一行'}]) {
    assert.equal(articleEvidence(job, {...evidence, ...change}), false);
  }
});

// In-memory page doubles. No network requests, browser, credentials or real posts.
function control(value = '', count = 1) {
  return {
    value, count: async () => count, filter() { return this; }, first() { return this; },
    or(other) { return count ? this : other; }, waitFor: async () => {},
    isEnabled: async () => true, getAttribute: async () => null, click: async () => {},
    evaluate(fn) { return fn(this); }, async fill(text) { this.value = text; },
    blur: async () => {}, locator: () => control('', 0),
  };
}

function fixture({body = '', identity = job.identity, salon = job.salon, second = identity,
    cardSalon = job.salon, uncertain = false, lag = 0, editor, recheck} = {}) {
  const state = {title: control(), body: control(body), clicks: 0, checks: 0, reads: 0, reports: []};
  const none = control('', 0);
  const profile = account => ({
    url: () => home, goto: async () => {}, close: async () => {},
    locator: () => ({ evaluateAll: async () => [account] }),
  });
  const reader = {
    async goto(target) {
      if (target === job.identity) state.reads++;
      this.target = target;
      return {ok: () => true};
    },
    url() { return this.target; },
    locator(selector) {
      return selector === 'h1'
        ? {...control(), evaluate: async () => ({title: job.headline, author: job.identity, text: job.content})}
        : {...control(), waitFor: async () => { if (state.reads <= lag) throw Error('not listed'); },
          evaluateAll: async () => state.reads <= lag ? [] : [{href: url, title: job.headline, salon: cardSalon}]};
    },
  };
  const context = {
    pages: () => state.closed ? [] : [page],
    newPage: async () => { await recheck?.(); return profile(second); },
    browser: () => ({newContext: async () => ({
      newPage: async () => reader,
      close: async () => { state.closed = true; state.checks++; },
    })}),
  };
  // Optional offline editor exercises actual Playwright locators, while all
  // identity checks and public readbacks still use the in-memory doubles.
  const page = editor ? new Proxy(editor, {get(target, key) {
    if (key === 'context') return () => context;
    const value = target[key];
    return typeof value === 'function' ? value.bind(target) : value;
  }}) : {
    url: () => state.current || home, context: () => context, isClosed: () => !!state.closed,
    locator(selector) {
      if (selector.includes('/user/')) return profile(identity).locator();
      if (selector.includes('ProseMirror')) return state.body;
      if (selector.includes('標題')) return state.title;
      return this;
    },
    filter() { return this; },
    getByText: () => none,
    getByRole(role, {name}) {
      if (role === 'button') {
        if (name.test('創作')) return control();
        if (name.test('文章')) return {...control(), click: async () => {state.current = home + 'editor';}};
        if (name.test('公開發佈')) return {...control(), click: async () => {
          state.clicks++;
          state.current = url;
          if (uncertain) throw Error('timeout after submission');
        }};
      }
      if (role === 'combobox') return control(name.test('沙龍') ? salon : job.category);
      if (role === 'radio' && name.test('免費公開')) return control();
      return none;
    },
  };
  state.run = (tag = '') => publish(page, tag ? {...job, tag} : job, text => {
    state.reports.push(text);
    if (!editor && !state.clicks) state.closed = true;
  });
  return state;
}

test('identification ignores article authors, arbitrary profiles and ambiguous account menus', async () => {
  const page = {
    url: () => home + 'user/stranger',
    locator: () => ({
      evaluateAll: async fn => fn([{ closest: () => true, getAttribute: () => '/user/stranger' }]),
      getByRole: () => control('', 0), getByText: () => control('', 0), locator: () => control('', 0),
    }),
  };
  assert.equal(await identify(page), '');
  page.locator = () => ({evaluateAll: async () => ['/user/a', '/user/b']});
  assert.equal(await identify(page), '');
  page.locator = () => ({evaluateAll: async () => ['/user/account-a']});
  assert.equal(await identify(page), job.identity);
  page.url = () => 'https://vocus.cc.example.com/';
  assert.equal(await identify(page), '');
});

test('unverified identity, changed session, or wrong salon cannot submit', async () => {
  for (const args of [{identity: '/user/b'}, {second: '/user/b'}, {salon: '其他沙龍'}]) {
    const state = fixture(args);
    const result = await state.run();
    assert.notEqual(result.state, 'published');
    assert.equal(state.clicks, 0);
    assert.equal(result.url, '');
  }
});

test('unsupported jobs stop before touching a page', async () => {
  for (const changes of [{manual:true}, {platform:'medium'}, {operation:'update'}, {target:url}]) {
    assert.equal((await publish(null, {...job,...changes})).state, 'failed');
  }
});

test('a selected tag must be a single short plain keyword', async () => {
  for (const tag of [null, 0, ['標籤'], '兩個 標籤', '#關鍵字', 'a\nb', '___', 'a'.repeat(31)]) {
    const result = await publish(null, {...job, tag});
    assert.equal(result.state, 'failed');
    assert.match(result.message, /標籤/);
  }
});

test('never overwrites a non-empty editor', async () => {
  const state = fixture({body: '舊稿'});
  assert.equal((await state.run()).state, 'failed');
  assert.equal(state.title.value, '');
  assert.equal(state.body.value, '舊稿');
  assert.equal(state.clicks, 0);
});

test('fills the article once, checks the anonymous profile and verifies the permalink', async () => {
  const state = fixture();
  const result = await state.run();
  assert.equal(result.state, 'published');
  assert.equal(result.url, url);
  assert.equal(state.title.value, job.headline);
  assert.equal(state.body.value, job.content);
  assert.equal(state.checks, 1);
  assert.equal(state.clicks, 1);
});

test('an uncertain click is not retried and an unrelated profile card stays pending', async () => {
  const state = fixture({uncertain: true, cardSalon: '另一沙龍'});
  const result = await state.run();
  assert.equal(result.state, 'pending');
  assert.equal(state.clicks, 1);
  assert.equal(result.url, '');
  assert.match(state.reports.join(''), /勿重複/);
});

test('Vocus only rechecks the public listing when propagation is delayed, including after a click timeout', async () => {
  for (const lag of [2, 3]) {
    const state = fixture({lag, uncertain: true});
    const result = await state.run();
    assert.equal(result.state, lag === 2 ? 'published' : 'pending');
    assert.equal(result.url, lag === 2 ? url : '');
    assert.equal(state.reads, 3);
    assert.equal(state.checks, 1);
    assert.equal(state.clicks, 1);
  }
});

test('offline editor confirms one selected chip before sending and refuses ambiguous settings', async t => {
  let browser;
  try {
    const {chromium} = require('playwright-core');
    browser = await chromium.launch({channel:'chrome', headless:true, chromiumSandbox:true});
  } catch (error) {
    if (error.code === 'MODULE_NOT_FOUND' || /not found|doesn.t exist/.test(error.message)) return t.skip('requires Chrome');
    throw error;
  }
  t.after(() => browser.close());
  const ctx = await browser.newContext({offline:true, serviceWorkers:'block'});
  const tag = '練習文章';
  const chip = '<span class="chip">#' + tag + '<button type="button" aria-label="移除關鍵字">×</button></span>';
  const field = '<input aria-label="關鍵字 (Tag)" onkeydown="if (event.key===\'Enter\') addTag(this)">';
  const add = '<button type="button" onclick="addTag(this.previousElementSibling)">新增關鍵字</button>';
  let html;
  await ctx.route('**/*', route => route.request().url() === home
    ? route.fulfill({contentType:'text/html; charset=utf-8', body:html}) : route.abort());
  const editor = await ctx.newPage();
  async function run(box, {clear=false, form=false, reject=false}={}) {
    html = '<nav><a href="/user/account-a">我的個人頁面</a><button>創作</button>' +
      '<button onclick="document.querySelector(\'main\').hidden=false">寫文章</button></nav>' +
      '<main hidden><input placeholder="標題"><textarea placeholder="內文"></textarea><section>' +
      '<select aria-label="沙龍"><option>我的沙龍</option></select>' +
      '<select aria-label="分類"><option>學習</option></select>' +
      '<label><input type="radio" checked>免費公開</label>' +
      (form ? '<form onsubmit="sent++;return false">' : '') +
      '<div role="group">' + box + '</div>' + (form ? '</form>' : '') +
      '<button onclick="sent++;history.pushState({},\'\',\'' + url + '\')">公開發佈</button>' +
      '</section></main><script>let sent=0, added=[];function addTag(field){added.push(field.value);' +
      (reject ? '' : 'field.insertAdjacentHTML("beforebegin",\'<span class="chip" aria-selected="true">#\'+field.value+\'</span>\');field.value="";') +
      '}</script>';
    await editor.goto(home);
    const recheck = clear ? () => editor.locator('.chip').evaluate(node => node.remove()) : null;
    const result = await fixture({editor, recheck}).run(tag);
    return {result, ...await editor.evaluate(() => ({sent, added}))};
  }
  for (const [box, options, expected] of [[field, {}, [tag]], [field + add, {form:true}, [tag]], [chip + field, {}, []]]) {
    const {result, sent, added} = await run(box, options);
    assert.equal(result.state, 'published', JSON.stringify(result));
    assert.equal(sent, 1);
    assert.deepEqual(added, expected);
  }
  for (const [box, options] of [[''], [field + field], [chip + chip + field], [field, {form:true}],
      [field, {clear:true}], ['<input aria-label="搜尋關鍵字" placeholder="關鍵字">'],
      ['<span class="chip">' + tag + '</span><div role="listbox">' + chip + '</div>' + field, {reject:true}]]) {
    const {result, sent} = await run(box, options);
    assert.equal(result.state, 'failed', box);
    assert.match(result.message, /關鍵字/);
    assert.equal(sent, 0);
  }
});
