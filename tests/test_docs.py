"""The English, Japanese and Korean documents stay structurally identical.

Prose is translated; everything else must match: the heading tree, the table
shapes, the fenced code blocks and the literals quoted in code spans.
Whole-line ``#`` comments inside a code block are the only part of a block
that may be translated. The options, commands and environment variables the
documents name are the ones the program has.
"""

import re
import tomllib
from pathlib import Path

import pytest

from juart import cli
from juart.commands import ALIASES, COMMANDS

ROOT = Path(__file__).resolve().parents[1]
READMES = ("README.md", "README.ja.md", "README.ko.md")
GUIDES = ("docs/user-guide.en.md", "docs/user-guide.ja.md", "docs/user-guide.ko.md")

_FENCE = re.compile(r"\s*(```|~~~)(.*)")
_HEADING = re.compile(r"(#{1,6})\s+\S")
_CODE_SPAN = re.compile(r"`[^`]*`")
_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_CELL_BORDER = re.compile(r"(?<!\\)\|")
_COMMAND = re.compile(r":([a-z!]+)")
_VARIABLE = re.compile(r"JUART_[A-Z_]+")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_TIMEOUTS = {
    "--connect-timeout": (cli.MIN_TIMEOUT, cli.MAX_IO_TIMEOUT),
    "--write-timeout": (cli.MIN_TIMEOUT, cli.MAX_IO_TIMEOUT),
    "--memory-timeout": (cli.MIN_TIMEOUT, cli.MAX_MEMORY_TIMEOUT),
}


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


def _prose_lines(name):
    """Yield the lines outside fenced code blocks."""
    fence = None
    for line in _path(name).read_text(encoding="utf-8").splitlines():
        match = _FENCE.match(line)
        if fence is None and match:
            fence = match.group(1)
        elif fence is not None:
            if line.strip() == fence:
                fence = None
        else:
            yield line


def _code_spans(name):
    return {span[1:-1] for line in _prose_lines(name) for span in _CODE_SPAN.findall(line)}


def _option_rows(name):
    """Map each table row whose first cell is an option to its first cell and line."""
    rows = {}
    for line in _prose_lines(name):
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) > 2 and cells[1].startswith("`--"):
            rows[cells[1]] = line
    return rows


def _option_usages():
    """Return each long option as the documents write it, mapped to its parser action."""
    usages = {}
    for action in cli.parser()._actions:
        option = max(action.option_strings, key=len)
        if action.nargs == 0:
            usage = option
        elif action.choices:
            usage = f"{option} {{{','.join(action.choices)}}}"
        else:
            usage = f"{option} {action.metavar or action.dest.upper()}"
        usages[usage] = action
    return usages


@pytest.mark.parametrize("names", [READMES, GUIDES], ids=["readme", "guide"])
def test_translations_quote_the_same_literals(names):
    # A message, option or name quoted in one language is quoted in all three.
    reference, *translations = names
    spans = _code_spans(reference)
    assert spans
    for name in translations:
        other = _code_spans(name)
        assert sorted(other - spans) == [], f"{name}: code spans missing from {reference}"
        assert sorted(spans - other) == [], f"{name}: code spans of {reference} are missing"


@pytest.mark.parametrize("name", READMES)
def test_readme_options_table_lists_the_parser_options(name):
    documented = set()
    for cell in _option_rows(name):
        documented.update(span[1:-1] for span in _CODE_SPAN.findall(cell))
    assert documented == set(_option_usages())


@pytest.mark.parametrize("name", [*READMES, *GUIDES])
def test_timeout_rows_state_the_parser_range_and_default(name):
    rows = _option_rows(name)
    for usage, action in _option_usages().items():
        if action.dest.endswith("_timeout"):
            numbers = set(_NUMBER.findall(_CODE_SPAN.sub("", rows[f"`{usage}`"])))
            expected = {
                f"{value:g}" for value in (*_TIMEOUTS[action.option_strings[0]], action.default)
            }
            assert expected <= numbers, f"{name}: {usage} row lacks {sorted(expected - numbers)}"


@pytest.mark.parametrize("name", [*READMES, *GUIDES])
def test_documented_commands_exist(name):
    names = {match.group(1) for span in _code_spans(name) if (match := _COMMAND.match(span))}
    assert names
    assert sorted(names - {*COMMANDS, *ALIASES}) == []


@pytest.mark.parametrize("name", GUIDES)
def test_guide_names_every_command_and_alias(name):
    names = {match.group(1) for span in _code_spans(name) if (match := _COMMAND.match(span))}
    assert sorted({*COMMANDS, *ALIASES} - names) == []


def test_documented_environment_variables_are_read_by_the_code():
    sources = [*ROOT.joinpath("src").rglob("*.py"), *ROOT.joinpath("tests").glob("test_*.py")]
    code = "".join(
        path.read_text(encoding="utf-8") for path in sources if path != Path(__file__).resolve()
    )
    for name in (*READMES, *GUIDES):
        for variable in _VARIABLE.findall(_path(name).read_text(encoding="utf-8")):
            assert variable in code, f"{name}: {variable} is not read by the code"


def test_notice_files_ship_as_license_files():
    # The guides point to these files for the licence and the third-party notices.
    project = tomllib.loads(_path("pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["license-files"] == ["LICENSE", "src/juart/examples/NOTICE"]
    for name in project["license-files"]:
        assert _path(name).is_file(), name
        assert any(f"/{name})" in _path(guide).read_text(encoding="utf-8") for guide in GUIDES), (
            name
        )
