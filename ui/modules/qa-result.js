/* 问数结果卡的公共小工具:结果数据兜底、执行步骤的三态、图表实例释放、复制、完成后的滚动定位。
   这些逻辑原先散在 index.html 与 qa-stream.js 的模板字符串里,各写一份且无法单独测试。 */

// 结果里的 data 可能缺失(旧历史记录、被截断的事件):统一成带 columns/rows 数组的对象,调用方不再逐处判空。
function dqData(result) {
  const data = (result && result.data) || {};
  return { ...data, columns: Array.isArray(data.columns) ? data.columns : [], rows: Array.isArray(data.rows) ? data.rows : [] };
}

// 步骤四态:ok / skipped / awaiting / failed。「字段质量 · 未检查」表示没有适用规则,不是失败;
// 服务端若给出 status:"skipped" 以它为准,否则只对这一种已知情形按不适用处理。
// status:"awaiting" 是在等使用者选口径(追问),也不算失败。
function dqStepState(step) {
  if (!step) return 'failed';
  if (step.status === 'skipped') return 'skipped';
  if (step.status === 'awaiting') return 'awaiting';
  if (step.ok) return 'ok';
  return step.step === 'data_check' && /未检查/.test(step.info || '') ? 'skipped' : 'failed';
}

function dqStepCounts(steps) {
  const counts = { total: 0, ok: 0, skipped: 0, awaiting: 0, failed: 0 };
  for (const step of steps || []) { counts.total++; counts[dqStepState(step)]++; }
  return counts;
}

function dqStepSummary(steps) {
  const c = dqStepCounts(steps);
  return tx('qa.step.summary', {total: c.total, ok: c.ok}) + (c.failed ? tx('qa.step.failed_n', {n: c.failed}) : '')
    + (c.skipped ? tx('qa.step.skipped_n', {n: c.skipped}) : '') + (c.awaiting ? tx('qa.step.awaiting_n', {n: c.awaiting}) : '');
}

function dqStepHTML(step) {
  const state = dqStepState(step);
  const mark = { ok: ['', '✓', tx('qa.step.ok')], skipped: ['na', '–', tx('qa.step.skipped')], awaiting: ['na', '?', tx('qa.step.awaiting')], failed: ['no', '✗', tx('qa.step.failed')] }[state];
  return `<div class="dq-logstep"><span class="ck ${mark[0]}" title="${mark[2]}">${mark[1]}</span><span>` +
    (step.ts ? `<span class="muted">[${esc(step.ts)}]</span> ` : '') + `<b>${esc(step.step)}</b>` +
    (step.info ? ' — ' + esc(step.info) : '') + '</span></div>';
}

// 清空或替换容器前先释放其中的 ECharts 实例,否则实例与其监听一直留在 echarts 的注册表里。
function disposeCharts(root) {
  if (!root || typeof echarts === 'undefined') return 0;
  let n = 0;
  const nodes = [root, ...root.querySelectorAll('[_echarts_instance_]')];
  for (const node of nodes) {
    const chart = echarts.getInstanceByDom(node);
    if (chart) { chart.dispose(); n++; }
  }
  return n;
}

// 内网常以 http://IP 访问,此时 navigator.clipboard 不存在;退回隐藏文本框 + execCommand,并按真实结果提示。
async function copyText(text, label) {
  const value = String(text ?? '');
  let ok = false;
  if (value) {
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) { await navigator.clipboard.writeText(value); ok = true; }
    } catch (_) { ok = false; }
    if (!ok) {
      const box = document.createElement('textarea');
      box.value = value;
      box.setAttribute('readonly', '');
      box.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0';
      document.body.appendChild(box);
      try { box.select(); ok = !!document.execCommand('copy'); } catch (_) { ok = false; }
      box.remove();
    }
  }
  toast(ok ? '已复制' + (label || '') : '复制失败，请手动选中文本复制。', ok);
  return ok;
}

// 回答完成后把这一轮的开头(提问与结论)放到可见区顶部;默认滚到底会停在最后一张图上。
function dqScrollToAnswer(stream, card) {
  const first = (card && card.previousElementSibling && card.previousElementSibling.classList.contains('dq-usermsg'))
    ? card.previousElementSibling : card;
  if (!stream || !first) return;
  stream.scrollTop += first.getBoundingClientRect().top - stream.getBoundingClientRect().top - 8;
  // 窄屏下对话区不是滚动容器(整页滚动),再让页面自己把它带进视口。
  if (stream.scrollHeight <= stream.clientHeight + 1 && first.scrollIntoView) first.scrollIntoView({ block: 'start' });
}

Object.assign(window, { dqData, dqStepState, dqStepCounts, dqStepSummary, dqStepHTML, disposeCharts, copyText, dqScrollToAnswer });
