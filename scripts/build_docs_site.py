#!/usr/bin/env python3
"""Stage the public documentation for the MkDocs site (DR-208).

The Markdown files stay where they are in the repository, so they keep rendering on
GitHub and Gitee. This script copies the selected pages into a staging directory that
MkDocs builds from:

- every README.md becomes index.md, and the root README.en.md becomes en.md;
- relative links between staged pages are kept, recomputed for the new location;
- relative links to images are kept and the image is copied;
- relative links to anything else in the repository (source, specs, LICENSE)
  become absolute GitHub URLs, so the site has no dead links;
- robots.txt points crawlers at the sitemap MkDocs writes;
- the Google Search Console verification file is written at the site root.

Usage:
    python scripts/build_docs_site.py            # stage into .site-src/
    mkdocs build                                  # build .site/ from it
"""
from __future__ import annotations

import argparse
import posixpath
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "https://github.com/cosmoplat-opensource/cosmo-datamind"
SITE_URL = "https://cosmoplat-opensource.github.io/cosmo-datamind/"
DEFAULT_OUT = ROOT / ".site-src"
# Google Search Console HTML-file verification for SITE_URL. The token is public by design
# (anyone can fetch the file); the Bing code is the default of BING_SITE_VERIFICATION in mkdocs.yml.
GOOGLE_VERIFICATION_FILE = "googlefdaed46da297ec41.html"
# IndexNow key (Bing, Yandex and others). Also public by design: the engines fetch
# SITE_URL/<key>.txt to confirm that URL submissions come from the site owner.
INDEXNOW_KEY = "efb324fd3592230fdfd5e45f03ac1cd6"

# Repository path -> path inside the site. Order does not matter; the nav lives in mkdocs.yml.
PAGES = {
    "README.md": "index.md",
    "README.en.md": "en.md",
    "QUICKSTART.md": "QUICKSTART.md",
    "QUICKSTART.en.md": "QUICKSTART.en.md",
    "INSTALL.md": "INSTALL.md",
    "ARCHITECTURE.md": "ARCHITECTURE.md",
    "CONTRIBUTING.md": "CONTRIBUTING.md",
    "SECURITY.md": "SECURITY.md",
    "examples/README-demo.md": "examples/README-demo.md",
    "docs/TUTORIAL-llm-build-qa.md": "docs/TUTORIAL-llm-build-qa.md",
    "docs/guide/README.md": "docs/guide/index.md",
    "docs/guides/mcp-claude-code.md": "docs/guides/mcp-claude-code.md",
    "docs/guides/mcp-claude-code.en.md": "docs/guides/mcp-claude-code.en.md",
    "docs/guides/own-database.md": "docs/guides/own-database.md",
    "docs/guides/own-database.en.md": "docs/guides/own-database.en.md",
    "docs/guides/excel-csv.md": "docs/guides/excel-csv.md",
    "docs/guides/excel-csv.en.md": "docs/guides/excel-csv.en.md",
    "docs/guides/postgres.md": "docs/guides/postgres.md",
    "docs/guides/postgres.en.md": "docs/guides/postgres.en.md",
    "docs/guides/result-actions.md": "docs/guides/result-actions.md",
    "docs/guides/result-actions.en.md": "docs/guides/result-actions.en.md",
    "docs/guides/mcp-clients.md": "docs/guides/mcp-clients.md",
    "docs/guides/mcp-clients.en.md": "docs/guides/mcp-clients.en.md",
    "docs/guides/faq.md": "docs/guides/faq.md",
    "docs/guides/faq.en.md": "docs/guides/faq.en.md",
    "docs/guides/agent-studio.md": "docs/guides/agent-studio.md",
    "docs/guides/agent-studio.en.md": "docs/guides/agent-studio.en.md",
    "docs/guides/ontology-contracts.md": "docs/guides/ontology-contracts.md",
    "docs/guides/ontology-contracts.en.md": "docs/guides/ontology-contracts.en.md",
    "docs/guides/field-governance.md": "docs/guides/field-governance.md",
    "docs/guides/field-governance.en.md": "docs/guides/field-governance.en.md",
    "docs/guides/governance-review.md": "docs/guides/governance-review.md",
    "docs/guides/governance-review.en.md": "docs/guides/governance-review.en.md",
    "docs/guides/build-qa-verification.md": "docs/guides/build-qa-verification.md",
    "docs/awards/README.md": "docs/awards/index.md",
    "docs/releases/README.md": "docs/releases/index.md",
    "docs/releases/README.en.md": "docs/releases/en.md",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"}

# Markdown inline links/images `](target)` and HTML `href="..."` / `src="..."`.
_MD_LINK = re.compile(r"(\]\()([^)\s]+)((?:\s+\"[^\"]*\")?\))")
_HTML_ATTR = re.compile(r"((?:href|src)=\")([^\"]+)(\")")
_FENCE = re.compile(r"^\s*(```|~~~)")
_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.IGNORECASE)


def _split_anchor(target: str) -> tuple[str, str]:
    path, sep, anchor = target.partition("#")
    return path, (sep + anchor if sep else "")


def rewrite_target(target: str, source: str, staged: str, root: Path, copies: dict[str, str]) -> str:
    """Return the link to write in the staged copy of ``source`` (both repository-relative)."""
    if _EXTERNAL.match(target):
        return target
    path, anchor = _split_anchor(target)  # pure "#anchor" targets were returned above
    repo_path = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
    if repo_path.startswith("../") or repo_path == "..":
        return target  # outside the repository; leave as written
    staged_dir = posixpath.dirname(staged) or "."
    if repo_path in PAGES:
        return posixpath.relpath(PAGES[repo_path], staged_dir) + anchor
    local = root / repo_path
    if local.is_file() and local.suffix.lower() in IMAGE_SUFFIXES:
        copies[repo_path] = repo_path
        return posixpath.relpath(repo_path, staged_dir) + anchor
    kind = "tree" if local.is_dir() else "blob"
    return f"{REPO_URL}/{kind}/master/{repo_path}{anchor}"


def rewrite_markdown(text: str, source: str, staged: str, root: Path, copies: dict[str, str]) -> str:
    """Rewrite links outside fenced code blocks and inline code spans."""
    out, in_fence = [], False
    for line in text.splitlines(keepends=True):
        if _FENCE.match(line):
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue
        parts = line.split("`")
        for i in range(0, len(parts), 2):  # even parts are outside inline code
            def fix(m: re.Match[str]) -> str:
                return m.group(1) + rewrite_target(m.group(2), source, staged, root, copies) + m.group(3)
            parts[i] = _HTML_ATTR.sub(fix, _MD_LINK.sub(fix, parts[i]))
        out.append("`".join(parts))
    return "".join(out)


def stage(out: Path = DEFAULT_OUT, root: Path = ROOT) -> list[str]:
    """Write the staged site sources into ``out`` (replaced) and return the staged page paths."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    copies: dict[str, str] = {}
    for source, staged in PAGES.items():
        text = (root / source).read_text(encoding="utf-8")
        target = out / staged
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rewrite_markdown(text, source, staged, root, copies), encoding="utf-8")
    for source, staged in sorted(copies.items()):
        target = out / staged
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / source, target)
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n", encoding="utf-8")
    (out / GOOGLE_VERIFICATION_FILE).write_text(
        f"google-site-verification: {GOOGLE_VERIFICATION_FILE}", encoding="utf-8")
    (out / f"{INDEXNOW_KEY}.txt").write_text(INDEXNOW_KEY, encoding="utf-8")
    return sorted(PAGES.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="staging directory (replaced)")
    args = parser.parse_args(argv)
    pages = stage(args.out)
    print(f"staged {len(pages)} pages into {args.out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
