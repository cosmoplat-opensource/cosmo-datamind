"""把页面脚本放回 index.html 原来的位置,供检查界面源码的测试使用(DR-258)。

测试关心页面有没有某段行为,不关心它写在哪个文件;脚本再拆分时只需改 index.html 里的清单。
"""
import pathlib
import re

UI = pathlib.Path(__file__).resolve().parents[1] / "ui"
MARK = "<!-- 页面脚本"


def page_scripts(ui=UI):
    """index.html 标记之后依次加载的页面脚本名。"""
    index = (ui / "index.html").read_text(encoding="utf-8")
    return re.findall(r'src="/assets/modules/([\w-]+)\.js', index[index.index(MARK):])


def page_source(ui=UI):
    """index.html 加上内联回去的页面脚本。"""
    index = (ui / "index.html").read_text(encoding="utf-8")
    head, tail = index[:index.index(MARK)], index[index.index(MARK):]
    body = "\n".join((ui / "modules" / f"{name}.js").read_text(encoding="utf-8") for name in page_scripts(ui))
    return head + "<script>" + body + "</script>" + tail[tail.rindex("</script>") + len("</script>"):]
