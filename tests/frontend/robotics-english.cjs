'use strict';
// 本体详情与图形视图:英文界面不留中文,字符串里的占位符都已代入
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm'), assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../..');
for (const file of ['ontology-detail.js', 'robotics-views.js']) {
  const source = fs.readFileSync(path.join(root, 'ui/modules', file), 'utf8');
  const code = source.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|\s)\/\/.*$/gm, '');
  assert.doesNotMatch(code, /[\u4e00-\u9fff]/, file + ' 里还有写死的中文');
  const ctx = vm.createContext({console, URL, localStorage: {getItem: () => null, setItem() {}}, location: {href: 'http://x/?lang=en'}}); ctx.window = ctx;
  vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/i18n.js'), 'utf8'), ctx);
  for (const [, key] of code.matchAll(/tx\('([^']+)'/g)) { assert.notEqual(ctx.tx(key), key, key); assert.doesNotMatch(ctx.tx(key), /[\u4e00-\u9fff]/, key); }
  // 普通引号里的 ${…} 不会代入,会原样显示在页面上
  const plain = []; let mode = [], i = 0;
  while (i < code.length) {
    const c = code[i], top = mode[mode.length - 1];
    if (c === '\\') { i += 2; continue; }
    if (top === "'" || top === '"') { if (c === top) mode.pop(); else if (c === '$' && code[i + 1] === '{') plain.push(code.slice(i, i + 40)); }
    else if (top === '`') { if (c === '`') mode.pop(); else if (c === '$' && code[i + 1] === '{') { mode.push('{'); i++; } }
    else if (c === "'" || c === '"' || c === '`') mode.push(c);
    else if (c === '{') mode.push('{'); else if (c === '}') mode.pop();
    else if (c === '/' && /[(,=:&|!]\s*$/.test(code.slice(Math.max(0, i - 5), i))) { let set = false; i++; while (set || code[i] !== '/') { if (code[i] === '\\') i++; else if (code[i] === '[') set = true; else if (code[i] === ']') set = false; i++; } }
    i++;
  }
  assert.deepEqual(plain, [], file);
}
console.log('ok');
