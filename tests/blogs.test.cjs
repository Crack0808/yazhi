'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {openLogin, identify, publish, profile, permalink} = require('../serpwatch/browser/blogs.cjs');

const home = {medium: 'https://medium.com/', pixnet: 'https://www.pixnet.net/'};
const panel = 'https://panel.pixnet.tw/';
const medium = {platform: 'medium', operation: 'create', identity: 'https://medium.com/@writer', headline: '標題', content: '第一段\n第二段'};
const pixnet = {...medium, platform: 'pixnet', identity: 'https://writer.pixnet.net/blog'};
const story = medium.identity + '/first-post-123456abcdef';
const post = pixnet.identity + '/posts/857885819120267828';

test('normalizes profile URLs and rejects off-site, administrative and article URLs', () => {
  assert.equal(profile('https://writer.medium.com/', 'medium'), medium.identity);
  assert.equal(profile(medium.identity + '?source=profile', 'medium'), medium.identity);
  assert.equal(profile(pixnet.identity + '/', 'pixnet'), pixnet.identity);
  for (const href of ['https://help.medium.com/', 'https://www.pixnet.net/blog', story, post,
    'https://writer.pixnet.net.evil.test/blog', 'https://medium.com@evil.test/@writer',
    'https://medium.com/p/../@writer', 'http://medium.com/@writer', panel]) {
    for (const job of [medium, pixnet]) assert.equal(profile(href, job.platform), '');
  }
});

test('only personal, public URL patterns belonging to the requested account qualify', () => {
  assert.equal(permalink(story + '?source=profile', medium), story);
  assert.equal(permalink(post, pixnet), post);
  for (const path of [post, post.replace('/posts/', '/post/')]) {
    assert.equal(permalink(path, pixnet), path);
    assert.equal(permalink(path + '-%E5%AD%B8%E7%BF%92/', pixnet), path + '-%E5%AD%B8%E7%BF%92');
    for (const suffix of ['-', '-a/b', '-%2fedit', '-%3Fpreview', '-%23admin', '-%zz']) {
      assert.equal(permalink(path + suffix, pixnet), '');
    }
  }
  const subdomain = 'https://writer.medium.com/%E5%AD%B8%E7%BF%92-123456abcdef';
  assert.equal(permalink(subdomain, medium), subdomain);
  for (const href of [story + '/edit', story + '?sk=token', post + '?preview=1', post + '#preview',
    post.replace('writer', 'reader'), story.replace('@writer', '@reader'), panel + 'posts/123',
    'https://medium.com/p/123456abcdef/edit', 'https://other.medium.com/post-123456abcdef']) {
    for (const job of [medium, pixnet]) assert.equal(permalink(href, job), '');
  }
});

// Small visible-control doubles. No browser process, account or network.
function control(value = '', count = 1) {
  return {
    value, count: async () => count, filter() { return this; }, first() { return this; },
    or(other) { return count ? this : other; }, waitFor: async () => {},
    isEnabled: async () => true, getAttribute: async () => null, click: async () => {},
    evaluate(fn) { return fn(this); }, async fill(text) { this.value = text; },
    blur: async () => {}, locator: () => control('', 0),
  };
}

test('login clicks only the unique official control and never follows an external login link', async () => {
  for (const job of [medium, pixnet]) {
    for (const [count, href, expected] of [[1, '/login', 1], [2, null, 0], [1, 'https://external.test/', 0]]) {
      let clicks = 0;
      const page = {
        url: () => home[job.platform], isClosed: () => false,
        getByRole: (role, {name}) => ({
          ...control('', name.test(job.platform === 'medium' ? 'Sign in' : '登入') ? count : 0),
          getAttribute: async () => href, click: async () => { clicks++; },
        }),
      };
      await openLogin(page, job);
      assert.equal(clicks, expected);
    }
  }
});

test('Medium identifies via /me in an isolated tab and leaves the original page untouched', async () => {
  const visits = [];
  const probe = {
    goto: async url => { visits.push(url); return {ok: () => true}; },
    url: () => medium.identity, close: async () => { visits.push('close'); },
  };
  const page = {
    url: () => home.medium, isClosed: () => false,
    context: () => ({newPage: async () => probe}),
    locator: () => control('', 0), getByText: () => control('', 0),
  };
  assert.equal(await identify(page, medium), medium.identity);
  assert.deepEqual(visits, [home.medium + 'me', 'close']);
  page.url = () => medium.identity.replace('medium.com', 'medium.com.invalid');
  assert.equal(await identify(page, medium), '');
  assert.equal(visits.length, 2);
});

test('PIXNET distinguishes the owner account menu from a public article or ambiguous links', async () => {
  const menu = {matches: () => false, innerText: '我的部落格\n後台\n帳號設定'};
  const link = {closest: () => null, getAttribute: () => null, innerText: '部落格', href: pixnet.identity, parentElement: menu};
  let links = [link];
  const page = {
    url: () => home.pixnet, isClosed: () => false,
    locator: () => ({evaluateAll: (fn, panel) => fn(links, panel)}), getByRole: () => control(),
  };
  assert.equal(await identify(page, pixnet), pixnet.identity);
  links = [{...link, closest: () => true}];
  assert.equal(await identify(page, pixnet), '');
  links = [link, {...link, href: 'https://other.pixnet.net/blog'}];
  assert.equal(await identify(page, pixnet), '');
});

function fixture(job, {owner = job.identity, content = '', privacy = '私密', listed = true, timeout = false,
    lag = 0, listedURL = post, resultURL = post, redirected = resultURL} = {}) {
  const state = {visits: [], notices: [], title: control(), body: control(content), submits: 0, verifies: 0, reads: 0};
  const none = control('', 0);
  const access = Object.assign(control(privacy), {
    tagName: 'SELECT', getByRole: () => control(), async selectOption({label}) { this.value = label; },
  });
  const reader = {
    async goto(url) {
      if (url === job.identity) state.reads++;
      this.current = url === resultURL ? redirected : url;
      return {ok: () => true};
    },
    url() { return this.current; },
    locator: () => ({...control(), waitFor: async () => {
      if (!listed || state.reads <= lag) throw Error('not listed');
    }, evaluateAll: async () => listed && state.reads > lag ? [listedURL, story] : []}),
    getByRole: () => ({...control(), evaluate: async () => job.content}),
  };
  const context = {
    pages: () => state.closed ? [] : [page],
    browser: () => ({newContext: async () => ({
      newPage: async () => reader, close: async () => { state.verifies++; state.closed = true; },
    })}),
  };
  const page = {
    url: () => state.url || home[job.platform], context: () => context, isClosed: () => !!state.closed,
    async goto(url) { state.visits.push(url); state.url = url; },
    locator(selector) {
      if (selector.includes('.pixnet.net/blog')) return {evaluateAll: async () => [owner]};
      if (selector.includes('標題')) return state.title;
      if (selector.includes('ProseMirror')) return state.body;
      return none;
    },
    getByRole(role, {name}) {
      if (role === 'button' && name.test('新增文章'))
        return {...control(), click: async () => { state.url = panel + 'posts/new'; }};
      if (role === 'combobox' && name.test('文章閱讀權限')) return access;
      if (role === 'button' && name.test('發布')) return {...control(), click: async () => {
        state.submits++;
        state.url = resultURL;
        if (timeout) throw Error('ambiguous submission');
      }};
      return none;
    },
  };
  state.run = () => publish(page, job, message => {
    state.notices.push(message);
    if (message.startsWith('已填入')) return;
    if (!state.submits || timeout) state.closed = true;
  });
  state.access = access;
  return state;
}

test('manual confirmation cannot open an editor or submit', async () => {
  for (const job of [medium, pixnet]) {
    const state = fixture({...job, manual: true, identity: ''});
    assert.equal((await state.run()).state, 'failed');
    assert.deepEqual(state.visits, []);
    assert.equal(state.title.value, '');
    assert.equal(state.body.value, '');
    assert.equal(state.submits, 0);
    assert.equal(state.verifies, 0);
  }
});

test('Medium and existing article targets never open an editor', async () => {
  for (const job of [medium, {...pixnet, operation:'update'}, {...pixnet, target:post}]) {
    const state = fixture(job);
    assert.equal((await state.run()).state, 'failed');
    assert.deepEqual(state.visits, []);
    assert.equal(state.submits, 0);
    assert.equal(state.verifies, 0);
  }
});

test('PIXNET checks the blog and blank editor before filling, verifies privacy and submits once', async () => {
  const state = fixture(pixnet);
  assert.equal((await state.run()).url, post);
  assert.equal(state.title.value, pixnet.headline);
  assert.equal(state.body.value, pixnet.content);
  assert.equal(state.access.value, '公開');
  assert.equal(state.submits, 1);
  assert.equal(state.verifies, 1);
});

test('PIXNET will not overwrite a draft, send to the wrong blog, or replace a protected permission', async () => {
  for (const args of [{owner: 'https://other.pixnet.net/blog'}, {content: '舊稿'}, {privacy: '密碼保護'}]) {
    const state = fixture(pixnet, args);
    assert.equal((await state.run()).state, 'failed');
    assert.equal(state.submits, 0);
    if (!args.privacy) assert.equal(state.title.value, '');
    if (args.content) assert.equal(state.body.value, args.content);
  }
});

test('an ambiguous submission and an unlisted page are never confirmed or automatically retried', async () => {
  for (const options of [{timeout: true}, {listed: false}]) {
    const state = fixture(pixnet, options);
    assert.equal((await state.run()).state, 'pending');
    assert.equal(state.submits, 1);
  }
});

test('PIXNET follows a validated legacy permalink and checks a delayed listing without another submission', async () => {
  const resultURL = post.replace('/posts/', '/post/') + '-story';
  const state = fixture(pixnet, {lag: 2, resultURL, redirected: post});
  const result = await state.run();
  assert.equal(result.state, 'published');
  assert.equal(result.url, post);
  assert.equal(state.reads, 3);
  assert.equal(state.submits, 1);
  assert.equal(state.verifies, 1);
});

test('PIXNET rejects listings and redirects of a different article or owner', async () => {
  for (const url of [post + '0', post.replace('writer', 'other')]) {
    for (const options of [{listedURL: url}, {redirected: url}]) {
      const state = fixture(pixnet, options);
      const result = await state.run();
      assert.equal(result.state, 'pending');
      assert.equal(result.url, '');
      assert.equal(state.reads, options.listedURL ? 3 : 1);
      assert.equal(state.submits, 1);
    }
  }
});
