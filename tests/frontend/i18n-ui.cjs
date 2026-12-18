'use strict';
// 界面语言切换(ui/modules/i18n.js,DR-207)的可执行行为测试:在 node:vm + 最小 DOM 替身里运行真实代码。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const source = fs.readFileSync(path.join(root, 'ui/modules/i18n.js'), 'utf8');

class El {
  constructor(attrs = {}) { this.attrs = {...attrs}; this.textContent = ''; this.classes = new Set(); this.classList = {toggle: (c, on) => (on ? this.classes.add(c) : this.classes.delete(c))}; }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
}
// 只认 [attr] 形式的选择器,够 I18N.apply 用
function page(els) {
  const documentElement = {lang: 'zh'};
  return {documentElement, title: '', querySelectorAll: sel => els.filter(e => e.getAttribute(sel.slice(1, -1)) !== null)};
}
// 每次调用相当于一次新的页面加载:同一个 store 模拟跨加载保留的 localStorage
function load({href = 'http://localhost/#home', store = new Map(), language = 'zh-CN', webdriver = false, els = []} = {}) {
  const events = [], replaced = [];
  const ctx = {
    URL, location: {href}, navigator: {language, webdriver},
    localStorage: {getItem: k => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, String(v))},
    history: {state: null, replaceState: (s, t, url) => { replaced.push(url); ctx.location.href = url; }},
    document: page(els), CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    dispatchEvent: e => events.push(e),
  };
  ctx.window = ctx;
  vm.runInContext(source, vm.createContext(ctx));
  return {I18N: ctx.I18N, tx: ctx.tx, ctx, store, events, replaced};
}

const cases = {
  defaults_follow_the_browser_language() {
    assert.equal(load({language: 'en-US'}).I18N.lang, 'en');
    assert.equal(load({language: 'en'}).I18N.lang, 'en');
    assert.equal(load({language: 'zh-CN'}).I18N.lang, 'zh');
    assert.equal(load({language: 'de-DE'}).I18N.lang, 'zh');
  },
  automated_browsers_keep_the_chinese_default() {
    assert.equal(load({language: 'en-US', webdriver: true}).I18N.lang, 'zh');
    assert.equal(load({language: 'en-US', webdriver: true, href: 'http://localhost/?lang=en'}).I18N.lang, 'en');
  },
  the_choice_persists_across_page_loads() {
    const first = load({language: 'zh-CN'});
    assert.equal(first.I18N.toggle(), 'en');
    assert.equal(first.store.get(first.I18N.STORAGE_KEY), 'en');
    assert.equal(first.events.length, 1);
    assert.equal(first.events[0].type, 'datamind:langchange');
    assert.equal(first.events[0].detail.lang, 'en');
    assert.deepEqual(first.replaced, []);                     // 地址里没有 ?lang= 时不改地址
    assert.equal(load({language: 'zh-CN', store: first.store}).I18N.lang, 'en');
    const second = load({language: 'en-US', store: first.store});
    second.I18N.set('zh');
    assert.equal(load({language: 'en-US', store: second.store}).I18N.lang, 'zh');
  },
  url_parameter_overrides_saved_and_browser_language() {
    const store = new Map([['datamind_lang', 'zh']]);
    assert.equal(load({href: 'http://localhost/?lang=en#chat', store}).I18N.lang, 'en');
    assert.equal(load({href: 'http://localhost/?lang=zh', language: 'en-US'}).I18N.lang, 'zh');
    assert.equal(load({href: 'http://localhost/?lang=EN-us'}).I18N.lang, 'en');
    assert.equal(load({href: 'http://localhost/?lang=fr', language: 'en-US'}).I18N.lang, 'en');   // 不认识的值不生效
    const page = load({href: 'http://localhost/?lang=en&source=demo#chat'});
    page.I18N.toggle();                                        // 切换时同步改写地址,刷新后不回到旧语言
    assert.equal(page.replaced.at(-1), 'http://localhost/?lang=zh&source=demo#chat');
    assert.equal(page.store.get('datamind_lang'), 'zh');
  },
  apply_translates_marked_text_and_attributes() {
    const label = new El({'data-i18n': 'nav.chat'});
    const input = new El({'data-i18n-placeholder': 'qa.input_placeholder', 'data-i18n-aria-label': 'qa.input_label'});
    const icon = new El({'data-i18n-title': 'qa.new_chat'});
    const zh = new El({'data-lang-option': 'zh'}), en = new El({'data-lang-option': 'en'});
    const p = load({href: 'http://localhost/?lang=en', els: [label, input, icon, zh, en]});
    p.I18N.apply();
    assert.equal(label.textContent, 'Ask data');
    assert.equal(input.getAttribute('placeholder'), p.tx('qa.input_placeholder'));
    assert.equal(input.getAttribute('aria-label'), 'Data question');
    assert.equal(icon.getAttribute('title'), 'New chat');
    assert.equal(p.ctx.document.documentElement.lang, 'en');
    assert.equal(en.getAttribute('aria-pressed'), 'true');
    assert.equal(zh.getAttribute('aria-pressed'), 'false');
    p.I18N.set('zh');
    assert.equal(label.textContent, '深度问数');
    assert.equal(p.ctx.document.documentElement.lang, 'zh');
    assert.ok(zh.classes.has('on') && !en.classes.has('on'));
  },
  placeholders_are_filled_and_missing_keys_are_visible() {
    const {tx, I18N} = load({href: 'http://localhost/?lang=en'});
    assert.equal(tx('qa.source', {label: tx('qa.source_tables', {n: 3})}), 'Source: 3 tables');
    assert.equal(tx('qa.step.summary', {total: 4}), '4 steps · {ok} succeeded');   // 缺的变量原样留着,不显示 undefined
    assert.equal(tx('no.such.key'), 'no.such.key');
    assert.deepEqual([...I18N.keys('en')].sort(), [...I18N.keys('zh')].sort());
  },
  without_a_browser_the_module_loads_in_chinese() {
    const ctx = {};
    ctx.window = ctx;
    vm.runInContext(source, vm.createContext(ctx));
    assert.equal(ctx.I18N.lang, 'zh');
    assert.equal(ctx.tx('nav.chat'), '深度问数');
    ctx.I18N.apply();                                          // 没有 document 时什么都不做
  },
  keys_for_tests() {
    // 供 Python 端核对标记里用到的 key:输出两种语言的词典
    const {I18N, tx} = load();
    const dump = {};
    for (const lang of I18N.LANGS) { I18N.set(lang); dump[lang] = Object.fromEntries(I18N.keys(lang).map(k => [k, tx(k)])); }
    process.stdout.write(JSON.stringify(dump));
  },
};
const name = process.argv[2];
if (!cases[name]) { console.error('unknown case', name, '; cases:', Object.keys(cases).join(', ')); process.exit(2); }
cases[name]();
