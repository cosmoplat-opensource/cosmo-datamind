"""Documentation site staging, MkDocs config and Pages workflow — DR-208.

MkDocs itself is not installed in the test environment; the CI workflow builds the
site with --strict. These tests pin the staging rules and the publishing contract.
"""
from __future__ import annotations

import re
from importlib import import_module
from pathlib import Path

import pytest
import yaml

site = import_module("scripts.build_docs_site")
ROOT = site.ROOT
REPO = site.REPO_URL


def _nav_pages(nav):
    for item in nav:
        for value in item.values():
            if isinstance(value, list):
                yield from _nav_pages(value)
            else:
                yield value


def _load_mkdocs():
    # mkdocs.yml uses !ENV and a python tag; read it without executing either.
    class Loader(yaml.SafeLoader):
        pass
    Loader.add_constructor("!ENV", lambda loader, node: None)
    Loader.add_multi_constructor("tag:yaml.org,2002:python/", lambda loader, suffix, node: None)
    return yaml.load((ROOT / "mkdocs.yml").read_text(encoding="utf-8"), Loader=Loader)


@pytest.fixture(scope="module")
def staged(tmp_path_factory):
    out = tmp_path_factory.mktemp("site") / "src"
    pages = site.stage(out)
    return out, pages


def test_every_listed_page_exists_and_readmes_become_index_pages(staged):
    out, pages = staged
    assert all((ROOT / source).is_file() for source in site.PAGES)
    assert pages == sorted(site.PAGES.values())
    assert all((out / page).is_file() for page in pages)
    assert site.PAGES["README.md"] == "index.md" and site.PAGES["README.en.md"] == "en.md"
    assert not [p for p in pages if p.endswith("README.md") and p != "examples/README-demo.md"]


def test_nav_lists_exactly_the_staged_pages_and_build_paths_are_ignored():
    config = _load_mkdocs()
    assert sorted(_nav_pages(config["nav"])) == sorted(site.PAGES.values())
    assert config["docs_dir"] == ".site-src" and config["site_dir"] == ".site"
    assert config["site_url"] == site.SITE_URL
    assert config["validation"]["anchors"] == "warn" and config["validation"]["unrecognized_links"] == "warn"
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/.site-src/" in ignored and "/.site/" in ignored


def test_links_between_pages_follow_the_renamed_locations(staged):
    out, _ = staged
    en = (out / "en.md").read_text(encoding="utf-8")
    assert "](index.md)" in en  # README.md -> index.md
    examples = (out / "examples/README-demo.md").read_text(encoding="utf-8")
    assert "](../docs/guide/index.md#开发与测试)" in examples
    awards = (out / "docs/awards/index.md").read_text(encoding="utf-8")
    assert "](../../index.md)" in awards and "](../guide/index.md)" in awards


def test_images_are_copied_and_other_repository_files_link_to_github(staged):
    out, _ = staged
    index = (out / "index.md").read_text(encoding="utf-8")
    assert "](docs/img/clarify-demo.gif)" in index and (out / "docs/img/clarify-demo.gif").is_file()
    awards = (out / "docs/awards/index.md").read_text(encoding="utf-8")
    assert 'src="../img/awards/oscar_prize.jpeg"' in awards and (out / "docs/img/awards/oscar_prize.jpeg").is_file()
    en = (out / "en.md").read_text(encoding="utf-8")
    assert f"]({REPO}/blob/master/LICENSE)" in en
    assert f"]({REPO}/blob/master/specs/map.md)" in en
    guide = (out / "docs/guide/index.md").read_text(encoding="utf-8")
    assert f"]({REPO}/blob/master/domain_runs/README.md#验证)" in guide


def test_no_relative_link_points_outside_the_staged_site(staged):
    out, pages = staged
    link = re.compile(r"\]\(([^)\s]+)|(?:href|src)=\"([^\"]+)\"")
    for page in pages:
        text = (out / page).read_text(encoding="utf-8")
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        for match in link.finditer(text):
            target = (match.group(1) or match.group(2)).split("#")[0]
            if not target or re.match(r"^[a-z][a-z0-9+.-]*:|^//", target, re.I):
                continue
            assert (out / page).parent.joinpath(target).resolve().is_file(), f"{page}: {target}"


def test_code_blocks_and_inline_code_are_left_alone(tmp_path):
    copies: dict[str, str] = {}
    text = ("[a](LICENSE)\n```\n[b](LICENSE)\n```\n`[c](LICENSE)` [d](QUICKSTART.md#x) [e](#top) "
            "[f](https://example.com/x) [g](mailto:a@b.c) [h](../outside.md) [i](docs/) [j](LICENSE \"t\")\n")
    out = site.rewrite_markdown(text, "README.md", "index.md", ROOT, copies)
    assert out.startswith(f"[a]({REPO}/blob/master/LICENSE)\n```\n[b](LICENSE)\n```\n`[c](LICENSE)`")
    assert "[d](QUICKSTART.md#x)" in out and "[e](#top)" in out and "[f](https://example.com/x)" in out
    assert "[g](mailto:a@b.c)" in out and "[h](../outside.md)" in out
    assert f"[i]({REPO}/tree/master/docs)" in out and f'[j]({REPO}/blob/master/LICENSE "t")' in out
    assert copies == {}


def test_stage_replaces_old_output_and_writes_robots_with_sitemap(tmp_path, capsys):
    out = tmp_path / "src"
    out.mkdir()
    (out / "stale.md").write_text("old", encoding="utf-8")
    assert site.main(["--out", str(out)]) == 0
    assert not (out / "stale.md").exists()
    assert (out / "robots.txt").read_text(encoding="utf-8") == (
        f"User-agent: *\nAllow: /\nSitemap: {site.SITE_URL}sitemap.xml\n")
    assert (out / site.GOOGLE_VERIFICATION_FILE).read_text(encoding="utf-8") == (
        f"google-site-verification: {site.GOOGLE_VERIFICATION_FILE}")
    assert re.fullmatch(r"[0-9a-f]{32}", site.INDEXNOW_KEY)
    assert (out / f"{site.INDEXNOW_KEY}.txt").read_text(encoding="utf-8") == site.INDEXNOW_KEY
    assert f"staged {len(site.PAGES)} pages" in capsys.readouterr().out


def test_site_verification_meta_is_optional_and_injected_from_environment():
    config = (ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    for name in ("GOOGLE", "BAIDU"):
        assert f"!ENV [{name}_SITE_VERIFICATION, \"\"]" in config
    assert '!ENV [BING_SITE_VERIFICATION, "26857B445F72860DD264DB0DBAC9A2F1"]' in config
    template = (ROOT / "docs/site-overrides/main.html").read_text(encoding="utf-8")
    assert '{% if v.bing %}<meta name="msvalidate.01"' in template
    assert '{% if v.google %}<meta name="google-site-verification"' in template
    assert '{% if v.baidu %}<meta name="baidu-site-verification"' in template


def test_pages_workflow_builds_strictly_on_prs_and_deploys_only_from_master():
    workflow = yaml.safe_load((ROOT / ".github/workflows/docs-site.yml").read_text(encoding="utf-8"))
    triggers = workflow[True] if True in workflow else workflow["on"]
    assert triggers["push"] == {"branches": ["master"]} and "workflow_dispatch" in triggers
    assert "scripts/build_docs_site.py" in triggers["pull_request"]["paths"]
    assert workflow["permissions"] == {"contents": "read"}
    build, deploy = workflow["jobs"]["build"], workflow["jobs"]["deploy"]
    commands = " ; ".join(step.get("run", "") for step in build["steps"])
    assert "pip install -r requirements-docs.txt" in commands
    assert "python scripts/build_docs_site.py" in commands and "mkdocs build --strict" in commands
    upload = next(s for s in build["steps"] if s.get("uses", "").startswith("actions/upload-pages-artifact@"))
    assert upload["if"] == "github.event_name != 'pull_request'" and upload["with"]["path"] == ".site"
    assert deploy["if"] == "github.event_name != 'pull_request'" and deploy["needs"] == "build"
    assert deploy["permissions"] == {"contents": "read", "pages": "write", "id-token": "write"}
    # IndexNow 通知在发布之后，失败不影响发布
    names = [s.get("id") or s.get("name") for s in deploy["steps"]]
    ping = next(s for s in deploy["steps"] if "indexnow_ping.py" in s.get("run", ""))
    assert names.index("deployment") < names.index(ping["name"]) and ping["continue-on-error"] is True
    assert deploy["environment"]["name"] == "github-pages"


def test_docs_requirements_are_pinned_and_kept_out_of_service_requirements():
    lines = [line for line in (ROOT / "requirements-docs.txt").read_text(encoding="utf-8").splitlines()
             if line and not line.startswith("#")]
    assert lines and all(re.fullmatch(r"[a-z0-9-]+==[0-9.]+", line) for line in lines)
    assert {line.split("==")[0] for line in lines} >= {"mkdocs", "mkdocs-material", "jieba"}
    for name in ("requirements.txt", "requirements-dev.txt"):
        assert "mkdocs" not in (ROOT / name).read_text(encoding="utf-8")


def test_staged_paths_are_relative_and_inside_the_output():
    for source, staged in site.PAGES.items():
        assert not Path(source).is_absolute() and not Path(staged).is_absolute()
        assert ".." not in Path(staged).parts


def test_indexnow_payload_keeps_only_this_sites_urls():
    ping = import_module("scripts.indexnow_ping")
    xml = (f"<urlset><url><loc>{site.SITE_URL}</loc></url><url><loc> {site.SITE_URL}en/ </loc></url>"
           "<url><loc>https://example.com/x</loc></url></urlset>")
    urls = ping.sitemap_urls(xml)
    assert urls == [site.SITE_URL, f"{site.SITE_URL}en/"]
    body = ping.payload(urls)
    assert body["host"] == "cosmoplat-opensource.github.io"
    assert body["key"] == site.INDEXNOW_KEY
    assert body["keyLocation"] == f"{site.SITE_URL}{site.INDEXNOW_KEY}.txt"
    assert body["urlList"] == urls
