# Changelog

## [Unreleased]

## [0.2.2] - 2026-12-18

### Fixed

- git-branch `ops/state.sh save`: the SQL dump now ends with `PRAGMA user_version`, which `.dump` leaves out. Without it a restored database had user_version 0, so the numbered migrations ran again on every run. Projects on the git-branch backend should update; R2 state (a whole database file) was never affected.

## [0.2.1] - 2026-12-03

### Added

- Dead man's switch for scheduled jobs (python-cli, ts-cli): `ops/heartbeat.sh <name>` schedules an ntfy alert, "<name> missed its schedule", `NTFY_DEADMAN_AFTER` ahead under a fixed sequence id, replacing the previous run's; when the schedule stops firing, the last alert is delivered. The Actions workflow runs it as its last step after every run (`NTFY_DEADMAN_AFTER: "26h"`), and the launchd plist after the job (`.env.example` sets `26h`). A dry run only logs what it would schedule; it never fails the run. Needs `NTFY_URL` and ntfy server 2.16 or later.
- README: an Actions setup is done only when a run started by the schedule has appeared, with the `gh api` check and the disable/enable fix for a schedule GitHub never registered.

### Changed

- R2 `ops/state.sh restore`: when the object is missing, it now warns on stderr, naming the key and where it came from (argument, `R2_STATE_KEY`, or the default), instead of a quiet note on stdout. A missing or wrong `R2_STATE_KEY` in a local `.env` used to look like a normal first run.

## [0.2.0] - 2026-12-02

### Added

- `state_backend` question for GitHub Actions jobs: `git-branch` (default, unchanged) or `r2`, which keeps the SQLite state zstd-compressed in Cloudflare R2 (`shared/ops/state-r2.sh`, rendered as `ops/state.sh`). It's for state that is private or too big for a git branch. Restore starts empty only when the object is missing (404) and fails on any other error. `STATE_REQUIRE_EXISTING=1` makes a missing object an error too. Save refuses a database that fails `PRAGMA quick_check` and keeps the previous version as `backup/<key>`. It uses curl's SigV4 support, so no AWS CLI is needed.
- With `r2`, the workflow gets the `R2_*` secrets and variable and only `contents: read`; `.env.example`, README and CLAUDE.md describe the R2 setup.

### Changed

- The `schedule` choice for Actions is now labelled "runs while the Mac is off"; the state trade-off moved to `state_backend`.

## [0.1.0] - 2026-11-24

### Added

- Copier templates: baseline plus `ts-library`, `ts-cli`, `python-cli`, `python-service` and `react-web` shapes; baseline-only support for `expo`, `next` and `other`.
- `bin/new-project` to apply both layers, install and set up hooks.
- `schedule` question for CLI jobs: launchd (default) or GitHub Actions, which keeps the SQLite state as a SQL dump on a `state` branch (`ops/state.sh`).
- `default_branch` question (default `main`) for the branch CI runs on, for older repos on `master`.
- Shared design tokens (`tokens.css`, React Native `tokens.ts` with a drift check).
- Tests: rendering, the commit-msg hook, `copier update`, and end-to-end generation of every shape.

### Removed

- The cookiecutter Python CLI template (plate); it remains in the git history.
