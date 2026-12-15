"""按快速入门建库、问数并核对图表和读表范围。可选保存浏览器原图。"""

import os
import re
from pathlib import Path

from playwright.sync_api import expect

from governance_browser import governance_page


def test_quickstart():
    with governance_page(tutorial=True) as (page, _, errors):
        directory = os.environ.get("DATAMIND_PROOF_DIR")
        if directory:
            Path(directory).mkdir(parents=True, exist_ok=True)

        def proof(name, selector):
            item = page.locator(selector).first
            expect(item).to_be_visible()
            if directory:
                page.locator("#app_toast").wait_for(state="detached")
                item.screenshot(path=str(Path(directory) / (name + ".png")), animations="disabled")

        def graph(name, highlight=False):
            canvas = page.locator("#g_canvas canvas").first
            expect(canvas).to_be_visible()
            page.wait_for_function("() => gChart?.getNodes().length === 6 && gChart.getEdges().length === 6")
            page.wait_for_function("() => gChart.getZoom() > 0 && gChart.getZoom() < 1.01")
            page.locator("#app_toast").wait_for(state="detached")
            page.wait_for_function("""() => !gChart.isAnimating?.() &&
                new Set(gChart.getNodes().map(n=>n.getBBox().centerX)).size >= 4 &&
                gChart.getNodes().every(n => {
                const p = n.getBBox();
                const left = gChart.getCanvasByPoint(p.minX,p.minY);
                const right = gChart.getCanvasByPoint(p.maxX,p.maxY);
                return left.x > 15 && left.y > 15 && right.x < gChart.getWidth()-15
                    && right.y < gChart.getHeight()-15;
            })""")
            page.wait_for_function("""() => new Promise(resolve => {
                const centers = () => gChart.getNodes().map(n => n.getBBox().centerX).join(',');
                const start = centers();
                setTimeout(() => resolve(centers() === start), 150);
            })""")
            bounds = page.evaluate("""() => {
                const overlaps = (a,b) => a.minX < b.maxX && b.minX < a.maxX &&
                    a.minY < b.maxY && b.minY < a.maxY;
                const names = gChart.getEdges().map(edge => edge.getContainer().get('children')
                    .find(shape => shape.get('name') === 'text-bg-shape').getBBox());
                const nodes = gChart.getNodes();
                if (names.some((box,i) => names.slice(i+1).some(other=>overlaps(box,other)) ||
                    nodes.some(node=>overlaps(box,node.getBBox())))) throw Error('关系标签重叠');
                // 检查每条连线与其他关系标签、非端点节点的相对位置。
                gChart.getEdges().forEach((edge,i) => {
                    const avoid = names.filter((_,j) => i!==j).concat(nodes
                        .filter(n=>n!==edge.getSource() && n!==edge.getTarget()).map(n=>n.getBBox()));
                    const path = edge.getKeyShape();
                    for (let step=0; step<=400; step++) {
                        const p = path.getPoint(step/400);
                        if (!p || !Number.isFinite(p.x+p.y)) throw Error('无法读取连线位置');
                        if (avoid.some(b=>p.x>=b.minX && p.x<=b.maxX && p.y>=b.minY && p.y<=b.maxY))
                            throw Error('连线穿过其他关系标签或对象框 ' + i);
                    }
                });
                const boxes = nodes.map(node => {
                    const box = node.getBBox();
                    const label = node.getContainer().get('children').find(s=>s.get('type')==='text').getBBox();
                    const shape = node.getKeyShape().getBBox();
                    if (label.minX < shape.minX || label.maxX > shape.maxX ||
                        label.minY < shape.minY || label.maxY > shape.maxY) throw Error('节点名称超出边框');
                    const p = gChart.getCanvasByPoint(box.minX, box.minY);
                    const q = gChart.getCanvasByPoint(box.maxX, box.maxY);
                    return {left:p.x, top:p.y, right:q.x, bottom:q.y};
                });
                return boxes;
            }""")
            frame = canvas.bounding_box()
            assert frame
            for i, a in enumerate(bounds):
                assert 0 <= a["left"] < a["right"] <= frame["width"], a
                assert 0 <= a["top"] < a["bottom"] <= frame["height"], a
                for b in bounds[i + 1:]:
                    assert (a["right"] <= b["left"] or b["right"] <= a["left"]
                            or a["bottom"] <= b["top"] or b["bottom"] <= a["top"]), (a, b)
            if directory:
                top = frame["y"] + min(b["top"] for b in bounds) - 28
                bottom = frame["y"] + max(b["bottom"] for b in bounds) + 80
                if highlight:
                    top = page.locator("#g_hlbar").bounding_box()["y"]
                clip = dict(x=frame["x"], y=top, width=frame["width"], height=bottom - top)
                page.screenshot(path=str(Path(directory) / (name + ".png")), clip=clip, animations="disabled")

        page.set_viewport_size({"width": 1440, "height": 648})
        page.click(".nav[data-p=graph]")
        page.select_option("#g_sel", "built_myfirst")
        graph("01-ontology-graph")
        page.click("#g_ask")
        page.fill("#chat_q", "按订单月份统计销售毛利率")
        expect(page.locator("#dqv_deep h1").first).to_contain_text("我的第一张本体")
        proof("02-pick-ontology", "#dqv_deep")
        page.set_viewport_size({"width": 1440, "height": 1460})
        page.click("#chat_btn")
        chart = page.locator("#dq_stream .dq-res .chart").first
        expect(chart.locator("canvas").first).to_be_visible(timeout=15000)
        options = chart.evaluate("""e => {
            const o = echarts.getInstanceByDom(e).getOption();
            return [o.series[0].name, o.series[0].data.map(v => v?.value ?? v),
                    o.yAxis[0].axisLabel.formatter, o.xAxis[0].data];
        }""")
        assert options == [
            "毛利率（%）", [34.4, 33.85, 34.52, 34.1, 14.97, 14.71], "{value}%",
            ["2025-12", "2026-01", "2026-02", "2026-03", "2026-04", "2026-05"],
        ]
        stream = page.locator("#dq_stream").inner_text()
        assert "引擎未响应" not in stream and stream.count("毛利率为 14.71%") == 1, stream[:500]
        chart.evaluate("e => e.scrollIntoView({block:'center', behavior:'instant'})")
        proof("03-qa-result", "#dq_stream .dq-res:has(.chart)")
        bar = page.locator("#dq_ancbar")
        bar.locator(".qa-link").first.click()
        expect(bar.locator(".qa-object")).to_have_count(1)
        expect(bar.locator(".qa-object")).to_contain_text("fact_sales_order")
        expect(bar.locator(".qa-proof-flow")).to_contain_text("6 张候选表")
        expect(bar.locator(".qa-proof-flow")).to_contain_text("0 个 JOIN")
        expect(bar.locator(".qa-object")).to_contain_text("销售 → sales")
        expect(bar.locator(".qa-object")).to_contain_text("订单 → order")
        bar.locator(".qa-proof-flow").evaluate("""flow => {
          const steps = [...flow.children];
          for (const [i,step] of steps.entries()) {
            const box = step.getBoundingClientRect();
            const range = document.createRange();
            range.selectNodeContents(step);
            for (const r of range.getClientRects()) {
              if (r.left<box.left || r.right>box.right || r.top<box.top || r.bottom>box.bottom)
                throw Error('步骤文字超出边框 ' + i);
            }
            const arrow = getComputedStyle(step, '::after');
            if (arrow.display==='none' || arrow.content==='none') continue;
            const next = steps[i+1].getBoundingClientRect();
            const right = box.right - parseFloat(arrow.right);
            if (right>next.left || right-parseFloat(arrow.width)<box.right)
              throw Error('步骤箭头与边框相交');
          }
        }""")
        proof("04-anchor-chain", "#dq_ancbar .qa-proof")
        bar.get_by_text("查看关系图（技术证据）", exact=True).click()
        diagram = bar.locator(".qa-graph-wrap svg")
        expect(diagram.locator("rect")).to_have_count(6)
        expect(diagram.locator("path")).to_have_count(4)
        diagram.evaluate("""svg => {
          const boxes = Array.from(svg.querySelectorAll('rect'), rect => rect.getBBox());
          for (const text of svg.querySelectorAll('text')) {
            const t = text.getBBox(), b = text.parentNode.querySelector('rect').getBBox();
            if (t.x < b.x || t.y < b.y || t.x+t.width > b.x+b.width || t.y+t.height > b.y+b.height)
              throw Error('技术证据图文字越界 ' + text.textContent);
          }
          for (const line of svg.querySelectorAll('path')) {
            for (let i=1; i < line.getTotalLength()-1; i++) {
              const p = line.getPointAtLength(i);
              if (boxes.some(b=>p.x>b.x+.1 && p.x<b.x+b.width-.1 && p.y>b.y+.1 && p.y<b.y+b.height-.1))
                throw Error('连线穿过表框');
            }
          }
        }""")
        # 历史记录未保存解析结果，不能按 SQL 里的任意字符串统计连接次数。
        page.evaluate("""() => {
          const anchor = {objects:[{table:'a'}, {table:'A'}, {table:'b'}], relations:[]};
          const legacy = dqAnchorWithResults(anchor, [{sql:"SELECT 'JOIN b' FROM a"}]);
          const html = dqAnchorHTML(legacy);
          if (!html.includes('未核实') || html.includes('0 个 JOIN') || html.includes('未用于查询的候选表'))
            throw Error('历史记录凭空补出了连接次数或用表结论');
          if (dqAnchorModel(legacy).all.length !== 2) throw Error('候选表没有按物理名称去重');
          const empty = {...anchor, explanation:{phase:'complete',result_sql_count:0,used_tables:[]}};
          const preview = dqAnchorHTML(dqAnchorWithResults(empty, []));
          if (!preview.includes('无查询结果') || /未核实|不完整|JOIN|生成中/.test(preview))
            throw Error('未返回结果集时，取数说明误报记录缺失');
          if (!dqAnchorHTML(dqAnchorWithResults(empty, [{}])).includes('未核实')) throw Error('返回记录缺少 SQL 时应显示未核实');
          const result = {objects:[{key:'upload',table:'up.orders'}],used:['stale'],
            explanation:{phase:'complete',usage_complete:true,result_sql_count:1,
                         used_tables:['orders','b','B'],sql_join_count:1}};
          const proof = document.createElement('div');
          proof.innerHTML = dqAnchorHTML(result);
          const tables = [...proof.querySelectorAll('.qa-object .cn')].map(el=>el.textContent);
          if (tables.join(',')!=='orders,b' || !proof.querySelector('.qa-object').textContent.includes('不在候选清单'))
            throw Error('遗漏了候选清单以外的用表');
          const hl = dqGraphHighlight(result);
          const uploaded={id:'upload',tables:['orders']},main={id:'main',tables:['orders']};
          if (gNodeUsed(uploaded,hl) || !gNodeUsed(main,hl) || !hl.set.has('upload') || hl.used.has('stale'))
            throw Error('图谱未区分主库与上传库');
          result.explanation.used_tables=['up.orders'];
          const uploadOnly = dqGraphHighlight(result);
          if (!gNodeUsed(uploaded,uploadOnly) || gNodeUsed(main,uploadOnly))
            throw Error('上传表与主库同名表串用');
          if (dqGraphHighlight(legacy).known) throw Error('历史记录被视为完整依据');
        }""")
        page.set_viewport_size({"width": 1440, "height": 532})
        bar.locator(".qa-link").last.click()
        expect(page.locator("#g_hlbar")).to_contain_text("1 个对应 SQL 使用的表")
        graph("05-graph-highlight", highlight=True)
        # 仅验证本机配置流程。缺少密钥时在本地返回错误，不调用模型。
        page.set_viewport_size({"width": 1440, "height": 920})
        page.click(".nav[data-p=enginecfg]")
        settings = page.locator("#eg_llm")
        expect(settings.locator("h3")).to_contain_text("未配置")
        expect(page.locator("#rt_pill")).to_have_text("本地模式")
        expect(page.locator("#bc_engine")).to_have_text("本地模式")
        fetch = settings.get_by_role("button", name="拉取可用模型")
        for width in (320, 390, 768, 830):
            page.set_viewport_size({"width": width, "height": 720})
            expect(fetch).to_be_visible()
            fetch.click(trial=True, timeout=3000)
            assert settings.evaluate("""el => {
                const rect = el.getBoundingClientRect();
                return rect.right <= innerWidth && rect.left >= 0 &&
                  [...el.querySelectorAll('button,input,.muted')].every(item => {
                    const box = item.getBoundingClientRect();
                    return !box.width || (box.left >= rect.left && box.right <= rect.right &&
                      item.scrollWidth <= item.clientWidth + 1);
                  });
            }"""), f"引擎设置页控件或说明被裁切，视口宽度 {width}px"
        page.set_viewport_size({"width": 1440, "height": 920})
        proof("06-engine-empty", "#eg_llm")
        page.fill("#eg_l_base", "http://127.0.0.1:8095/v1")
        page.fill("#eg_l_model", "local-demo-model")
        settings.get_by_role("button", name="测试连接", exact=True).click()
        expect(page.locator("#eg_l_out")).to_contain_text("端点地址与 API Key 缺一不可")
        assert settings.evaluate("""item => {
          const rect = item.getBoundingClientRect();
          return rect.top >= 0 && rect.bottom <= innerHeight;
        }"""), "连接测试反馈超出了截图范围"
        proof("07-engine-test", "#eg_llm")
        page.fill("#eg_l_key", "local-config-only-DEMO")
        settings.get_by_role("button", name="保存并启用", exact=True).click()
        expect(settings.locator("h3")).to_contain_text("已配置")
        expect(page.locator("#eg_l_key")).to_have_value("")
        assert "local-config-only" not in settings.inner_html()
        assert "已就绪" not in settings.inner_text()
        expect(page.locator("#rt_pill")).to_have_text("兼容端点")
        expect(page.locator("#bc_engine")).to_have_text("兼容端点")
        proof("08-engine-ready", "#eg_llm")
        page.fill("#eg_l_model", "local-demo-updated")
        with page.expect_response(lambda r: r.url.endswith("/api/engine/config") and r.request.method == "POST") as save:
            settings.get_by_role("button", name="保存并启用", exact=True).click()
        assert save.value.json()["llm"]["key_set"]
        expect(page.locator("#eg_l_model")).to_have_value("local-demo-updated")
        expect(page.locator("#eg_l_key")).to_have_attribute("placeholder", re.compile("已保存"))
        expect(settings.locator("h3")).to_contain_text("已配置")
        # 同一对节点可有多个角色。两条关系的证据和评审目标必须一一对应。
        import json
        import server
        work = Path(server.WORK)
        assert work.resolve() == Path(os.environ["DATAMIND_WORKDIR"]).resolve()
        model = json.loads((work / "built_myfirst.json").read_text())
        old = next(r for r in model["relations"] if r["target_concept"] == "dim_customer")
        model["relations"] = [dict(old, role=role, evidence={"child_key": key, "parent_key": "id"})
                              for role, key in [("售达方", "sold_id"), ("送达方", "ship_id")]]
        (work / "built_role_check.json").write_text(json.dumps(model))
        page.click(".nav[data-p=graph]")
        page.select_option("#g_sel", "built_role_check")
        page.wait_for_function("() => GRAPH_CUR.key === 'built_role_check' && GRAPH_CUR.edges.length === 2")
        page.wait_for_function("""() => gChart.__layoutReady && !gChart.isAnimating?.() &&
            gChart.getEdges().every(e=>!!e.getModel()._e.role)""")
        labels = page.evaluate("""() => gChart.getEdges().map(e=>{
            const shape = e.getContainer().get('children').find(c=>c.get('type')==='text');
            return {role:shape.attr('text'), ...shape.getCanvasBBox()};
        })""")
        left, right = labels
        assert {left['role'], right['role']} == {'售达方', '送达方'}
        assert left['maxY'] < right['minY'] or right['maxY'] < left['minY'], labels
        target = next(item for item in labels if item['role'] == '送达方')
        page.locator("#g_canvas canvas").first.click(position={
            'x': (target['minX'] + target['maxX']) / 2, 'y': (target['minY'] + target['maxY']) / 2})
        card = page.locator("#g_detail")
        expect(card).to_contain_text("送达方")
        expect(card).to_contain_text("ship_id")
        expect(card).not_to_contain_text("sold_id")
        card.get_by_role("button", name="确认业务关系", exact=True).click()
        assert page.evaluate("RVM.target").endswith("#送达方")
        page.evaluate("rvmClose()")
        assert not errors, errors


if __name__ == "__main__":
    test_quickstart()
