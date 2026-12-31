"""页面脚本拆分(DR-258):index.html 不再写函数,脚本按顺序加载,顶层名字不重复。"""
import collections
import re
from html.parser import HTMLParser

from tests.ui_page import UI, page_scripts, page_source

INDEX = (UI / "index.html").read_text(encoding="utf-8")


class _InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inside, self.found = False, []

    def handle_starttag(self, tag, attrs):
        self.inside = tag == "script" and "src" not in dict(attrs)

    def handle_endtag(self, tag):
        self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.found.append(data)


def test_index_has_no_inline_functions():
    parser = _InlineScripts()
    parser.feed(INDEX)
    assert parser.found == ["I18N.apply()"]


def test_shared_helpers_load_first_and_startup_last():
    names = page_scripts()
    assert names[0] == "app-core" and names[-1] == "app-start"
    assert len(names) == len(set(names))
    assert all((UI / "modules" / f"{name}.js").is_file() for name in names)


def test_page_scripts_do_not_declare_the_same_name_twice():
    """各文件共用全局作用域,重名的 const/let 会让后一个文件整段失效。"""
    names = collections.Counter()
    for name in re.findall(r'src="/assets/modules/([\w-]+)\.js', INDEX):
        source = (UI / "modules" / f"{name}.js").read_text(encoding="utf-8")
        names.update(re.findall(r"^(?:async )?function\*? (\w+)|^(?:const|let) (\w+)", source, re.M))
    assert not [pair for pair, count in names.items() if count > 1]


def test_page_source_puts_scripts_back_in_order():
    source = page_source()
    marks = [source.index(text) for text in ("const $=s=>", "function mk(", "async function sparqlRun", "ROUTED_BY_HASH=false")]
    assert marks == sorted(marks) and source.rstrip().endswith("</html>")
