# -*- coding: utf-8 -*-
"""深度问数实时会话与历史回放必须显式分离。"""
import re
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
UI = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
STREAM = (ROOT / "ui" / "modules" / "qa-stream.js").read_text(encoding="utf-8")
HISTORY = (ROOT / "ui" / "modules" / "qa-history.js").read_text(encoding="utf-8")
I18N = (ROOT / "ui" / "modules" / "i18n.js").read_text(encoding="utf-8")   # 界面文字词典(DR-207)


def test_history_module_loads_before_main_chat_script():
    entry = UI[:UI.index("<script>const $=")]
    for module in ("qa-stream", "qa-history"):
        assert re.search(rf'<script src="/assets/modules/{module}\.js\?v=\d+"></script>', entry)
    assert "async function ask()" in STREAM and "async function ask()" not in UI


def test_live_conversation_is_not_presented_as_history():
    assert "DQ_VIEW_MODE === 'live'" in HISTORY
    assert "c.id === DQ_CONV.id" in HISTORY
    assert "tx(origin==='history'?'qa.card.replay':'qa.card.live')" in UI and "'qa.card.live': '本次实时分析'" in I18N
    assert "tx('qa.run.live_tag')" in STREAM and "'qa.run.live_tag': '本次新分析 · 引擎运行中'" in I18N


def test_followup_from_history_branches_without_overwriting_snapshot():
    assert "const fromHistory = window.DQ_VIEW_MODE === 'history'" in HISTORY
    assert "DQ_CONV = null" in HISTORY
    assert "inherited = fromHistory ? CHAT_HIST.slice(-2)" in HISTORY
    assert "dqRenderCard(card, t.q, t.d, 'history')" in HISTORY
    assert "tx('qa.run.branched')" in STREAM and "原记录保持不变" in I18N


def test_saved_conversations_get_time_and_history_label():
    assert "conv.ts = Date.now()" in HISTORY
    assert "dqHistoryTime(c.ts)" in HISTORY
    assert "'qa.card.replay': '历史回放'" in I18N
