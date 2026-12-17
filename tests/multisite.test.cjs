'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const sites = require('../serpwatch/browser/platforms.json');
const {run, official} = require('../serpwatch/browser/worker.cjs');
const {draftHtml} = require('../serpwatch/browser/draft.cjs');

function fake(platform) {
  let url, closed = 0, draft;
  const tab = {
    goto: async target => { url = target; },
    url: () => url, bringToFront: async () => {}
  };
  const ctx = {
    pages: () => [tab], close: async () => {closed++},
    newPage: async () => ({url: () => 'about:blank', setContent: async html => { draft = html; }})
  };
  const control = {ready() {control.finished = true;}};
  const adapter = {identify: async () => '', publish: async () => ({state:'published',url:'https://example.org'})};
  return {
    control,
    run: fields => run({platform,profile:'/tmp/unused',...fields}, async () => ctx, adapter, () => {}, control),
    result: () => ({url, closed, draft})
  };
}

test('each platform opens its own login page, identity-free confirmation is restricted', async () => {
  assert.equal(Object.keys(sites).length, 15);
  for (const [platform, site] of Object.entries(sites)) {
    const mock = fake(platform);
    mock.control.finished = true;
    if (site.permission) {
      assert.equal((await mock.run({action:'login'})).state, 'failed');
      assert.equal(mock.result().url, undefined);
    }
    const login = site.permission ? {action:'login',permitted:true} : {action:'login'};
    const result = await mock.run(login);
    assert.equal(mock.result().url, site.login);
    assert.equal(mock.result().closed, 1);
    assert.equal(result.state, site.verified_login ? 'failed' : 'manual');
    const bound = fake(platform);
    bound.control.finished = true;
    assert.equal((await bound.run({...login,identity:'original'})).state, 'failed');
  }
});

test('manual accounts never open a browser or draft for publication', async () => {
  for (const platform of Object.keys(sites)) {
    const mock = fake(platform);
    const result = await mock.run({action:'publish', operation:'create', manual:true, headline:'標題',content:'正文'});
    assert.equal(result.state, 'failed');
    assert.equal(mock.result().url, undefined);
    assert.equal(mock.result().draft, undefined);
    assert.equal(mock.result().closed, 0);
  }
});

test('draft cannot inject HTML or auto-send text; only the intended platforms offer share links', () => {
  for (const platform of Object.keys(sites)) {
    const html = draftHtml({platform, alias:'</h1><img>', headline:'</textarea><script>', content:'<iframe>'});
    assert.equal((html.match(/<script>/g)||[]).length, 1);
    assert.doesNotMatch(html, /<img>|<iframe>|<a href=/);
    assert.equal(html.includes('id="intent"'), ['x','threads'].includes(platform));
    assert.doesNotThrow(() => new Function(html.split('<script>')[1].split('</script>')[0]));
  }
});

test('official pages exclude other sites and embedded credentials', () => {
  assert.equal(official(sites.x, sites.x.home), true);
  for (const url of ['https://x.com.example.org/profile', 'https://u:p@x.com/test', 'https://medium.com/', 'http://x.com/'])
    assert.equal(official(sites.x, url), false);
});

