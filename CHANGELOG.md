# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.0.0] - 2026-12-11

First public release. The plugin now does what its name promises: a solve is
valued once and that value is never recalculated.

### Fixed

- The second solver no longer receives the initial value. The scoring curve is
  now `max(initial - decay * (n - 1), minimum)` for solver `n`; the previous
  implementation repeated the initial value for solver 2 and shifted the whole
  curve by one step.
- The teams-mode scoreboard (`/api/v1/scoreboard` with `user_mode=teams`) no
  longer fails with `AttributeError: Could not locate column in row for column
  'team_id'`; user standings carry `team_id` again and team pages list their
  members.
- The admin scoreboard, its CSV export and the statistics endpoints
  (`/api/v1/statistics/scores/distribution`,
  `/api/v1/statistics/progression/matrix`) no longer raise
  `DetachedInstanceError`; they read the same admin-aware standings as core.
- Snapshot values are computed from the solve count at insert time rather than
  from a possibly stale `Challenges.value`, so two solves in the same request
  cannot be awarded the same value.
- Admin forms reject negative `initial`/`decay`/`minimum` in the browser as well
  as on the server.

### Added

- A Python test suite (57 tests) that runs inside a real CTFd checkout and
  covers the scoring chain, the floor, snapshot immutability, hidden and banned
  accounts, users and teams standings, awards, freeze, CSV export, statistics,
  the admin pages, challenge and solve lifecycle, the migration and the
  compatibility guard.
- A compatibility check that refuses to activate the score patches on a CTFd
  whose API no longer matches, logging the exact missing attribute instead of
  producing wrong scores. The tested range is CTFd 3.8.4 – 3.8.9.
- Continuous integration: ruff plus the test suite against CTFd 3.8.4, 3.8.8
  and 3.8.9, and a release workflow that builds the plugin zip, publishes its
  SHA-256 checksum and creates the GitHub release from this file.
- `pyproject.toml` (ruff, line length 100), `.editorconfig`, `.gitignore`,
  `CONTRIBUTING.md`, `SECURITY.md`, branding assets and this changelog.

### Changed

- The migration is idempotent: it creates the snapshot table only when it is
  missing, so starting CTFd twice, or upgrading an installation that already
  has the table, is safe. The Alembic revision is now `fd000001`.
- Timestamps are generated with a timezone-aware clock and stored as naive UTC,
  replacing the deprecated `datetime.utcnow()`.
- The plugin no longer guesses its directory name. Templates and assets are
  served from `/plugins/<directory name>/...` computed at import time, so
  cloning the repository under any name works.
- Deleting a challenge removes its snapshots; orphaned snapshots left behind by
  bulk deletes are purged at start-up.
- The module is typed and documented; `ruff check .` and
  `ruff format --check .` pass.
- Removed the legacy `load()` workaround that reset the Alembic version row to
  `NULL`; the idempotent migration replaces it.

### Removed

- Compiled `__pycache__` files from the repository.

### Notes

- Every recorded solve consumes a decay step, including solves by hidden or
  banned accounts. Core `linear` counts only visible solves and gives solver 2
  the value solver 1 received; here hiding an account never changes what a
  later solver earns.
- Solves that predate the installation have no snapshot and fall back to the
  challenge's current value in standings. Install the plugin before the event
  starts.

[Unreleased]: https://github.com/reneget/CTFd_better_dynamic_score/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/reneget/CTFd_better_dynamic_score/releases/tag/v1.0.0
