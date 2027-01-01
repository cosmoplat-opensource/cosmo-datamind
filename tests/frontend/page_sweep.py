"""逐页核对:25 个页面 × 中英文 × 宽屏与手机 × 正常与接口出错(DR-264)。

每个组合检查:脚本错误、整页横向溢出、元素越界、按钮文字截断、标题挤成竖排、没有名称的控件、
对比度、过小的字、一直停在加载中、出错不提示,以及英文页面里残留的中文。"""
import json
import re
from urllib.request import urlopen

import pytest

PAGES = ("home chat conn catalog viz sqldev build review graph claw library ontquality sparql metrics watch quality "
         "glossary agentstudio actioncenter robotics-task jobs qaeval qahealth enginecfg simple").split()
CJK = re.compile(r"[一-鿿]{2,}")
LOADING = re.compile(r"加载中|读取中|Loading…|Reading")
SAYS_FAILED = re.compile(r"boom-500|失败|无法|重试|没有读到|[Cc]ould not|[Ff]ailed|[Tt]ry again|unavailable|HTTP")
PROBE = r"""() => {
 const root = document.querySelector('.page.on') || document.body, out = new Set(), W = innerWidth;
 const scrolls = e => { for (let x = e; x && x !== document.body; x = x.parentElement) if (/auto|scroll/.test(getComputedStyle(x).overflowX)) return true; return false; };
 const name = e => (e.getAttribute('aria-label') || e.getAttribute('aria-labelledby') || e.title || e.innerText || e.value || '').trim();
 const lum = c => { const v = c.match(/[\d.]+/g).slice(0, 3).map(x => (x /= 255) <= .03928 ? x / 12.92 : ((x + .055) / 1.055) ** 2.4); return .2126 * v[0] + .7152 * v[1] + .0722 * v[2]; };
 const back = e => { for (; e; e = e.parentElement) { const s = getComputedStyle(e); if (s.backgroundImage !== 'none') return null;
   const m = s.backgroundColor.match(/[\d.]+/g); if (m.length < 4 || +m[3] > .95) return s.backgroundColor; } return 'rgb(255,255,255)'; };
 const faded = e => { for (let x = e; x; x = x.parentElement) if (+getComputedStyle(x).opacity < 1) return true; return false; };
 if (document.documentElement.scrollWidth > W + 2) out.add('整页横向溢出');
 for (const e of root.querySelectorAll('*')) {
  if (e.closest('svg,canvas') || !e.checkVisibility({visibilityProperty: true})) continue;
  const r = e.getBoundingClientRect(), s = getComputedStyle(e), size = parseFloat(s.fontSize); if (!r.width) continue;
  if (r.right > W + 2 && !scrolls(e)) out.add('越界 ' + e.tagName + '#' + e.id);
  if (/^(BUTTON|LABEL|H[1-4])$/.test(e.tagName) && e.clientWidth && e.scrollWidth > e.clientWidth + 2 && s.overflowX !== 'visible') out.add('截断 ' + e.innerText.slice(0, 20));
  if (/^(BUTTON|H2|H3|LABEL|TH)$/.test(e.tagName) && /^[\u4e00-\u9fff]{3,}$/.test(e.innerText.trim()) && r.width < size * 1.9 && r.height > size * 2.6) out.add('竖排 ' + e.innerText.slice(0, 12));
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.tagName) && e.type !== 'hidden' && !name(e) && !e.labels?.length) out.add('没有标签 ' + e.tagName + '#' + e.id);
  if (/^(BUTTON|A)$/.test(e.tagName) && !name(e)) out.add('没有名称 ' + e.outerHTML.slice(0, 60));
  if ([...e.childNodes].some(n => n.nodeType === 3 && n.data.trim()) && !e.closest(':disabled') && s.webkitTextFillColor !== 'rgba(0, 0, 0, 0)') {
   const b = back(e), large = size >= 24 || size >= 18.6 && s.fontWeight >= 700;
   if (b && !faded(e)) { const x = lum(s.color), y = lum(b), c = (Math.max(x, y) + .05) / (Math.min(x, y) + .05); if (c < (large ? 3 : 4.45)) out.add('对比度 ' + c.toFixed(1) + ' ' + e.innerText.trim().slice(0, 14)); }
   if (size < 11.5) out.add('小字 ' + s.fontSize);
  }
 }
 return [...out];
}"""


def problems(page, site, key, lang, broken):
    found = []
    page.on("pageerror", lambda error: found.append("脚本错误 " + str(error)[:120]))
    if broken:
        page.route(re.compile(r"/api/(?!build/sources|data/context)"),
                   lambda route: route.fulfill(status=500, content_type="application/json", body='{"error":"boom-500"}'))
    page.goto(f"{site}/simple?lang={lang}" if key == "simple" else f"{site}/?lang={lang}#{key}")
    text = ""
    for _ in range(12):                                  # 等内容稳定,慢的机器多等一会
        page.wait_for_timeout(400)
        now = page.inner_text("body" if key == "simple" else ".page.on")
        if now == text and now.strip() and not LOADING.search(now):
            break
        text = now
    found += page.evaluate(PROBE)
    if len(text.strip()) < 25:
        found.append("空白")
    if LOADING.search(text):
        found.append("一直停在加载中")
    if broken and not SAYS_FAILED.search(text):
        found.append("出错没有提示")
    return found, text


@pytest.mark.parametrize("broken", [False, True], ids=["normal", "failing"])
@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_every_page(browser, site, lang, width, broken):
    bad = {}
    names = [s["name"] for s in json.load(urlopen(site + "/api/build/sources", timeout=30))["sources"]]
    for key in PAGES:
        with browser.new_context(viewport={"width": width, "height": 900}) as context:
            found, text = problems(context.new_page(), site, key, lang, broken)
        # 接口出错时页面上没有业务数据,剩下的中文只能来自界面本身;正常状态的中文示例库会带出中文业务名称
        if lang == "en" and broken:
            for name in names:                                       # 数据源名称是数据,不是界面文字
                text = text.replace(name, "")
            left = sorted(set(CJK.findall(text)) - {"中文"})
            if left:
                found.append("残留中文 " + " ".join(left[:5]))
        if found:
            bad[key] = found
    assert not bad, bad


def test_the_probe_itself_reports_planted_defects(browser, site):
    """放进去的缺陷必须全部报出来,否则上面的“没有问题”不可信。"""
    with browser.new_context(viewport={"width": 390, "height": 900}) as context:
        page = context.new_page()
        page.goto(site + "/?lang=zh#sqldev")
        page.wait_for_timeout(1200)
        page.evaluate("""() => { const d = document.createElement('div'); d.innerHTML = '<p style="width:900px">宽宽</p><button></button><input>'
          + '<p style="color:#aaa">浅字浅字</p><p style="font-size:9px">小小</p><h3 style="width:16px">变更记录</h3>'
          + '<button style="width:30px;overflow:hidden;white-space:nowrap">很长的按钮文字</button>'; document.querySelector('.page.on').append(d); }""")
        text = " ".join(page.evaluate(PROBE))
    for kind in ("整页横向溢出", "越界", "截断", "竖排", "没有标签", "没有名称", "对比度", "小字"):
        assert kind in text, kind
