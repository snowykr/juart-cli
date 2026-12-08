# Repository Guidelines

## Layout and checks

- juart-cli is a Python 3.12+ package managed with [uv](https://docs.astral.sh/uv/). `pyproject.toml` and `uv.lock` define the build (Hatchling), the dependencies and the tool settings.
- `src/juart/` is the package: `cli.py` (entry point `juart`), `terminal.py`, `session.py`, `commands.py`, `macros.py`, `memory.py`, `logging.py`, `shell.py`, and `backends/` (`quartus.py` for Windows and Linux, `macos.py` for macOS). `src/juart/examples/` holds the bundled Tcl scripts and FPGA test designs that ship in the wheel.
- `tests/` is the pytest suite. By default it uses fakes and needs no board, cable or Quartus installation.
- `docs/` holds the user guides. `.github/workflows/` holds CI and the release workflows, and `.github/rulesets/main.json` records the protection of `main`.
- Run these from the repository root before every commit:

  ```bash
  uv sync --frozen --dev
  uv run --frozen ruff check src tests
  uv run --frozen ruff format --check src tests
  uv run --frozen python -m pytest -q
  actionlint .github/workflows/*.yml   # after a workflow change; CI uses actionlint 1.7.12 with ShellCheck
  ```

- After a packaging change, also run `uv lock --check`, `uv build` and `uvx --from twine==7.0.0 twine check --strict dist/*`. `dist/` stays out of Git.
- CI runs the tests on Linux, Windows and macOS with Python 3.12, and on Linux with Python 3.14. Tests pass under any umask (CI uses 022) and guard platform-specific code.

## Branches, CI and releases

- Work on a branch named `feat/…`, `fix/…`, `refactor/…`, `docs/…`, `ci/…`, `chore/…` or `release/X.Y.Z`, and open the pull request against `main`. `main` changes only through pull requests, and they are squash-merged.
- Merge after the required CI checks pass and parang reports an APPROVED verdict for the current head. Administrator bypass is permitted when repository rules block the merge. Fix non-blocking review findings or track them in follow-up issues; a finding-free review is not required. Never bypass failing required checks.
- `.github/workflows/ci.yml` runs `Pytest (<os>, Python <version>)`, `build` (actionlint, Ruff, version validation, wheel and sdist, Twine) and `install (<os>)` (pip and uv installs of the built packages). Actions are pinned by commit SHA and uv by version.
- `.github/rulesets/main.json` lists CI job names as required status checks. Rename a job or change a matrix entry only together with the ruleset.
- `ci.yml` is also called by `release.yml` ("Prepare release") and `publish.yml` ("Publish release"). A change to CI changes what gates a release.
- The version changes only in a release pull request, as [RELEASING.md](RELEASING.md) describes. Other pull requests leave `pyproject.toml` `version`, `src/juart/__init__.py` `__version__` and the `juart-cli` entry in `uv.lock` unchanged.
- A pull request that changes what users see adds a one-line entry under `## [Unreleased]` in [CHANGELOG.md](CHANGELOG.md).

## Hardware safety

- Hosted CI never runs physical FPGA tests; `ci.yml` sets `JUART_RUN_HARDWARE=0`.
- Tests that touch a board or native libraries are opt-in through `JUART_RUN_*` environment variables (`JUART_RUN_HARDWARE`, `JUART_RUN_QUARTUS_MEMORY`, `JUART_RUN_MACOS_MEMORY`, `JUART_RUN_MACOS_LOADER`, `JUART_RUN_MACOS_FIXTURES`). Leave them unset unless the task is a hardware run.
- Ask the board owner before any step that needs the board, including `juart --list-cables`, connecting, programming and the opt-in tests. Name the exact command and wait for the answer.
- Test designs are loaded into SRAM only. Nothing is written to configuration flash.
- Vendor tool output, vendor help text and vendor HDL are never committed. Describe a vendor result in your own words, and keep captured output outside the repository.

## Documentation and PRs

- Write repository documentation, commit messages, and GitHub issue and pull request titles and bodies in English. Commits and pull request titles follow Conventional Commits.
- The user documentation exists in three languages: `README.md`, `README.ja.md`, `README.ko.md` and `docs/user-guide.en.md`, `.ja.md`, `.ko.md`. Update all six in the same pull request when behaviour, a message, a command or a limit changes.
- Documentation states what the software does in plain, positive sentences.
- A pull request body has a **Summary** and a **Verification** section. Verification lists the checks that ran, with platforms and counts, and names what was not run. It claims only what was verified.
