"""The English, Japanese and Korean documents stay structurally identical.

Prose is translated; everything else must match: the heading tree, the table
shapes and the fenced code blocks. Whole-line ``#`` comments inside a code
block are the only part of a block that may be translated.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.ja.md", "README.ko.md")
GUIDES = ("docs/user-guide.en.md", "docs/user-guide.ja.md", "docs/user-guide.ko.md")

_FENCE = re.compile(r"\s*(```|~~~)(.*)")
_HEADING = re.compile(r"(#{1,6})\s+\S")
_CODE_SPAN = re.compile(r"`[^`]*`")
_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_CELL_BORDER = re.compile(r"(?<!\\)\|")


def _path(name):
    # Document names use "/" on every platform.
    return ROOT.joinpath(*name.split("/"))


def _parse(name):
    """Return heading levels, table row widths, code blocks and link targets."""
    headings, tables, blocks, links = [], [], [], []
    fence = None
    for line in _path(name).read_text(encoding="utf-8").splitlines():
        match = _FENCE.match(line)
        if fence is None and match:
            fence = match.group(1)
            indent = len(line) - len(line.lstrip())
            blocks.append([match.group(2).strip()])
            continue
        if fence is not None:
            if line.strip() == fence:
                fence = None
                continue
            body = line[indent:] if line[:indent].strip() == "" else line.lstrip()
            # Only a comment line may differ between languages.
            blocks[-1].append("#" if body.lstrip().startswith("#") else body.rstrip())
            continue
        heading = _HEADING.match(line)
        if heading:
            headings.append(len(heading.group(1)))
        prose = _CODE_SPAN.sub("", line)
        if line.lstrip().startswith("|"):
            tables.append(len(_CELL_BORDER.findall(prose)))
        links.extend(_LINK.findall(prose))
    assert fence is None, f"{name}: unterminated code block"
    return headings, tables, blocks, links


@pytest.mark.parametrize("names", [READMES, GUIDES], ids=["readme", "guide"])
def test_translations_share_headings_tables_and_code_blocks(names):
    reference, *translations = names
    headings, tables, blocks, _ = _parse(reference)
    assert headings and blocks
    for name in translations:
        other_headings, other_tables, other_blocks, _ = _parse(name)
        assert other_headings == headings, f"{name}: heading tree differs from {reference}"
        assert other_tables == tables, f"{name}: table shape differs from {reference}"
        assert len(other_blocks) == len(blocks), f"{name}: code block count differs"
        for index, (expected, actual) in enumerate(zip(blocks, other_blocks), start=1):
            assert actual == expected, f"{name}: code block {index} differs from {reference}"


@pytest.mark.parametrize("name", GUIDES)
def test_guide_relative_links_resolve(name):
    base = _path(name).parent
    for link in _parse(name)[3]:
        target = link.split("#", 1)[0]
        if not target or re.match(r"[a-z][a-z0-9+.-]*:", target):
            continue
        assert base.joinpath(*target.split("/")).exists(), f"{name}: broken link {link}"


@pytest.mark.parametrize("name", READMES)
def test_readme_links_are_absolute(name):
    # README.md is also the PyPI project description, where relative links break.
    links = _parse(name)[3]
    assert links
    for link in links:
        assert link.startswith("https://"), f"{name}: link is not absolute: {link}"
