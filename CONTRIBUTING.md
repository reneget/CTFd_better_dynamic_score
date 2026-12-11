# Contributing

Thanks for taking the time to improve Fixed Dynamic.

## Development setup

The plugin is a CTFd plugin, so it is developed inside a CTFd checkout:

```bash
git clone https://github.com/CTFd/CTFd.git
git clone https://github.com/reneget/CTFd_better_dynamic_score.git \
  CTFd/CTFd/plugins/fixed_dynamic
cd CTFd
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest ruff==0.17.7

python -m pytest CTFd/plugins/fixed_dynamic/tests -q
ruff check CTFd/plugins/fixed_dynamic
ruff format --check CTFd/plugins/fixed_dynamic
```

The suite creates its own in-memory database, enables plugins and destroys the
application after each test, so it does not touch an existing CTFd instance.

## What a change must include

- **A test that fails without the change.** The suite is small on purpose: every
  test names a behaviour a user can observe. If a fix cannot be expressed as a
  test, explain why in the pull request.
- **No silent version drift.** The score functions are copies of CTFd core. If
  you touch one, add its module and attribute to `PATCHED_MODULES` /
  `_compatibility_problems` so an unsupported CTFd is refused with a message
  instead of scoring silently wrong.
- **`ruff check .` and `ruff format --check .` pass.** Line length is 100.
- **No `datetime.utcnow()`.** Use `_utcnow()`; CTFd stores naive UTC.
- **No hard-coded plugin directory.** Use `PLUGIN_DIR`, `ASSETS_ROUTE` and
  `TEMPLATES_ROUTE`.

## Commit messages

[Conventional Commits](https://www.conventionalcommits.org/) are used:

```
fix(scoring): award initial - decay * (n - 1) to solver n
feat(ci): test against CTFd 3.8.4, 3.8.8 and 3.8.9
docs: describe the hidden-account trade-off
```

`feat`, `fix`, `perf`, `refactor`, `test`, `docs`, `build`, `ci`, `chore` are
accepted. A breaking change gets `!` after the type and a `BREAKING CHANGE:`
footer.

## Release checklist

1. `ruff check .` and `ruff format --check .` are clean.
2. The suite passes on the whole CTFd matrix (the CI does this on every push).
3. `CHANGELOG.md` has a dated `## [x.y.z]` section; the release workflow copies
   it into the GitHub release.
4. Tag `vX.Y.Z` and push the tag. The workflow builds the zip and its
   `.sha256` and creates the release.

## Reporting a bug

Open an issue with the CTFd version (`CTFd.__version__`), the plugin version,
the scoring parameters of the challenge and, if a score is wrong, the sequence
of solves. A failing test in the issue is the fastest possible fix.
