# Contributing

Everyone here follows the [Code of Conduct](.github/CODE_OF_CONDUCT.md).

## How to contribute

### Issues

- Ask questions with the Question form.
- Report security issues privately, as [SECURITY.md](.github/SECURITY.md) describes.
- Read the [decisions](docs/decisions/README.md) before you propose a change.
- Bigger changes, new features and anything that touches a decision start as an issue. Wait for the maintainer's go-ahead there before you open a pull request.
- A declined request is closed as not planned. It gets a row in the decisions if others would likely propose it again.

### Pull requests

- Small fixes go straight to a pull request.
- One concern per pull request, with tests and a changelog entry for behavior changes.
- At most five open pull requests per person. Drafts don't count.
- Only the author of a pull request and the maintainer commit to it.
- [`pytest`](https://docs.pytest.org/), [`ruff check`](https://docs.astral.sh/ruff/) and `ruff format --check` must pass.
- Fill in the pull request template. The test plan names the CalDAV server and what you exercised: the calendar, the to-do list or which actions.
- Pull requests are squash-merged. The title becomes the commit subject, so it follows [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/).
- Tick the [Contributor License Agreement](.github/CLA.md) box in the pull request description.

### AI tools

- AI tools are fine.
- You understand the problem, what your change does and why it's built that way.
- Read and correct everything a tool wrote before you submit it.
- No autonomous agents. Every issue, pull request and comment is posted by a person, or by a tool that person told to post it.
- Fill in "AI assistance" in the pull request template, with "None" if you used no AI.
- Commits name no co-authors besides the author of the pull request and the maintainer.

## Development

### Build

[Python](https://www.python.org/) 3.14 in a virtual environment:

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
```

- There is nothing to compile. [Home Assistant](https://www.home-assistant.io/) loads `custom_components/ha_caldav/` from its own `custom_components` folder.

### Tests

```bash
.venv/bin/pytest
.venv/bin/ruff check
.venv/bin/ruff format --check
```

- CI runs the unit tests against the Home Assistant pinned in `requirements_test.txt` and against the oldest one `hacs.json` allows with the minimum versions from `manifest.json`, on changes and daily.
- The live tests run against a real CalDAV server in throwaway [Docker](https://www.docker.com/) containers, which are removed afterwards:

```bash
tests/live-test.sh nextcloud             # also baikal, radicale
tests/live-test.sh nextcloud 31 -- -v    # an image tag, then pytest arguments
```

- CI runs the live tests against the current and previous [Nextcloud](https://nextcloud.com/) major, [Radicale](https://radicale.org/) and [Baikal](https://sabre.io/baikal/), on changes and weekly.
- No hosted test accounts, [iCloud](https://www.icloud.com/calendar/) included.
- The end-to-end tests in `tests/e2e/` run a real Home Assistant and a real Radicale in throwaway Docker containers and use them through the same API as the Home Assistant frontend:

```bash
.venv/bin/pytest -m e2e                                                            # the Home Assistant pinned in requirements_test.txt
HA_IMAGE=ghcr.io/home-assistant/home-assistant:2026.3.1 .venv/bin/pytest -m e2e    # another Home Assistant
E2E_CODE=/path/to/custom_components .venv/bin/pytest -m e2e                        # other code, such as a release
```

- CI doesn't run the end-to-end tests. Run them when a change alters what Home Assistant shows or does, and before every release.

### Code style

- Python 3.14, formatted with ruff, line length 88.
- Formatters run with their defaults and `.editorconfig`, and CI checks the formatting.
- Shell scripts pass [ShellCheck](https://www.shellcheck.net/) and [shfmt](https://github.com/mvdan/sh): `bash .github/scripts/shell-scripts.sh | xargs -0 shellcheck -S warning` and `bash .github/scripts/shell-scripts.sh | xargs -0 shfmt -d`.
- Docstrings on public functions. Private helpers only get one when the behavior is not obvious.
- American English in code, comments, tests and docs.
- A comment records only what the code can't show, in one or two lines.
- Scripts that a workflow or the maintainer runs live in `.github/scripts/`.

### Docs

- Write for someone who uses the project. Every sentence helps them install, use or configure it.
- The README covers what the project does, how to install it and how to use it. The full reference, such as every option or the API, lives in `docs/<topic>.md`, and the README links it. A reference that is short and is the usage itself stays in the README.
- The reference describes what each option does, without recommendations or claims like "better". The feature list may name what the project can do.
- Short bullets in plain words, one fact each. No subordinate clauses and no comparisons with other software.
- A rule is stated once, without its reasons.
- A pull request changes only the docs its change makes wrong or incomplete. Rewording and new sections go in pull requests of their own.
- One line per paragraph or list item, no hard wraps.
- Links to files in this repository and image paths are relative.
- Link a project or tool at its first mention on each page.
- In the README, which [HACS](https://hacs.xyz/) shows, HTML links and images are absolute and the logo is a plain `<img>` without `<picture>`.

### Adding an option

- The default in `const.py`, the field in the options flow in `config_flow.py`, and where it is read, usually `options.py`.
- The label and description in `strings.json` and in every file under `translations/`.
- A row in the README table.
- An option that is not in the README does not exist.

### Config entries

- A change to the shape of the account key or an entity `unique_id` raises `MINOR_VERSION` in `config_flow.py` and gets a migration in `async_migrate_entry`.

### Translations

- `strings.json` is the source. Every key in it exists in all five files under `translations/`, `en.json` included, with the same `{placeholders}`.

### Commits

- Conventional Commits with a short imperative subject.
- A commit that does more than one thing lists its changes in the body, under the changelog section names as plain words. Changes to CI and tests are listed there too:

```
Added
- Journal entries can be created and searched

Changed
- CI tests sharing with a second account

Fixed
- A time with a UTC offset was stored with a broken time zone
```

### Changelog

- `CHANGELOG.md` follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), with the sections in the order Security, Removed, Changed, Deprecated, Fixed, Added.
- Every commit that changes something for users adds its entry under `Unreleased`. CI, tests and refactoring stay out.
- The `Unreleased` heading can name the next version, such as `## [Unreleased] (1.2.0)`. It is higher than the last release. A release then takes only that version or a prerelease of it.
- An entry is one short sentence in plain words that anyone understands. Details belong in the README.
- What users have to act on after an update starts with `**Breaking:**` and goes under `Changed` or `Removed`.
- An entry that goes back to an issue or a pull request ends with its number: `(#12)`. The release turns the numbers into links.
- No emojis or arrow characters. Versions are joined with `->`.
- `sh .github/scripts/changelog.sh check` checks the format.

### Coding agents

- AGENTS.md is this file. Don't add CLAUDE.md, GEMINI.md or agent skills to the repository.
- Read the [decisions](docs/decisions/README.md) first, and the linked file of each decision your change touches.
- If your task goes against a decision, tell the user which one and check whether you bring a case or finding it doesn't cover. Name that case in the pull request.
- Run the commands under Tests. Report what failed or didn't run.
- Fill in "AI assistance" with the tool, the model and what you wrote. The user checks it before submitting.
- Leave the boxes under Checklist and Contributor License Agreement to the user.
- Open a pull request only when the user asks, and as a draft.

## Maintenance

### Decisions

- Every decision is a row in [docs/decisions/README.md](docs/decisions/README.md). IDs count up from ADR-0001.
- A row records a decision that rules out a change someone would likely propose. What the code, the README or the docs already show gets no row.
- A decision with weighed options or consequences for the design also gets a file `NNNN-title-with-dashes.md` in the [MADR 4.0.0 minimal format](https://github.com/adr/madr/blob/4.0.0/template/adr-template-minimal.md). Its row links the file, with the file's title as link text.
- A row that gets a file keeps its ID.
- Decisions aren't rewritten. A change of course gets a new ID, and the old row reads `Replaced by ADR-NNNN. ~~old decision~~`.
- A decision is discussed in its issue and lands with the pull request that implements it.
- A decision that goes back to an issue or a pull request ends with its number, linked with the full URL: `([#12](https://github.com/ivenos/ha_caldav/issues/12))`.
- `sh .github/scripts/decisions.sh` checks the table against the files.

### Releases

- Run the Release workflow with the new version, such as `1.5.0`, or leave it empty to take the version that the `Unreleased` heading names. It runs the tests, turns `Unreleased` into that version, tags the commit and builds a draft release with `ha_caldav.zip` and the notes from `CHANGELOG.md`.
- A prerelease such as `2.0.0-beta.1` or `2.0.0-rc.1` tags the commit without a section of its own. Its notes come from `Unreleased`, which the next release turns into its version.
- A tag pushed by hand builds the draft too, from the section of its version.
- A published release is final. Its tag and files can't change.
- The release notes also link the roadmap to Home Assistant Core on ivenos.de.
- The workflow sets the version in `manifest.json`. The one in the repository is a placeholder.
- HACS and the Marketplace show the README of the latest release, the Marketplace without the parts between the `ha-marketplace:exclude` comments.

### Dependencies

- [Renovate](https://docs.renovatebot.com/) opens the bumps and the fixes for known vulnerabilities. [Dependabot](https://docs.github.com/en/code-security/dependabot) stays off.
- Renovate merges every update on its own once CI passes, except for these, which the maintainer merges:
  - major updates, other than those of [GitHub Actions](https://docs.github.com/en/actions) and of tools that only build or test
  - updates of `actions/attest` and `softprops/action-gh-release`
  - a package that replaces another
- Renovate opens lock file maintenance and updates of test tools only on Saturdays and Sundays.
- From the first release on, Renovate adds the bumps that reach users to the changelog under `Changed`, not GitHub Actions, test tools or lock file refreshes. The release adds the numbers of their pull requests. Other pull requests don't bump dependencies.
- GitHub Actions and base images stay on version tags, not commit SHAs or digests.
- A dependency that Renovate doesn't track goes into the changelog with `sh .github/scripts/changelog.sh dependency NAME FROM TO`.
- [hassfest](https://github.com/home-assistant/actions#hassfest) has no tagged release and runs from `master`.
- [caldav](https://github.com/python-caldav/caldav), [icalendar](https://github.com/PyCalendar/icalendar) and [vobject](https://github.com/py-vobject/vobject) follow Home Assistant core. `manifest.json` lists them as minimum versions, the ones the oldest supported Home Assistant pins. `requirements_test.txt` pins the versions the newest Home Assistant pins, its beta included, and Renovate takes them from the `rc` branch of core. The minimums move by hand.
- CI checks the pins in `requirements_test.txt` against the beta daily and on pushes to `main`, not when a release runs the tests.
- [python-dateutil](https://github.com/dateutil/dateutil) and [recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events) are not listed in `manifest.json` or `requirements_test.txt`.
