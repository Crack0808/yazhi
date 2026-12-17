'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {runInNewContext} = require('node:vm');

const script = readFileSync(require.resolve('../serpwatch/static/domains.js'), 'utf8');

function scope(nodes) {
  return Object.assign(new EventTarget(), {querySelector: selector => nodes[selector] ?? null});
}

function mount(page, sidebar = {}) {
  const document = scope(sidebar);
  document.getElementById = id => id === 'content' ? page : null;
  runInNewContext(script, {document, window: new EventTarget()});
}

test('文章切換類型與修改內文只更新自己的提示與字數', () => {
  const tip = {}, count = {}, sidebar = {textContent: '側邊欄'};
  const editor = scope({'[data-count]': count});
  const fields = editor.elements = {
    kind: {value: 'long'}, body: {value: ' 文📚 '},
    site_id: {selectedOptions: [{dataset: {version: '7'}}]}, site_version: {},
  };
  const writing = scope({'.editor form': editor, '.guide [data-tip]': tip});
  const page = scope({'.writing': writing, '[data-tip]': sidebar, '[data-count]': sidebar});
  mount(page, {'[data-tip]': sidebar, '[data-count]': sidebar, '.editor form': editor});
  assert.match(tip.textContent, /^長文/);
  assert.match(count.textContent, /^2 字/);
  assert.equal(fields.site_version.value, '7');

  fields.kind.value = 'short';
  fields.site_id.selectedOptions = [];
  editor.dispatchEvent(new Event('change'));
  fields.body.value = '短文。';
  editor.dispatchEvent(new Event('input'));
  assert.match(tip.textContent, /^短文/);
  assert.match(count.textContent, /^3 字/);
  assert.equal(fields.site_version.value, '');
  assert.equal(sidebar.textContent, '側邊欄');
});

test('追蹤網域的輸入提示只隨主內容區的勾選狀態改變', () => {
  function checkbox() {
    const input = new EventTarget();
    input.form = {elements: {domains: {placeholder: '完整網域'}}};
    input.checked = true;
    return input;
  }
  const variants = checkbox(), sidebar = checkbox();
  mount(scope({'input[name=variants]': variants}), {'input[name=variants]': sidebar, '[name=variants]': sidebar});
  assert.match(variants.form.elements.domains.placeholder, /英數名稱/);
  assert.equal(sidebar.form.elements.domains.placeholder, '完整網域');
  variants.checked = false;
  variants.dispatchEvent(new Event('change'));
  assert.equal(variants.form.elements.domains.placeholder, '完整網域');
});
