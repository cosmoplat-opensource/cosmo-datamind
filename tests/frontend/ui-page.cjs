'use strict';
// 把页面脚本放回 index.html 原来的位置,供按位置取代码的测试使用;与 tests/ui_page.py 相同(DR-258)。
const fs = require('node:fs');
const path = require('node:path');
const ui = path.resolve(__dirname, '../../ui');
function pageSource() {
  const index = fs.readFileSync(path.join(ui, 'index.html'), 'utf8'), at = index.indexOf('<!-- 页面脚本');
  const names = [...index.slice(at).matchAll(/src="\/assets\/modules\/([\w-]+)\.js/g)].map(m => m[1]);
  const body = names.map(name => fs.readFileSync(path.join(ui, 'modules', `${name}.js`), 'utf8')).join('\n');
  return `${index.slice(0, at)}<script>${body}</script>${index.slice(index.lastIndexOf('</script>') + 9)}`;
}
module.exports = {pageSource};
