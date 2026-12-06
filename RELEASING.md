# Releasing juart-cli

juart-cli is published on [PyPI](https://pypi.org/project/juart-cli/) by three workflows:

| Workflow | File | Trigger | Result |
| --- | --- | --- | --- |
| CI | `.github/workflows/ci.yml` | pull requests, pushes to `main`, and the two workflows below | lint, tests, validated wheel and sdist, install checks |
| Prepare release | `.github/workflows/release.yml` | manual run on `main` | a draft GitHub release `vX.Y.Z` |
| Publish release | `.github/workflows/publish.yml` | a GitHub release is published | PyPI upload, release assets |

PyPI trusts `publish.yml` in the GitHub environment `pypi` as a trusted publisher (project `juart-cli`, owner `snowykr`, repository `juart-cli`). The upload uses OIDC, and the repository stores no PyPI token.

Hosted CI never runs physical FPGA tests.

## Version numbers

A version is `X.Y.Z`, or `X.Y.ZaN`, `X.Y.ZbN` or `X.Y.ZrcN` for a prerelease. The tag is `v` followed by the version. The version appears in three places, and CI fails when they differ:

- `version` in `pyproject.toml`
- `__version__` in `src/juart/__init__.py`
- the `juart-cli` entry in `uv.lock`

## Release steps

1. Create the branch `release/X.Y.Z` from the current `main`.
2. Run `uv version X.Y.Z`. It sets the version in `pyproject.toml` and updates `uv.lock`.
3. Set `__version__` in `src/juart/__init__.py` to the same version.
4. Edit `CHANGELOG.md`:
   - Rename `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD`, using the planned UTC publication date.
   - Add a new, empty `## [Unreleased]` section above it.
   - Update the link definitions at the end of the file: `[Unreleased]` compares `vX.Y.Z...HEAD`, and `[X.Y.Z]` compares the previous tag with `vX.Y.Z`.
   - Write each entry on one line. The section becomes the release notes, and GitHub renders a line break inside a release note as a line break.
   - A prerelease has its own section, `## [X.Y.ZrcN]`. For the final version, merge the entries of every prerelease section of that version (`aN`, `bN`, `rcN`) into `## [X.Y.Z]` and remove those sections, so the final section carries all entries since the last final release. **Prepare release** and `tests/test_repository_files.py` stop when a prerelease section of the final version remains.
5. Run the checks from [AGENTS.md](AGENTS.md). `tests/test_repository_files.py` fails when `CHANGELOG.md` has no entries for the new version.
6. Open a pull request to `main` titled `chore: prepare X.Y.Z release`, and squash-merge it after the required checks pass.
7. Run **Actions → Prepare release → Run workflow** on `main` (or `gh workflow run release.yml --ref main`). On any other branch the workflow skips its jobs. On `main` it:
   - runs CI on the `main` commit and reads the version from it;
   - stops if the tag `vX.Y.Z` exists, if a release or draft for that tag exists, or if the `## [X.Y.Z]` section of `CHANGELOG.md` has no entries;
   - creates a draft release `vX.Y.Z` that targets that commit, with the changelog section followed by GitHub's generated list of pull requests. A prerelease version marks the draft as a prerelease.
8. Review the draft on the Releases page: the target commit, the title and the notes. Edit the notes there if needed.
9. Click **Publish release**. Publishing by hand is required: a release published by a workflow with `GITHUB_TOKEN` does not start the publish workflow.

A draft is not a release: it creates no tag and uploads nothing to PyPI. To discard a draft, delete it on the Releases page and run **Prepare release** again.

## What the publish workflow does

Publishing the release creates the tag and starts **Publish release**, which runs four jobs in order:

1. `validate` checks that the tagged commit is part of the `main` history.
2. `checks` runs CI on the tagged commit. The `build` job also checks that the tag equals `v` plus the package version and that the prerelease flag of the release matches the version.
3. `publish` uploads the wheel and the sdist that `checks` built to PyPI. It runs in the `pypi` environment and waits for approval when that environment has protection rules.
4. `assets` attaches the same wheel and sdist, and a `SHA256SUMS` file, to the GitHub release.

Afterwards, confirm that <https://pypi.org/project/juart-cli/> shows the new version and that the release has three assets.

## When a job fails

Use **Re-run failed jobs** on the workflow run. It keeps the packages that the run already built and tested. **Re-run all jobs** builds them again and repeats the PyPI upload.

- **`validate` or `checks` fails.** Nothing has been uploaded. Re-run the failed jobs when the cause is temporary. When the code needs a change, merge the fix through a pull request and release it as a new version, because **Prepare release** stops when the tag exists. To reuse the version instead, delete the GitHub release and its tag before running **Prepare release** again; no file of that version is on PyPI.
- **`publish` fails.** Look at the [files on PyPI](https://pypi.org/project/juart-cli/#files) first. A file on PyPI cannot be replaced, and the workflow does not set `skip-existing`.
  - No file of this version is on PyPI: re-run the failed jobs.
  - Some files are on PyPI: re-run the failed jobs, which uploads the same files again. If PyPI rejects them, release the next patch version to publish a complete set.
- **`assets` fails.** The PyPI upload is complete. Re-run the failed job: it downloads the packages that this run built, writes `SHA256SUMS` again and uploads the assets that are missing. An attached asset with the same name, size and SHA-256 digest stays in place (when GitHub reports no digest, the job downloads the asset and hashes it); an incomplete or different one is replaced. The built packages stay available to the run for 14 days.
