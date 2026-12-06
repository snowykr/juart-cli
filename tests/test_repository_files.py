"""Checks on the repository files that the release workflow reads."""

import re
import tomllib
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_PYPROJECT = tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
_CHANGELOG = (_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")


def _release_notes(changelog: str, version: str) -> list[str]:
    """Return the lines that .github/workflows/release.yml extracts for a version."""
    notes: list[str] = []
    found = False
    for line in changelog.splitlines():
        if not found:
            found = line.startswith(f"## [{version}]")
        elif line.startswith("## ") or re.match(r"\[.*\]: ", line):
            break
        else:
            notes.append(line)
    return notes


def _entries(notes: list[str]) -> list[str]:
    return [line for line in notes if line.strip() and not line.startswith("#")]


def test_changelog_has_entries_for_the_package_version():
    # "Prepare release" builds the draft notes from this section and refuses an empty one.
    version = _PYPROJECT["project"]["version"]
    assert _entries(_release_notes(_CHANGELOG, version)), (
        f"CHANGELOG.md needs entries under '## [{version}]'"
    )


def test_changelog_keeps_unreleased_above_the_versions():
    headings = re.findall(r"^## \[([^\]]+)\]", _CHANGELOG, flags=re.MULTILINE)
    assert headings[0] == "Unreleased"
    assert len(headings) == len(set(headings))


def test_changelog_ships_in_the_source_distribution():
    include = _PYPROJECT["tool"]["hatch"]["build"]["targets"]["sdist"]["include"]
    assert "/CHANGELOG.md" in include


def _leftover_prereleases(changelog: str, version: str) -> list[str]:
    """Return the prerelease sections that .github/workflows/release.yml refuses."""
    if re.search(r"(a|b|rc)\d+$", version):
        return []
    pattern = rf"^## \[({re.escape(version)}(?:a|b|rc)\d+)\]"
    return re.findall(pattern, changelog, flags=re.MULTILINE)


def test_final_version_has_no_leftover_prerelease_sections():
    # The final section becomes the release notes, so it carries the prerelease entries.
    version = _PYPROJECT["project"]["version"]
    assert _leftover_prereleases(_CHANGELOG, version) == []


def test_leftover_prerelease_sections_are_found():
    changelog = (
        "## [Unreleased]\n\n## [1.2.0] - d\n\n- b\n\n## [1.2.0rc1] - d\n\n- a\n\n## [1.1.0]\n"
    )
    assert _leftover_prereleases(changelog, "1.2.0") == ["1.2.0rc1"]
    assert _leftover_prereleases(changelog, "1.2.0rc1") == []
    assert _leftover_prereleases(changelog, "1.1.0") == []
    assert _leftover_prereleases(changelog.replace("1.2.0rc1", "1.2.10rc1"), "1.2.0") == []
