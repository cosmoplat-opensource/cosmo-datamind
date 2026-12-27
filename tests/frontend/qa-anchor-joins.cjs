'use strict';
// 取数依据里的 JOIN 次数:多条结果 SQL 时写明是合计(12-22 验证:「3 张表 · 6 个 JOIN」被读成一条查询连了 6 次)。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
require(path.join(root, 'ui/modules/i18n.js'));
globalThis.I18N.set('zh');
const ctx = vm.createContext({esc: s => String(s ?? ''), window: {}, tx: globalThis.tx});
vm.runInContext(fs.readFileSync(path.join(root, 'ui/modules/qa-anchor.js'), 'utf8'), ctx);
const anchor = n => ({ontology: {names: ['验证本体']}, objects: [{table: 'fact_order', cn: '销售订单'}, {table: 'dim_customer', cn: '客户'}],
  relations: [], explanation: {phase: 'complete', used_tables: ['fact_order', 'dim_customer'], usage_complete: true,
    sql_join_count: 2, result_sql_count: n}});
const multi = ctx.dqAnchorHTML(anchor(3), false);
assert.match(multi, /3 条 SQL 共 2 个 JOIN/);
assert.match(multi, /3 条结果 SQL 合计包含 2 个 JOIN/);
const single = ctx.dqAnchorHTML(anchor(1), false);
assert.match(single, /2 个 JOIN/);
assert.doesNotMatch(single, /条 SQL 共/);
console.log('ok');
