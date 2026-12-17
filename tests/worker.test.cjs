'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {run} = require('../serpwatch/browser/worker.cjs');
const {canonical} = require('../serpwatch/browser/vocus.cjs');

const home = 'https://vocus.cc/';
const identity = home + 'user/editor-a';
const login = {action: 'login', platform: 'vocus', profile: '/mock/account-a'};
const article = {...login, action: 'publish', operation:'create', identity, salon: '創作空間', headline: '標題', content: '內文'};
const published = {state: 'published', url: home + 'article/6b0698b1fd8978000197ff49', message: '已確認'};

// Drive worker.run entirely through its injected launch, adapter and report functions.
function fixture({noTabs = false, error = '', result = published} = {}) {
  const trace = {launch: [], goto: [], identifies: [], posts: [], messages: [], closes: 0};
  const simulate = stage => { if (stage === error) throw Error('secret error details'); };
  const page = {
    url: () => home,
    async goto(url) { trace.goto.push(url); simulate('navigation'); },
  };
  const outside = {url: () => 'https://vocus.cc.invalid/user/other'};
  let tabs = noTabs ? [] : [page, outside];
  const ctx = {
    pages: () => [...tabs],
    async newPage() { tabs = [page]; return page; },
    async close() { trace.closes++; simulate('close'); },
  };
  async function launch(path, options) {
    trace.launch.push({path, options});
    simulate('launch');
    return ctx;
  }
  const adapter = {
    canonical,
    async identify(candidate) {
      trace.identifies.push(candidate);
      simulate('identify');
      return identity;
    },
    async publish(source, job, report) {
      trace.posts.push({source, job});
      report('正在核對發佈結果');
      simulate('publish');
      return result;
    },
  };
  return {trace, page, run: job => run(job, launch, adapter, message => trace.messages.push(message))};
}

test('login uses the requested profile, a visible sandboxed Chrome and only the official tab', async () => {
  const mock = fixture();
  assert.deepEqual(await mock.run(login), {state: 'connected', identity});
  const {trace} = mock;
  assert.equal(trace.launch.length, 1);
  const [{path, options}] = trace.launch;
  assert.equal(path, login.profile);
  assert.equal(options.channel, 'chrome');
  assert.equal(options.headless, false);
  assert.equal(options.chromiumSandbox, true);
  assert.deepEqual(trace.goto, [home + 'login']);
  assert.deepEqual(trace.identifies, [mock.page]);
  assert.equal(trace.posts.length, 0);
  assert.equal(trace.closes, 1);
});

test('login navigates to the official login page even with no previous tab', async () => {
  const mock = fixture({noTabs: true});
  const result = await mock.run(login);
  assert.equal(result.state, 'connected');
  assert.deepEqual(mock.trace.goto, [home + 'login']);
  assert.equal(mock.trace.closes, 1);
});

test('relogin or publish under the wrong account and unbound publication all require reauthentication', async () => {
  for (const job of [{...login, identity: home + 'user/b'}, {...article, identity: home + 'user/b'},
    {...article, identity: ''}]) {
    const mock = fixture();
    const result = await mock.run(job);
    assert.equal(result.state, 'failed');
    assert.equal(result.reauth, true);
    assert.equal(mock.trace.posts.length, 0);
    // An unbound publish request is refused before a browser is opened.
    assert.equal(mock.trace.launch.length, job.identity ? 1 : 0);
    assert.equal(mock.trace.closes, mock.trace.launch.length);
  }
});

test('publishing calls the adapter once, forwards progress and preserves every result on cleanup', async () => {
  for (const result of [published, {state: 'pending', url: '', message: '待確認'},
    {state: 'failed', url: '', message: '未發佈'}]) {
    const mock = fixture({result, error: 'close'});
    assert.deepEqual(await mock.run(article), result);
    assert.equal(mock.trace.launch[0].options.headless, true);
    assert.equal(mock.trace.launch[0].options.chromiumSandbox, true);
    assert.deepEqual(mock.trace.posts, [{source: mock.page, job: article}]);
    assert.equal(mock.trace.messages.at(-1), '正在核對發佈結果');
    assert.equal(mock.trace.closes, 1);
  }
});

test('no browser is launched for updates, manual sessions or non-automatic platforms', async () => {
  for (const changes of [{manual:true}, {update:true}, {target:published.url}, {operation:'update'},
    {operation:undefined}, {target_url:published.url}, {platform:'medium'}, {platform:'104'}, {platform:undefined}]) {
    const mock = fixture();
    assert.equal((await mock.run({...article, ...changes})).state, 'failed');
    assert.deepEqual(mock.trace.launch, []);
    assert.deepEqual(mock.trace.posts, []);
  }
});

test('errors before publishing are failures, errors during publishing remain pending without retry', async () => {
  for (const error of ['launch', 'navigation', 'identify', 'publish']) {
    const mock = fixture({error});
    const result = await mock.run(article);
    assert.equal(result.state, error === 'publish' ? 'pending' : 'failed');
    assert.doesNotMatch(JSON.stringify(result), /secret error details/);
    assert.equal(mock.trace.posts.length, error === 'publish' ? 1 : 0);
    assert.equal(mock.trace.closes, error === 'launch' ? 0 : 1);
  }
});

test('rejects unsupported actions before opening a profile', async () => {
  const mock = fixture();
  assert.equal((await mock.run({...login, action: 'delete'})).state, 'failed');
  assert.equal(mock.trace.launch.length, 0);
});
