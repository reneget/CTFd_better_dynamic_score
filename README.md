<p align="center">
  <img src="docs/branding/banner.png" alt="Fixed Dynamic: points decay for new solves, and what a team earned never changes" width="100%">
</p>

<p align="center">
  <a href="https://github.com/reneget/CTFd_better_dynamic_score/actions/workflows/tests.yml"><img src="https://github.com/reneget/CTFd_better_dynamic_score/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/reneget/CTFd_better_dynamic_score/releases/latest"><img src="https://img.shields.io/github/v/release/reneget/CTFd_better_dynamic_score?display_name=tag" alt="latest release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/reneget/CTFd_better_dynamic_score" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/CTFd-3.8.x-1f72b8" alt="CTFd 3.8.x">
  <img src="https://img.shields.io/badge/python-3.11-3776AB" alt="Python 3.11">
</p>

# Fixed Dynamic

A CTFd challenge type with dynamic decay that **never reprices a solve**.

CTFd's built-in `linear` and `logarithmic` functions are retroactive: the
scoreboard recomputes every solve with the challenge's *current* value, so when
a late team solves a challenge, everybody who solved it earlier loses points.
Players notice, and it looks like a bug because it is one.

`Fixed Dynamic` values a solve once, at solve time, and stores that number
forever. Solver *n* receives

```
max(initial - decay * (n - 1), minimum)
```

so the first solver always gets `initial`, every later solver gets one `decay`
step less, and the value never drops below `minimum`. Editing the challenge
afterwards only changes what *future* solves earn.

## The problem, concretely

Starting at 500 points with a decay of 50 and a floor of 100, here is what the
scoreboard shows after three solvers:

| | Core `linear` | Fixed Dynamic |
|---|---|---|
| Solver 1's solve | 400 | **500** |
| Solver 2's solve | 400 | **450** |
| Solver 3's solve | 400 | **400** |
| Total credited | 1200 | 1350 |
| Admin raises `initial` to 800 | all three become 700 (2100 total) | past solves unchanged; the 4th solve earns 650 |

Core recomputes every row with the current value, so all three solves are worth
the *last* value — solver 2 is awarded exactly what solver 1 was awarded. Here
the curve actually moves. The floor works the same in both: once the curve
reaches `minimum` it stops there.

## How it works

```mermaid
flowchart LR
    A["POST /api/v1/challenges/attempt<br/>correct flag"] --> B["Solves before_insert<br/>lock challenge row<br/>count existing solves"]
    B --> C["awarded = max(initial - decay*(n-1), minimum)<br/>stash on the solve"]
    C --> D[("fixed_dynamic_awarded_values<br/>solve_id · awarded_value · created")]
    D --> E["after_insert stores the snapshot<br/>challenges.value = value of solve n+1"]
    D --> F["standings: SUM(COALESCE(awarded_value, challenges.value))"]
    F --> G["/scoreboard · /api/v1/scoreboard<br/>/scoreboard/top/N · admin pages<br/>statistics · CSV export"]
```

1. **At solve time** a SQLAlchemy `before_insert` listener on `Solves` takes a
   row lock on the challenge, counts the solves that already exist and computes
   the award from that count — not from the possibly stale `challenges.value`.
   Two simultaneous solves therefore cannot both be treated as the first one.
2. **The snapshot** is written to `fixed_dynamic_awarded_values` by an
   `after_insert` listener. It is a plain integer row keyed by `solve_id`.
3. **Standings** sum the snapshots with `COALESCE(awarded_value,
   challenges.value)`. The fallback covers solves that existed before the plugin
   was installed, which have no snapshot.
4. **Deleting** a solve deletes its snapshot (`after_delete` plus the foreign key
   cascade); deleting a challenge deletes the snapshots of all its solves.
   Orphans left behind by a bulk `DELETE` are purged at start-up.

CTFd 3.8.x does not expose a scoring hook, so the plugin replaces
`get_standings`, `get_user_standings`, `get_team_standings`,
`get_scoreboard_detail`, `Users.get_score` and `Teams.get_score` — and the
module-level copies that CTFd imported at start-up — with drop-in equivalents.
Those copies are version specific. On a CTFd whose API does not match, the plugin
logs what is missing and **refuses to activate the score patches** instead of
quietly producing wrong scores.

## Requirements

- CTFd **3.8.4 – 3.8.9** (tested), SQLite, MySQL or PostgreSQL
- Python 3.11 (the interpreter CTFd ships)
- No extra Python packages

## Installation

### Docker Compose

CTFd's compose file mounts the whole checkout at `/opt/CTFd`. Put the plugin in
the plugins directory and restart:

```bash
git clone https://github.com/reneget/CTFd_better_dynamic_score.git \
  CTFd/CTFd/plugins/fixed_dynamic
docker compose restart ctfd
```

If you keep your compose project elsewhere, add the plugin as its own volume:

```yaml
services:
  ctfd:
    volumes:
      - .data/CTFd/logs:/var/log/CTFd
      - .data/CTFd/uploads:/var/uploads
      - ./plugins/fixed_dynamic:/opt/CTFd/CTFd/plugins/fixed_dynamic:ro
```

The plugin directory may have any name; template and asset URLs are derived
from it at import time.

### Manual (virtualenv or system Python)

```bash
cd /path/to/CTFd/CTFd/plugins
git clone https://github.com/reneget/CTFd_better_dynamic_score.git fixed_dynamic
# restart your WSGI server / `ctfd serve` / systemd unit
```

The migration runs automatically on start-up through CTFd's plugin migration
helper and is idempotent: running it twice, or on an installation that already
has the snapshot table, is safe.

### Creating a challenge

In **Admin → Challenges → Create**, choose the type **Fixed Dynamic** and set:

| Field | Meaning |
|---|---|
| `initial` | points for the first solve (≥ 0) |
| `decay` | points removed per solve (≥ 0) |
| `minimum` | floor; a solve is never worth less (≥ 0, ≤ `initial`) |

The same fields are accepted by the API:

```bash
curl -s -X POST "$CTFD/api/v1/challenges" \
  -H "Authorization: Token $TOKEN" -H "Content-Type: application/json" \
  -d '{"name":"warmup","description":"...","category":"misc",
       "type":"fixed_dynamic","initial":500,"decay":50,"minimum":100}'
```

## Behaviour you should know about

- **Every recorded solve consumes a step**, including solves by hidden or
  banned accounts. Hiding an account must not silently raise the value a later
  solver earns, so the sequence is independent of visibility. Core `linear`
  counts only visible solves — this is a deliberate difference.
- **Awards** add to the snapshot total unchanged.
- **Freeze** works for both the public and the admin scoreboard: solves after
  the freeze time are hidden from the public totals, and their snapshots are
  still recorded.
- **Teams mode** works; per-team scores sum the member snapshots and team pages
  list their members.
- **CSV export** (`/admin/export/csv?table=scoreboard` and
  `scoreboard-admin`) and the statistics endpoints use the same snapshots.
- **Deleting a solve** removes its points immediately; the next solver is
  awarded as if the solve never happened.

## Limitations

- **Install before the event starts.** Solves recorded before the plugin was
  installed have no snapshot; standings fall back to the challenge's current
  value for them, which is the retroactive behaviour this plugin exists to
  avoid. There is no way to reconstruct what those solves were worth.
- **CTFd 4.0 is not supported.** The score patches mirror 3.8.x internals. On
  an unknown version the plugin logs a warning and keeps the challenge type but
  does not patch scoring, so scores would be wrong — check the log after an
  upgrade.
- **Changing `initial`/`decay`/`minimum` never rewrites history.** That is the
  feature; if you need past solves repriced, this is not the challenge type for
  you.
- **No per-team decay.** The counter is global for the challenge, like core.

## Tests

The suite runs inside a real CTFd checkout, because the plugin is a plugin:

```bash
git clone --depth 1 --branch 3.8.9 https://github.com/CTFd/CTFd.git ctfd
pip install -r ctfd/requirements.txt pytest
mkdir -p ctfd/CTFd/plugins/fixed_dynamic
rsync -a --exclude .git ./ ctfd/CTFd/plugins/fixed_dynamic/
cd ctfd && python -m pytest CTFd/plugins/fixed_dynamic/tests -q
```

57 tests cover the scoring chain and its floor, snapshot immutability under
admin edits, hidden/banned accounts, users and teams standings, awards, freeze,
CSV export, statistics, the admin scoreboard, challenge and solve lifecycle,
the migration and the compatibility guard. CI runs them against CTFd 3.8.4,
3.8.8 and 3.8.9, and runs `ruff check` plus `ruff format --check`.

To check the suite actually detects regressions, break one rule and watch a test
fail — reintroducing the off-by-one in `awarded_value_for` fails
`test_each_solve_advances_the_value_by_one_decay_step`, dropping `team_id` from
user standings fails `test_user_standings_include_team_id`.

## Project layout

```
.
├── __init__.py                     # challenge type, listeners, score patches, guard
├── config.json                     # plugin metadata for CTFd
├── migrations/
│   └── 001_create_awarded_values.py  # idempotent snapshot table (revision fd000001)
├── templates/
│   ├── create.html                 # admin form, create
│   └── update.html                 # admin form, edit
├── tests/
│   ├── conftest.py                 # CTFd application fixture
│   ├── support.py                  # helpers (users, teams, solves, freeze)
│   ├── test_scoring.py             # curve, floor, immutability, non-dynamic types
│   ├── test_standings.py           # scoreboards, awards, freeze, admin views
│   └── test_lifecycle.py           # create/update/delete, migration, guard
├── docs/branding/                  # banner and logo (SVG + PNG)
├── .github/workflows/              # tests.yml, release.yml
├── pyproject.toml                  # ruff and pytest configuration
├── CHANGELOG.md
├── CONTRIBUTING.md
├── SECURITY.md
└── LICENSE
```

## Licence

[MIT](LICENSE) © 2026 reneget.
