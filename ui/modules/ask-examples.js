/* 示例问题(DR-261):由当前本体里能直接计算的指标和维度拼出,不写死任何业务名称。简易版和专业版共用。 */
function askExamples(metrics, en) {
  const own = metrics.filter(m => !m.count), out = [], object = d => /^obj:[^:]+$/.test(d.id);
  const add = text => { if (!out.includes(text)) out.push(text); };
  for (const m of own.filter(m => !m.scopes.length || m.scopes.some(s => s.default)).slice(0, 2)) {
    if (m.range) add(en ? m.name + ' by month' : '按月统计' + m.name);
    const dims = m.dims.filter(d => !/_/.test(d.label));            // 只有表名、没有业务名称的对象不拿来出题
    const d = dims.find(object) || dims.find(d => !d.id.startsWith('time:'));
    if (d) add(en ? 'Top 5 ' + d.label + ' by ' + m.name : m.name + '最高的前5个' + (/^[A-Za-z]/.test(d.label) ? ' ' : '') + d.label);
  }
  const named = m => own.some(o => o.dims.some(d => object(d) && (m.name.startsWith(d.label) || m.name.endsWith(d.label))));
  const count = metrics.find(m => m.count && named(m)) || metrics.find(m => m.count);
  if (count) add(count.name);
  return out.slice(0, 5);
}
