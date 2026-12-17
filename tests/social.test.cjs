'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {identify, publish} = require('../serpwatch/browser/social.cjs');
const sites = require('../serpwatch/browser/platforms.json');

const identities = {
  facebook: 'https://www.facebook.com/editor.team',
  instagram: 'https://www.instagram.com/editor.team',
  threads: 'https://www.threads.com/@editor.team',
  x: 'https://x.com/editor_team',
  linkedin: 'https://www.linkedin.com/in/editor-team/',
};
const job = {headline:'內部稿件', content:'尚在編輯中的文字'};

// Only the visible navigation and owner controls are represented. No browser,
// credentials, remote traffic, clipboard, or writable controls in these tests.
function node(href, name = 'Profile', zone = 'nav', role = 'link') {
  return {
    href, name, role, zone,
    matches: selector => selector === 'a[href]' ? !!href : zone === 'x-shortcut',
    closest(selector) { return selector.split(',').includes(this.zone); },
    querySelector: () => zone === 'icon',
    getAttribute: key => key === 'href' ? href : null,
  };
}

function locator(nodes) {
  return {
    nodes,
    filter: () => locator(nodes.filter(n => !n.hidden)),
    or: other => locator([...new Set([...nodes, ...other.nodes])]),
    evaluateAll: (fn, arg) => fn(nodes, arg),
  };
}

function fixture(platform, links = [], editors = []) {
  const state = {url:sites[platform].home, visits:[], reports:[], tabs:[]};
  const role = nodes => (type, {name}) => locator(nodes.filter(n => n.role === type && name.test(n.name)));
  state.page = {
    url: () => state.url,
    getByRole: role(links),
    locator: selector => selector.includes('AppTabBar_Profile_Link')
      ? locator(links.filter(n => n.zone === 'x-shortcut')) : {getByRole:role(editors)},
    goto: async url => { state.visits.push(url); state.url = url; },
    context: () => ({pages: () => state.tabs}),
  };
  state.read = () => identify(state.page, {platform});
  state.run = (options = {}) => publish(state.page, {...job, platform, ...options}, text => state.reports.push(text));
  return state;
}

test('recognizes only canonical personal links on the five official sites', async () => {
  for (const [platform, expected] of Object.entries(identities)) {
    const name = platform === 'linkedin' ? '查看個人檔案' : 'Profile';
    const href = new URL(expected).pathname.replace(/\/$/, '') + '/?ref=nav';
    const page = fixture(platform, [node(href, name), node(expected, name)]);
    assert.equal(await page.read(), expected);
    assert.deepEqual(page.visits, []);
  }
  assert.equal(await fixture('facebook', [node('/profile.php?id=234&ref=menu', 'Your profile')]).read(),
    'https://www.facebook.com/profile.php?id=234');
  assert.equal(await fixture('linkedin', [node('/in/編輯/', 'View Profile')]).read(),
    'https://www.linkedin.com/in/%E7%B7%A8%E8%BC%AF/');
  assert.equal(await fixture('x', [node('/editor_team', '', 'x-shortcut')]).read(), identities.x);
  assert.equal(await fixture('threads', [node('/@editor.team', '個人檔案', 'icon')]).read(), identities.threads);
  const avatar = node('/editor.team/', "editor.team's profile picture Profile", 'icon');
  assert.equal(await fixture('instagram', [avatar]).read(), identities.instagram);
});

test('a profile URL alone, a byline, or an ambiguous menu cannot identify an account', async () => {
  for (const [platform, href] of Object.entries(identities)) {
    const state = fixture(platform, [node(href, 'Profile', 'article'), node(href, 'Profile', 'main'),
      node(href, '編輯部'), {...node(href), hidden:true}]);
    state.url = href;
    assert.equal(await state.read(), '');
  }
  assert.equal(await fixture('x', [node('/editor_a'), node('/editor_b')]).read(), '');
  const conflict = fixture('instagram', [node('/editor_a')], [node('/accounts/edit/', 'Edit profile')]);
  conflict.url = 'https://www.instagram.com/editor_b/';
  assert.equal(await conflict.read(), '');
});

test('profile owner edit controls must belong to the current profile', async () => {
  for (const [platform, control] of Object.entries({
    facebook:node(null, '編輯個人資料', 'header', 'button'),
    instagram:node('/accounts/edit/', 'Edit Profile'),
    linkedin:node('/in/editor-team/edit/intro/', 'Edit intro'),
    x:node('/settings/profile', 'Edit profile'),
    threads:node(null, '編輯個人檔案', 'header', 'button'),
  })) {
    const state = fixture(platform, [], [control]);
    state.url = identities[platform];
    assert.equal(await state.read(), identities[platform]);
    control.zone = 'article';
    assert.equal(await state.read(), '');
  }
  for (const target of ['/in/other/edit/intro/', 'https://other.example/in/editor-team/edit/intro/']) {
    const state = fixture('linkedin', [], [node(target, 'Edit intro')]);
    state.url = identities.linkedin;
    assert.equal(await state.read(), '');
  }
});

test('rejects lookalike origins, malformed links, non-profile routes and changing pages', async () => {
  const state = fixture('x', [node('/editor_team')]);
  for (const url of ['https://x.com.evil.example/', 'http://x.com/', 'https://other@x.com/', 'https://@x.com/',
    'https://x.com:9000/']) {
    state.url = url;
    assert.equal(await state.read(), '');
  }
  for (const [platform, paths] of Object.entries({
    facebook:['/profile.php?id=1&id=2', '/profile.php?id=bad', '/me', '/login.php', '/groups'],
    instagram:['/accounts/', '/p/shortcode/', '/a/../b', 'https://www.instagram.com.example/user'],
    threads:['/post/shortcode', '/@a/post/xx', '/login', '//www.threads.com/@other'],
    linkedin:['/company/org/', '/in/%2Fedit/', '/in/%ff/', '/feed/update/urn:li:activity:123/'],
    x:['/home', '/editor/status/7', '/i/flow/login', 'https://x.com@evil.example/editor'],
  })) {
    for (const href of paths) assert.equal(await fixture(platform, [node(href)]).read(), '', href);
  }
  let calls = 0;
  state.page.url = () => ++calls === 1 ? sites.x.home : 'https://other.example/';
  assert.equal(await state.read(), '');
});

test('verified handoff leaves each homepage intact and never sends text or claims success', async () => {
  for (const [platform, identity] of Object.entries(identities)) {
    const state = fixture(platform, [node(identity)]);
    const result = await state.run({identity});
    if (sites[platform].adapter !== 'social') {
      assert.equal(result.state, 'failed');
      assert.deepEqual(state.reports, []);
      continue;
    }
    assert.equal(result.state, 'pending');
    assert.equal(result.url, '');
    assert.deepEqual(state.visits, []);
    assert.match(state.reports[0], /公開貼文網址/);
    assert.ok(!JSON.stringify([state.reports, result]).includes(job.content));
  }
});

test('manual handoff only opens the official site and handles mismatched or missing accounts safely', async () => {
  for (const platform of Object.keys(identities)) {
    const state = fixture(platform);
    state.url = sites[platform].login;
    if (sites[platform].adapter !== 'social') {
      assert.equal((await state.run({manual:true})).state, 'failed');
      assert.deepEqual(state.visits, []);
      continue;
    }
    const missing = await state.run();
    assert.equal(missing.state, 'failed');
    assert.equal(missing.reauth, true);
    assert.deepEqual(state.visits, []);
    assert.equal((await state.run({manual:true})).state, 'pending');
    assert.deepEqual(state.visits, [sites[platform].home]);
  }
  const state = fixture('x', [node('/another')]);
  assert.equal((await state.run({identity:identities.x})).state, 'failed');
  assert.deepEqual(state.visits, []);
  assert.deepEqual(state.reports, []);
});

test('does not follow an unexpected offsite redirect or leak a navigation error', async () => {
  const state = fixture('linkedin');
  state.url = sites.linkedin.login;
  state.page.goto = async () => { state.url = 'https://other.example/'; };
  assert.equal((await state.run({manual:true})).state, 'failed');
  state.page.goto = async () => { throw Error('sensitive'); };
  const failure = await state.run({manual:true});
  assert.equal(failure.state, 'failed');
  assert.doesNotMatch(failure.message, /sensitive/);
  assert.equal((await state.run({platform:'unknown', manual:true})).state, 'failed');
});

test('waits for another official tab but leaves promptly when only the draft remains', async () => {
  const state = fixture('x');
  const draft = {url: () => 'about:blank'};
  const other = {url: () => 'https://x.com/intent/tweet'};
  let polls = 0;
  state.page.context = () => ({pages: () => ++polls === 1 ? [other, draft] : [draft]});
  const result = await state.run({manual:true});
  assert.equal(polls, 2);
  assert.equal(result.state, 'pending');
});

test('the seven-minute limit never turns an open composer into a success receipt', async t => {
  const state = fixture('x');
  let polls = 0;
  state.page.context = () => ({pages: () => ++polls === 1 ? [state.page] : []});
  let now = 0;
  t.mock.method(Date, 'now', () => now);
  const result = await publish(state.page, {platform:'x', manual:true}, () => { now = 7 * 60 * 1000; });
  assert.equal(polls, 0);
  assert.equal(result.state, 'pending');
  assert.equal(result.url, '');
});
