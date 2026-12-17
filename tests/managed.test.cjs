'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {identify, publish, update} = require('../serpwatch/browser/managed.cjs');
const sites = require('../serpwatch/browser/platforms.json');
const github = 'https://github.com/owner';
const article = {headline:'新稿件', content:'段落一\n\n段落二'};

// In-memory controls only. The doubles deliberately provide no click,
// clipboard, account storage, browser launch, or submission methods.
function links(rows) {
  return {
    rows,
    or: other => links([...rows, ...other.rows]),
    filter: () => links(rows.filter(row => !row.hidden)),
    evaluateAll: (fn, key) => fn(rows.map(row => ({
      closest: () => row.inArticle,
      getAttribute: attr => row[attr],
      innerText: row.text,
    })), key),
  };
}

function fixture(platform, options = {}) {
  const state = {url:sites[platform].home, visits:[], reports:[], inspections:0};
  const menu = {
    getByRole: (role, {name}) => links((options.links || [])
      .filter(link => role === (link.role || 'link') && name.test(link.name))),
    locator: selector => selector === '#channel-handle'
      ? links(options.handle ? [{text:options.handle}] : [])
      : links(options.avatar ? [{alt:options.avatar}] : []),
  };
  state.page = {
    url: () => state.url,
    goto: async target => { state.visits.push(target); state.url = options.redirect || target; },
    context: () => ({pages: () => []}),
    locator(selector) {
      state.inspections++;
      if (selector.includes('#pt-userpage')) return links(options.personal || []);
      return menu;
    },
  };
  state.report = message => state.reports.push(message);
  state.read = () => identify(state.page, {platform});
  state.run = (extra = {}) => publish(state.page, {platform, ...article, ...extra}, state.report);
  return state;
}

test('GitHub requires a unique account-menu identity on GitHub or Gist', async () => {
  const link = {name:'Your profile', href:'/owner', role:'menuitem'};
  const verified = fixture('github', {links:[link], avatar:'@owner'});
  assert.equal(await verified.read(), github);
  verified.url = sites.github.editor;
  assert.equal(await verified.read(), github);
  for (const options of [{links:[{...link, name:'owner'}]}, {links:[{...link, hidden:true}]},
    {links:[{...link, inArticle:true}]}, {links:[link], avatar:'@another'},
    ...['/settings', '/owner/repo', '/bad--name', 'https://other.example/owner'].map(href => ({links:[{...link, href}]}))]) {
    const empty = fixture('github', options);
    empty.url = github;
    assert.equal(await empty.read(), '');
  }
  verified.url = 'https://github.com.evil.test/';
  assert.equal(await verified.read(), '');
});

test('YouTube accepts the active channel handle or ID, never a video byline', async () => {
  const id = 'https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv';
  assert.equal(await fixture('youtube', {links:[{name:'View your channel', href:id}]}).read(), id);
  assert.equal(await fixture('youtube', {links:[{name:'查看你的頻道', href:'/@editor.team'}]}).read(),
    'https://www.youtube.com/@editor.team');
  assert.equal(await fixture('youtube', {handle:'@中文'}).read(), 'https://www.youtube.com/@%E4%B8%AD%E6%96%87');
  for (const href of ['/channel/UCshort', '/@editor/video', '/@%2Fsecret', '/watch?v=77', '//other.example/@editor']) {
    assert.equal(await fixture('youtube', {links:[{name:'Your channel', href}]}).read(), '');
  }
  assert.equal(await fixture('youtube', {links:[{name:'Video author', href:id}]}).read(), '');
});

test('Wikipedia canonicalizes only the personal toolbar user page, including a new account red link', async () => {
  for (const href of ['/wiki/User:Test_Editor', '/zh-tw/使用者:Test_Editor',
    '/w/index.php?title=User%3ATest+Editor&action=edit&redlink=1']) {
    assert.equal(await fixture('wikipedia', {personal:[{href}]}).read(),
      'https://zh.wikipedia.org/wiki/User:Test_Editor');
  }
  for (const href of ['/wiki/User_talk:Editor', '/wiki/User:Editor/Note', '/wiki/User:Editor%2FNote',
    '/wiki/首頁', '/wiki/Special:UserLogin', 'https://zh.wikipedia.org.evil.test/wiki/User:Editor']) {
    assert.equal(await fixture('wikipedia', {personal:[{href}]}).read(), '');
  }
});

test('enterprise platforms always rely on operator confirmation', async () => {
  for (const platform of ['104', 'press', 'podcast', 'crunchbase']) {
    const state = fixture(platform, {avatar:'@owner'});
    assert.equal(await state.read(), '');
    assert.equal(state.inspections, 0);
  }
});

test('legacy enterprise handoffs never write or submit text', async () => {
  for (const platform of ['104', 'press', 'podcast', 'crunchbase', 'wikipedia']) {
    const state = fixture(platform, {avatar:'@owner'});
    const result = await state.run({manual:true});
    assert.equal(result.state, 'pending', platform);
    assert.equal(result.url, '');
    assert.equal(state.inspections, 0);
    assert.deepEqual(state.visits, []);
    assert.ok(state.reports[0].includes(sites[platform].hint));
    assert.ok(!state.reports[0].includes(article.content));
  }
});

test('YouTube community publishing cannot silently hand off to Studio', async () => {
  const state = fixture('youtube');
  assert.equal((await state.run({manual:true})).state, 'failed');
  assert.deepEqual(state.reports, []);
});

test('GitHub cannot fall back to a manual handoff for either creation or updates', async () => {
  const state = fixture('github', {avatar:'@owner'});
  const target = 'https://gist.github.com/owner/' + 'a'.repeat(32);
  for (const options of [{manual:true}, {identity:github}, {update:true, target, identity:github}]) {
    assert.equal((await state.run(options)).state, 'failed');
  }
  assert.equal((await update(state.page, {platform:'github', target}, state.report)).state, 'failed');
  assert.equal(state.inspections, 0);
  assert.deepEqual(state.visits, []);
  assert.deepEqual(state.reports, []);
});

test('updating an existing URL never navigates or fills even a blank new Gist', async () => {
  for (const platform of Object.keys(sites).filter(p => p !== 'github')) {
    const state = fixture(platform, {avatar:'@owner'});
    const target = sites[platform].home + 'existing';
    state.url = target;
    const result = await update(state.page, {platform, target, ...article}, state.report);
    assert.equal(result.state, 'pending');
    assert.match(state.reports[0], /原始頁面/);
    assert.equal(state.inspections, 0);
    assert.deepEqual(state.visits, []);
  }
});

test('official redirected tabs remain open while the local draft alone cannot delay completion', async () => {
  await Promise.all([['press', 'https://app.prnewswire.com/login/us'],
    ['podcast', 'https://accounts.spotify.com/login']].map(async ([platform, redirect]) => {
    const state = fixture(platform);
    state.url = redirect;
    const draft = {url: () => 'about:blank'};
    let polls = 0;
    state.page.context = () => ({pages: () => ++polls === 1 ? [state.page, draft] : [draft]});
    assert.equal((await state.run({manual:true})).state, 'pending');
    assert.equal(polls, 2);
  }));
});

test('an open management page times out after seven minutes without submitting', async t => {
  const state = fixture('104');
  let now = 0, polls = 0;
  t.mock.method(Date, 'now', () => now);
  state.page.context = () => ({pages: () => ++polls === 1 ? [state.page] : []});
  const result = await publish(state.page, {platform:'104', manual:true}, () => { now += 420000; });
  assert.equal(result.state, 'pending');
  assert.equal(polls, 0);
});
