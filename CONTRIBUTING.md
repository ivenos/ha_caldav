# Contributing

Everyone here follows the [Code of Conduct](.github/CODE_OF_CONDUCT.md).

## How to contribute

### Issues

- Report security issues privately, as [SECURITY.md](.github/SECURITY.md) describes.
- Read the [goals, non-goals and decisions](docs/architecture/README.md) before you propose a change.
- Open an issue first for new features, bigger changes and changes to a decision. Open the pull request once the maintainer agrees.

### Pull requests

- Small fixes don't need an issue.
- A pull request changes one thing. If it changes behavior, it includes tests and a changelog entry.
- At most five open pull requests per person. Drafts don't count.
- Only you and the maintainer add commits to your pull request.
- [`pytest`](https://docs.pytest.org/), [`ruff check`](https://docs.astral.sh/ruff/) and `ruff format --check` must pass.
- Fill in the pull request template.
- Pull requests are squash-merged. The title becomes the commit subject, so it follows [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/).
- Tick the [Contributor License Agreement](.github/CLA.md) box in the pull request description.

### AI tools

- You can use AI tools.
- Submit only changes you understand: the problem, what the change does and why it's built that way.
- Read and correct everything a tool wrote before you submit it.
- No autonomous agents. A person posts every issue, pull request and comment, or tells a tool to post it.
- Fill in "AI assistance" in the pull request template. If you didn't use AI, write "None".
- Only you and the maintainer can be co-authors of a commit.

## Development

### Build

[Python](https://www.python.org/) 3.14 in a virtual environment:

```bash
python3.14 -m venv .venv
version=$(sed -n 's/^pytest-homeassistant==//p' requirements_test.txt)
.venv/bin/pip install -r requirements_test.txt -c "https://raw.githubusercontent.com/home-assistant/core/$version/homeassistant/package_constraints.txt"
```

- `package_constraints.txt` holds the versions Home Assistant pins for its own dependencies, so the tests run on what users have instead of the newest release of each. CI takes the same file from the `homeassistant` package each run tests against.
- There is nothing to compile. [Home Assistant](https://www.home-assistant.io/) loads `custom_components/ha_caldav/` from its own `custom_components` folder.

### Tests

```bash
.venv/bin/pytest
.venv/bin/ruff check
.venv/bin/ruff format --check
```

- CI runs the unit tests against the Home Assistant pinned in `requirements_test.txt` and against the oldest one `hacs.json` allows with the minimum versions from `manifest.json`, on changes and daily.
- The compatibility tests always include the newest version of Home Assistant, without a waiting period.
- The live tests run against a real CalDAV server in throwaway [Docker](https://www.docker.com/) containers, which are removed afterwards:

```bash
tests/live-test.sh nextcloud             # also baikal, radicale, sogo
tests/live-test.sh nextcloud 31 -- -v    # an image tag, then pytest arguments
```

- CI runs the live tests against the current and previous [Nextcloud](https://nextcloud.com/) major, [Radicale](https://radicale.org/), [Baikal](https://sabre.io/baikal/) and [SOGo](https://www.sogo.nu/) as [mailcow](https://mailcow.email/) ships it, on changes and weekly.
- No hosted test accounts, [iCloud](https://www.icloud.com/calendar/) included.
- The end-to-end tests in `tests/e2e/` run a real Home Assistant with a real Radicale or Nextcloud in throwaway Docker containers and use them through the same API as the Home Assistant frontend:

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
- Comment only what the code can't show, in one or two lines.
- Scripts that a workflow or the maintainer runs live in `.github/scripts/`.

### Docs

- Write for someone who uses the project. Every sentence helps them install, use or configure it.
- The README takes a new user from the installation to normal use. No step needs something that only a later section explains.
- Its sections come in this order: Features, Installation, Usage, Configuration or Environment variables, sections only this project has, Documentation, License. Leave out the ones the project doesn't need, except the last two.
- Settings go in the README if one table covers them. Otherwise the README links the page that describes them.
- Special cases and long references go in `docs/<topic>.md`. Documentation in the README links these pages, first what most users need, then special cases, then Architecture and Contributing.
- Short bullets in plain words, one fact each, stated once. No reasons, no recommendations and no comparisons with other software.
- Change only the docs that your change makes wrong or incomplete. Open a separate pull request to reword something or add other sections.
- One line per paragraph or list item, no hard wraps.
- Links to files in this repository and image paths are relative. Link a project or tool at its first mention on each page.
- Features in the README lists what ha_caldav offers beyond Home Assistant's own CalDAV integration.
- In the README, which [HACS](https://hacs.xyz/) shows, HTML links and images are absolute and the logo is a plain `<img>` without `<picture>`.

### Adding an option

- The default in `const.py`, the field in the options flow in `config_flow.py`, and where it is read, usually `options.py`.
- The label and description in `strings.json` and in every file under `translations/`.
- A row in the README table.
- Document every option in the README.

### Config entries

- A change to the shape of the account key or an entity `unique_id` raises `MINOR_VERSION` in `config_flow.py` and gets a migration in `async_migrate_entry`.

### Translations

- `strings.json` is the source. Every key in it exists in all five files under `translations/`, `en.json` included, with the same `{placeholders}`.

### Commits

- Conventional Commits with a short imperative subject.
- If a commit changes several things, list them in the body under the names of the changelog sections, without Markdown headings. Include changes to CI and tests:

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
- Every commit that changes something for users adds an entry under `Unreleased`. Changes to CI, tests and internal code get none.
- An entry is one short sentence in plain words that anyone understands. Details belong in the README.
- If users have to do something after an update or can no longer do something that worked before, the entry starts with `**Breaking:**` and goes under `Changed` or `Removed`.
- If an entry comes from an issue or a pull request, it ends with the number: `(#12)`. The release turns the numbers into links.
- `sh .github/scripts/changelog.sh check` checks the format.

### Coding agents

- AGENTS.md is this file. Don't add CLAUDE.md, GEMINI.md or agent skills to the repository.
- Read the [goals, non-goals and decisions](docs/architecture/README.md) first. If a goal or decision that affects your change links a file, read that file too.
- If your task goes against a non-goal or a decision, tell the user which one. Look for a concrete case where it causes a problem, and describe that case in the pull request.
- Run the commands under Tests. Report what failed or didn't run.
- Fill in "AI assistance" with the tool, the model and what you wrote. The user checks it before submitting.
- Leave the boxes under Checklist and Contributor License Agreement to the user.
- Open a pull request only when the user asks, and as a draft.

## Maintenance

### Architecture

- [docs/architecture/README.md](docs/architecture/README.md) describes how the project works, its goals, its non-goals and its decisions. It always shows the current state: a pull request that changes a decision also updates its text, and decisions that no longer apply are removed.
- A non-goal is a whole area the project leaves out. A decision is a single change the project won't make, although someone is likely to propose it. Don't list what the code, the README or the docs already show.
- If a goal or decision needs a longer explanation, it also gets its own file, `docs/architecture/<topic>.md`. The README there sums it up and links the file. The file starts with what applies. `## Rationale and alternatives` gives the reasons and compares the other options, and `## Drawbacks` lists the disadvantages.
- If a decision comes from an issue or a pull request, it ends with the number, linked with the full URL: `([#12](https://github.com/ivenos/ha_caldav/issues/12))`.
- To refer to a line of `docs/architecture/README.md` in an issue, pull request or review, use a permalink. `gh browse docs/architecture/README.md:12 --commit -n` prints one.

### Releases

- To make a release, run the Release workflow and enter the new version. It has to be higher than the last release.
- If you enter no version, the workflow takes it from the `Unreleased` heading, written as `## [Unreleased] (1.2.0)`. If the heading names a version, only that version or a prerelease of it can be released.
- The workflow runs the tests, turns `Unreleased` into the new version, tags the commit and creates a draft release with `ha_caldav.zip` and the notes from `CHANGELOG.md`.
- The version of a prerelease ends in `-alpha.N`, `-beta.N` or `-rc.N`. A prerelease gets no section in the changelog. Its notes come from `Unreleased`, which stays as it is until the next release.
- If a run failed or you pushed a tag by hand, the tag has no release yet. Re-run the failed jobs, or run the Release workflow with the version of the tag.
- The workflow refuses a tag that is older than the newest release, unless it is a prerelease.
- A published release is final. Its tag and files can't change.
- The release notes also link the roadmap to Home Assistant Core on ivenos.de.
- The workflow sets the version in `manifest.json`. The one in the repository is a placeholder.
- HACS and the Marketplace show the README of the latest release, the Marketplace without the parts between the `ha-marketplace:exclude` comments.

### Dependencies

- [Renovate](https://docs.renovatebot.com/) opens pull requests for updates and for known vulnerabilities. [Dependabot](https://docs.github.com/en/code-security/dependabot) stays off.
- Renovate merges most updates on its own once CI passes. `.github/renovate.json` lists the ones the maintainer merges.
- After the first release, Renovate adds updates that affect users to the changelog under `Changed`. Don't update dependencies in other pull requests.
- [GitHub Actions](https://docs.github.com/en/actions) and base images use version tags, not commit SHAs or digests.
- If Renovate doesn't track a dependency, add its update to the changelog with `sh .github/scripts/changelog.sh dependency NAME FROM TO`.
- [hassfest](https://github.com/home-assistant/actions#hassfest) has no tagged release and runs from `master`.
- [caldav](https://github.com/python-caldav/caldav), [icalendar](https://github.com/PyCalendar/icalendar) and [vobject](https://github.com/py-vobject/vobject) follow Home Assistant core. `manifest.json` lists them as minimum versions, the ones the oldest supported Home Assistant pins. `requirements_test.txt` pins the versions the newest Home Assistant pins, its beta included, and Renovate takes them from the `rc` branch of core. The minimums move by hand.
- CI checks the pins in `requirements_test.txt` against the beta daily and on pushes to `main`, not when a release runs the tests.
- [python-dateutil](https://github.com/dateutil/dateutil) and [recurring-ical-events](https://github.com/PyCalendar/recurring-ical-events) are not listed in `manifest.json` or `requirements_test.txt`.
