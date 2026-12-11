"""Fixed Dynamic challenge type for CTFd: dynamic decay that never reprices a solve.

CTFd's built-in ``linear``/``logarithmic`` functions are *retroactive*: the
scoreboard recomputes every solve with the challenge's current value, so a late
solver lowers the points of everybody who solved earlier. This plugin adds a
challenge type where the points of a solve are computed once, at solve time,
stored in ``fixed_dynamic_awarded_values`` and never recalculated.

The points awarded to solver *n* (1-based) are::

    max(initial - decay * (n - 1), minimum)

so the first solver always receives ``initial``. Every recorded solve advances
the challenge by one step, including solves by hidden or banned accounts: the
sequence of awarded values never changes when an admin hides, bans or unbans an
account later.

How it is implemented without forking CTFd
------------------------------------------
* A SQLAlchemy ``before_insert`` listener on :class:`CTFd.models.Solves` locks
  the challenge row, counts the existing solves and computes the value for the
  incoming solve. An ``after_insert`` listener stores it. Deleting a solve
  deletes its snapshot through an ``after_delete`` listener (plus the foreign
  key cascade).
* CTFd 3.8.x has no scoring hook, so the plugin replaces the score aggregation
  functions (``get_standings``, ``get_user_standings``, ``get_team_standings``,
  ``get_scoreboard_detail``) and the ``Users.get_score``/``Teams.get_score``
  model methods with drop-in copies that sum ``COALESCE(awarded_value,
  challenges.value)``. Those copies are version specific, which is why
  :func:`_compatibility_problems` refuses to activate the plugin on a CTFd
  whose API no longer matches, and logs exactly what is missing instead of
  producing wrong scores.

The module is loaded by CTFd as ``CTFd.plugins.<directory name>``. Nothing in
this file assumes a particular directory name: assets and templates are served
from ``/plugins/<directory name>/...`` computed at import time.
"""

from __future__ import annotations

import datetime as dt
import importlib
import logging
import os
from collections.abc import Sequence
from typing import Any, ClassVar

from CTFd.cache import cache, clear_challenges, clear_standings
from CTFd.exceptions.challenges import (
    ChallengeCreateException,
    ChallengeUpdateException,
)
from CTFd.models import Awards, Brackets, Challenges, Solves, Teams, Users, db
from CTFd.plugins import register_plugin_assets_directory
from CTFd.plugins.challenges import CHALLENGE_CLASSES, BaseChallenge
from CTFd.plugins.challenges.decay import DECAY_FUNCTIONS
from CTFd.plugins.migrations import upgrade
from CTFd.utils import get_config
from CTFd.utils.dates import isoformat, unix_time_to_utc
from CTFd.utils.modes import get_model
from flask import Blueprint
from sqlalchemy import event, select, union_all, update

logger = logging.getLogger(__name__)

#: Directory that contains this file. CTFd imports the plugin under this name,
#: and both the template URLs and the migration lookup depend on it.
PLUGIN_DIR = os.path.basename(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_NAME = "Fixed Dynamic"
ASSETS_ROUTE = f"/plugins/{PLUGIN_DIR}/assets/"
TEMPLATES_ROUTE = f"/plugins/{PLUGIN_DIR}/templates/"

CHALLENGE_TYPE = "fixed_dynamic"
AWARDED_TABLE = "fixed_dynamic_awarded_values"

#: CTFd releases the plugin is known to work with. A different version is not
#: fatal (the API check decides that) but it is reported in the log.
MIN_TESTED_CTFD = (3, 8, 4)
MAX_TESTED_CTFD = (3, 8, 9)
TESTED_SERIES = ((3, 8),)

#: Methods copied from CTFd core. Each entry is a module that imported the
#: original function at import time and therefore needs the replacement too.
PATCHED_MODULES = (
    "CTFd.utils.scores",
    "CTFd.utils.scoreboard",
    "CTFd.scoreboard",
    "CTFd.admin.scoreboard",
    "CTFd.api.v1.scoreboard",
    "CTFd.api.v1.statistics.scores",
    "CTFd.api.v1.statistics.progression",
    "CTFd.utils.csv",
)
PATCHED_NAMES = (
    "get_standings",
    "get_user_standings",
    "get_team_standings",
    "get_scoreboard_detail",
)


def _utcnow() -> dt.datetime:
    """Return naive UTC, matching CTFd's ``DateTime`` columns.

    ``datetime.utcnow()`` is deprecated since Python 3.12. CTFd stores naive
    UTC timestamps, so the tzinfo is dropped after the conversion.
    """
    return dt.datetime.now(dt.UTC).replace(tzinfo=None)


def ctfd_version() -> tuple[int, ...]:
    """Return CTFd's version as a tuple of integers, or ``()`` if unknown."""
    try:
        import CTFd

        raw = getattr(CTFd, "__version__", "")
    except Exception:  # pragma: no cover - CTFd is always importable inside CTFd
        return ()
    parts: list[int] = []
    for chunk in str(raw).replace("-", ".").split("."):
        if not chunk.isdigit():
            break
        parts.append(int(chunk))
    return tuple(parts)


def _version_problems() -> list[str]:
    """Return human readable warnings about the running CTFd version."""
    version = ctfd_version()
    if not version:
        return ["cannot read CTFd.__version__; compatibility was not verified"]
    if version[:2] not in TESTED_SERIES or not MIN_TESTED_CTFD <= version <= MAX_TESTED_CTFD:
        tested = f"{'.'.join(map(str, MIN_TESTED_CTFD))}-{'.'.join(map(str, MAX_TESTED_CTFD))}"
        version_text = ".".join(map(str, version))
        return [
            (
                f"CTFd {version_text} is outside the tested range ({tested}); "
                "the scoring patches are version specific"
            )
        ]
    return []


def _compatibility_problems() -> list[str]:
    """Return the reasons the plugin cannot run safely on this CTFd.

    The scoring patches are copies of CTFd 3.8.x functions. If a module or an
    attribute they depend on disappeared, enabling the plugin would silently
    compute wrong scores, so :func:`load` refuses to activate it and logs these
    messages instead.
    """
    problems: list[str] = []
    required = {
        "CTFd.models": ("Awards", "Brackets", "Challenges", "Solves", "Teams", "Users"),
        "CTFd.plugins.challenges": ("CHALLENGE_CLASSES", "BaseChallenge"),
        "CTFd.plugins.challenges.decay": ("DECAY_FUNCTIONS",),
        "CTFd.utils.scores": ("get_standings", "get_user_standings", "get_team_standings"),
        "CTFd.utils.scoreboard": ("get_scoreboard_detail",),
        "CTFd.utils.modes": ("get_model",),
        "CTFd.utils.dates": ("isoformat", "unix_time_to_utc"),
        "CTFd.cache": ("clear_challenges", "clear_standings"),
    }
    for module_name, names in required.items():
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:
            problems.append(f"cannot import {module_name}: {exc}")
            continue
        for name in names:
            if not hasattr(module, name):
                problems.append(f"{module_name}.{name} is missing")
    for module_name in PATCHED_MODULES:
        try:
            importlib.import_module(module_name)
        except Exception as exc:
            problems.append(f"cannot import {module_name}: {exc}")
    return problems


class AwardedValue(db.Model):
    """Immutable points awarded to one solve.

    ``solve_id`` is both the primary key and a cascading foreign key, so a row
    can never outlive its solve (when the database enforces foreign keys; the
    plugin also deletes rows explicitly and purges leftovers on start-up).
    """

    __tablename__ = AWARDED_TABLE

    solve_id = db.Column(
        db.Integer,
        db.ForeignKey("solves.id", ondelete="CASCADE"),
        primary_key=True,
    )
    awarded_value = db.Column(db.Integer, nullable=False)
    created = db.Column(db.DateTime, nullable=True, default=_utcnow)


class FixedDynamicChallenge(Challenges):
    """A challenge whose points decrease for future solves only."""

    __mapper_args__: ClassVar[dict[str, str]] = {"polymorphic_identity": CHALLENGE_TYPE}

    id = db.Column(
        db.Integer,
        db.ForeignKey("challenges.id", ondelete="CASCADE"),
        primary_key=True,
    )
    fixed_initial = db.Column(db.Integer, default=0)
    fixed_minimum = db.Column(db.Integer, default=0)
    fixed_decay = db.Column(db.Integer, default=0)

    @property
    def initial(self) -> int | None:
        """Return the value of the first solve."""
        return self.fixed_initial

    @initial.setter
    def initial(self, value: Any) -> None:
        self.fixed_initial = value

    @property
    def minimum(self) -> int | None:
        """Return the value the challenge never drops below."""
        return self.fixed_minimum

    @minimum.setter
    def minimum(self, value: Any) -> None:
        self.fixed_minimum = value

    @property
    def decay(self) -> int | None:
        """Return the points removed for every solve after the first one."""
        return self.fixed_decay

    @decay.setter
    def decay(self, value: Any) -> None:
        self.fixed_decay = value

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if "initial" not in kwargs:
            raise ChallengeCreateException("Missing initial value for challenge")
        super().__init__(*args, **kwargs)
        self.type = CHALLENGE_TYPE
        self.function = CHALLENGE_TYPE
        self.value = _as_int(kwargs["initial"])

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return (
            f"<FixedDynamicChallenge {self.id} initial={self.fixed_initial} "
            f"decay={self.fixed_decay} minimum={self.fixed_minimum}>"
        )


def _as_int(value: Any, default: int = 0) -> int:
    """Best-effort integer conversion for form/JSON values."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _request_payload(request: Any) -> dict[str, Any]:
    """Return a create/update payload as a plain dict."""
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form.to_dict()


def _parse_params(data: Any, error: type[Exception]) -> dict[str, int] | None:
    """Validate scoring parameters of a create/update payload.

    Returns ``None`` when the payload does not carry any of the three fields
    (CTFd then reports the missing values itself). Raises *error* with a message
    an admin can act on for malformed or inconsistent numbers.
    """
    if not isinstance(data, dict):
        return None
    keys = ("initial", "decay", "minimum")
    if not any(key in data for key in keys):
        return None

    parsed: dict[str, int] = {}
    for key in keys:
        if key not in data or data[key] in (None, ""):
            continue
        try:
            parsed[key] = int(float(data[key]))
        except (TypeError, ValueError) as exc:
            raise error(f"'{key}' must be an integer, got {data[key]!r}") from exc
        if parsed[key] < 0:
            raise error(f"'{key}' must be zero or greater, got {parsed[key]}")

    initial = parsed.get("initial")
    minimum = parsed.get("minimum")
    if initial is not None and minimum is not None and minimum > initial:
        raise error(f"'minimum' ({minimum}) cannot be greater than 'initial' ({initial})")
    return parsed


class FixedDynamicChallengeType(BaseChallenge):
    """CTFd challenge type implementation for :class:`FixedDynamicChallenge`."""

    id = CHALLENGE_TYPE
    name = PLUGIN_NAME
    templates: ClassVar[dict[str, str]] = {
        "create": f"{TEMPLATES_ROUTE}create.html",
        "update": f"{TEMPLATES_ROUTE}update.html",
        "view": "/plugins/challenges/assets/view.html",
    }
    scripts: ClassVar[dict[str, str]] = {
        "create": "/plugins/challenges/assets/create.js",
        "update": "/plugins/challenges/assets/update.js",
        "view": "/plugins/challenges/assets/view.js",
    }
    route = ASSETS_ROUTE
    blueprint = Blueprint(
        CHALLENGE_TYPE,
        __name__,
        template_folder="templates",
        static_folder="assets",
    )
    challenge_model = FixedDynamicChallenge

    @classmethod
    def create(cls, request: Any) -> FixedDynamicChallenge:
        """Create the challenge, rejecting inconsistent scoring parameters."""
        _parse_params(_request_payload(request), ChallengeCreateException)
        challenge = super().create(request)
        # sqlite returns the form value as a string; store an integer.
        challenge.value = _as_int(challenge.value)
        challenge.fixed_initial = _as_int(challenge.fixed_initial)
        challenge.fixed_decay = _as_int(challenge.fixed_decay)
        challenge.fixed_minimum = _as_int(challenge.fixed_minimum)
        db.session.commit()
        return challenge

    @classmethod
    def update(cls, challenge: FixedDynamicChallenge, request: Any) -> FixedDynamicChallenge:
        """Update the challenge, rejecting inconsistent scoring parameters."""
        _parse_params(_request_payload(request), ChallengeUpdateException)
        return super().update(challenge, request)

    @classmethod
    def delete(cls, challenge: FixedDynamicChallenge) -> None:
        """Delete the challenge and its snapshots before CTFd deletes solves."""
        solve_ids = select(Solves.id).where(Solves.challenge_id == challenge.id)
        db.session.execute(
            AwardedValue.__table__.delete().where(AwardedValue.solve_id.in_(solve_ids))
        )
        super().delete(challenge)

    @classmethod
    def read(cls, challenge: FixedDynamicChallenge) -> dict[str, Any]:
        """Serialise the challenge for the admin and public APIs."""
        data = super().read(challenge)
        data.update(
            initial=_as_int(challenge.initial),
            minimum=_as_int(challenge.minimum),
            decay=_as_int(challenge.decay),
            function=CHALLENGE_TYPE,
        )
        return data


def solve_count(challenge_id: int) -> int:
    """Return how many solves a challenge has recorded.

    Every solve counts, including solves by hidden and banned accounts, so the
    value of a future solve cannot change when an account's visibility changes.
    """
    return (
        db.session.query(db.func.count(Solves.id))
        .filter(Solves.challenge_id == challenge_id)
        .scalar()
        or 0
    )


def awarded_value_for(initial: int, decay: int, minimum: int, solved_before: int) -> int:
    """Points given to the solve that follows ``solved_before`` earlier solves."""
    value = int(initial) - int(decay) * max(int(solved_before), 0)
    return max(value, int(minimum))


def fixed_dynamic(challenge: Challenges) -> int:
    """Return the value of the *next* solve of *challenge*.

    Registered in ``DECAY_FUNCTIONS`` so CTFd recalculates and stores
    ``challenges.value`` after every solve and every admin edit.
    """
    return awarded_value_for(
        _as_int(challenge.initial),
        _as_int(challenge.decay),
        _as_int(challenge.minimum),
        solve_count(challenge.id),
    )


def _lock_challenge(connection: Any, challenge_id: int) -> None:
    """Serialize concurrent solvers of the same challenge.

    A no-op ``UPDATE`` takes the row lock on PostgreSQL/MySQL and the write
    lock on SQLite before the solve count is read, so two simultaneous solves
    cannot both be treated as "the first solve".
    """
    connection.execute(
        update(Challenges).where(Challenges.id == challenge_id).values(value=Challenges.value)
    )


def _award_on_insert(mapper: Any, connection: Any, solve: Solves) -> None:
    """Compute and stash the immutable value of *solve* before it is stored."""
    row = connection.execute(
        select(Challenges.type).where(Challenges.id == solve.challenge_id)
    ).first()
    if row is None or row[0] != CHALLENGE_TYPE:
        return

    _lock_challenge(connection, solve.challenge_id)
    # The tables are used directly instead of the ORM entities: the subtype
    # table shares its primary key with ``challenges`` and joining two mapped
    # entities would make SQLAlchemy alias the joined-inheritance table.
    challenges = Challenges.__table__
    dynamic = FixedDynamicChallenge.__table__
    params = connection.execute(
        select(
            challenges.c.value,
            dynamic.c.fixed_initial,
            dynamic.c.fixed_decay,
            dynamic.c.fixed_minimum,
        )
        .select_from(challenges)
        .outerjoin(dynamic, dynamic.c.id == challenges.c.id)
        .where(challenges.c.id == solve.challenge_id)
    ).first()
    if params is None:  # pragma: no cover - the challenge was deleted mid-flush
        return

    # A challenge created before the plugin (or with a missing subtype row)
    # falls back to its current value, which keeps the snapshot non-null.
    initial = params.fixed_initial if params.fixed_initial is not None else params.value
    decay = params.fixed_decay or 0
    minimum = params.fixed_minimum or 0

    solved_before = connection.execute(
        select(db.func.count()).select_from(Solves).where(Solves.challenge_id == solve.challenge_id)
    ).scalar_one()

    value = awarded_value_for(initial, decay, minimum, solved_before)
    next_value = awarded_value_for(initial, decay, minimum, solved_before + 1)
    solve._fixed_dynamic_awarded_value = value
    connection.execute(
        update(Challenges).where(Challenges.id == solve.challenge_id).values(value=next_value)
    )


def _store_snapshot(mapper: Any, connection: Any, solve: Solves) -> None:
    """Persist the value computed by :func:`_award_on_insert`."""
    value = getattr(solve, "_fixed_dynamic_awarded_value", None)
    if value is None:
        return
    connection.execute(
        AwardedValue.__table__.insert().values(
            solve_id=solve.id,
            awarded_value=int(value),
            created=_utcnow(),
        )
    )


def _remove_snapshot(mapper: Any, connection: Any, solve: Solves) -> None:
    """Drop the snapshot of a deleted solve."""
    connection.execute(AwardedValue.__table__.delete().where(AwardedValue.solve_id == solve.id))


def _register_solve_events() -> None:
    """Attach the Solves listeners exactly once per process."""
    if getattr(Solves, "_fixed_dynamic_listeners", False):
        return
    event.listen(Solves, "before_insert", _award_on_insert)
    event.listen(Solves, "after_insert", _store_snapshot)
    event.listen(Solves, "after_delete", _remove_snapshot)
    Solves._fixed_dynamic_listeners = True


def purge_orphaned_snapshots() -> int:
    """Delete snapshots whose solve disappeared without a cascade.

    SQLite only enforces foreign keys when ``PRAGMA foreign_keys`` is on, and
    bulk deletes bypass the ORM listeners, so leftovers are possible. Returns
    the number of removed rows.
    """
    try:
        result = db.session.execute(
            AwardedValue.__table__.delete().where(AwardedValue.solve_id.notin_(select(Solves.id)))
        )
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        logger.warning("fixed_dynamic: could not purge snapshots: %s", exc)
        return 0
    removed = int(result.rowcount or 0)
    if removed:
        logger.info("fixed_dynamic: removed %s orphaned snapshot(s)", removed)
    return removed


def _solve_value() -> Any:
    """SQL expression for the points of one solve.

    Snapshots take precedence; solves created before the plugin was installed
    (or by another path) fall back to the challenge's current value.
    """
    return db.func.coalesce(AwardedValue.awarded_value, Challenges.value)


def _freeze_filter(query: Any, column: Any, admin: bool) -> Any:
    """Exclude solves/awards after a scoreboard freeze, like CTFd core."""
    freeze = get_config("freeze")
    if not admin and freeze:
        query = query.filter(column < unix_time_to_utc(int(freeze)))
    return query


def _standings(
    account_column: Any,
    account_model: Any,
    account_label: str,
    count: int | None = None,
    bracket_id: int | None = None,
    admin: bool = False,
    fields: Sequence[Any] | None = None,
) -> list[Any]:
    """Build a standings query that sums awarded snapshots instead of values.

    Mirrors ``CTFd.utils.scores.get_standings`` column for column so templates
    and API schemas keep working: ``account_id``/``user_id``/``team_id``,
    ``oauth_id``, ``name``, ``bracket_id``, ``bracket_name``, ``score`` and,
    for admins, ``hidden`` and ``banned``. User standings also carry
    ``team_id`` because ``/api/v1/scoreboard`` groups teams by it.
    """
    fields = list(fields or [])
    value = _solve_value()

    scores = (
        db.session.query(
            account_column.label(account_label),
            db.func.sum(value).label("score"),
            db.func.max(Solves.id).label("id"),
            db.func.max(Solves.date).label("date"),
        )
        .select_from(Solves)
        .join(Challenges, Solves.challenge_id == Challenges.id)
        .outerjoin(AwardedValue, AwardedValue.solve_id == Solves.id)
        .filter(value != 0)
        .group_by(account_column)
    )
    awards = (
        db.session.query(
            getattr(Awards, account_label).label(account_label),
            db.func.sum(Awards.value).label("score"),
            db.func.max(Awards.id).label("id"),
            db.func.max(Awards.date).label("date"),
        )
        .filter(Awards.value != 0)
        .group_by(getattr(Awards, account_label))
    )
    scores = _freeze_filter(scores, Solves.date, admin)
    awards = _freeze_filter(awards, Awards.date, admin)

    results = union_all(scores, awards).alias("results")
    sumscores = (
        db.session.query(
            getattr(results.c, account_label),
            db.func.sum(results.c.score).label("score"),
            db.func.max(results.c.id).label("id"),
            db.func.max(results.c.date).label("date"),
        )
        .group_by(getattr(results.c, account_label))
        .subquery()
    )

    columns = [
        account_model.id.label(account_label),
        account_model.oauth_id.label("oauth_id"),
        account_model.name.label("name"),
    ]
    if account_model is Users:
        columns.append(Users.team_id.label("team_id"))
    columns += [
        account_model.bracket_id.label("bracket_id"),
        Brackets.name.label("bracket_name"),
    ]
    if admin:
        columns += [account_model.hidden, account_model.banned]
    columns += [sumscores.c.score, *fields]

    query = (
        db.session.query(*columns)
        .join(sumscores, account_model.id == getattr(sumscores.c, account_label))
        .join(Brackets, account_model.bracket_id == Brackets.id, isouter=True)
        .order_by(
            sumscores.c.score.desc(),
            sumscores.c.date.asc(),
            sumscores.c.id.asc(),
        )
    )
    if not admin:
        query = query.filter(account_model.banned == False, account_model.hidden == False)  # noqa: E712
    if bracket_id is not None:
        query = query.filter(account_model.bracket_id == bracket_id)

    return query.limit(count).all() if count is not None else query.all()


@cache.memoize(timeout=60)
def get_standings(
    count: int | None = None,
    bracket_id: int | None = None,
    admin: bool = False,
    fields: Sequence[Any] | None = None,
) -> list[Any]:
    """Return account standings (users or teams, depending on ``user_mode``)."""
    return _standings(
        Solves.account_id, get_model(), "account_id", count, bracket_id, admin, fields
    )


@cache.memoize(timeout=60)
def get_user_standings(
    count: int | None = None,
    bracket_id: int | None = None,
    admin: bool = False,
    fields: Sequence[Any] | None = None,
) -> list[Any]:
    """Return per-user standings."""
    return _standings(Solves.user_id, Users, "user_id", count, bracket_id, admin, fields)


@cache.memoize(timeout=60)
def get_team_standings(
    count: int | None = None,
    bracket_id: int | None = None,
    admin: bool = False,
    fields: Sequence[Any] | None = None,
) -> list[Any]:
    """Return per-team standings."""
    return _standings(Solves.team_id, Teams, "team_id", count, bracket_id, admin, fields)


@cache.memoize(timeout=60)
def get_scoreboard_detail(count: int, bracket_id: int | None = None) -> dict[int, dict[str, Any]]:
    """Return the scoreboard with per-account solves valued by snapshot.

    One query fetches solves with their snapshots and challenge values, so the
    endpoint does not issue two extra queries per solve (the previous
    implementation did).
    """
    from CTFd.utils.modes import generate_account_url

    standings = get_standings(count=count, bracket_id=bracket_id)
    account_ids = [row.account_id for row in standings]

    solves = db.session.query(
        Solves.challenge_id,
        Solves.account_id,
        Solves.team_id,
        Solves.user_id,
        Solves.date,
        _solve_value().label("solve_value"),
    ).join(Challenges, Solves.challenge_id == Challenges.id)
    solves = solves.outerjoin(AwardedValue, AwardedValue.solve_id == Solves.id)
    solves = solves.filter(Solves.account_id.in_(account_ids))

    awards = Awards.query.filter(Awards.account_id.in_(account_ids))
    freeze = get_config("freeze")
    if freeze:
        solves = solves.filter(Solves.date < unix_time_to_utc(int(freeze)))
        awards = awards.filter(Awards.date < unix_time_to_utc(int(freeze)))

    mapper: dict[int, list[dict[str, Any]]] = {}
    for solve in solves.all():
        mapper.setdefault(solve.account_id, []).append(
            {
                "challenge_id": solve.challenge_id,
                "account_id": solve.account_id,
                "team_id": solve.team_id,
                "user_id": solve.user_id,
                "value": int(solve.solve_value),
                "date": isoformat(solve.date),
            }
        )
    for award in awards.all():
        mapper.setdefault(award.account_id, []).append(
            {
                "challenge_id": None,
                "account_id": award.account_id,
                "team_id": award.team_id,
                "user_id": award.user_id,
                "value": award.value,
                "date": isoformat(award.date),
            }
        )

    response: dict[int, dict[str, Any]] = {}
    for index, row in enumerate(standings):
        response[index + 1] = {
            "id": row.account_id,
            "account_url": generate_account_url(account_id=row.account_id),
            "name": row.name,
            "score": int(row.score),
            "bracket_id": row.bracket_id,
            "bracket_name": row.bracket_name,
            "solves": sorted(mapper.get(row.account_id, []), key=lambda item: item["date"]),
        }
    return response


def _solves_total(column: Any, account_id: int, admin: bool) -> int:
    """Sum the awarded values of the solves held by *column* == *account_id*."""
    value = _solve_value()
    query = (
        db.session.query(db.func.sum(value))
        .select_from(Solves)
        .join(Challenges, Solves.challenge_id == Challenges.id)
        .outerjoin(AwardedValue, AwardedValue.solve_id == Solves.id)
        .filter(column == account_id)
    )
    query = _freeze_filter(query, Solves.date, admin)
    return int(query.scalar() or 0)


def _awards_total(column: Any, account_id: int, admin: bool) -> int:
    """Sum awards attached to *column* == *account_id*."""
    query = db.session.query(db.func.sum(Awards.value)).filter(column == account_id)
    query = _freeze_filter(query, Awards.date, admin)
    return int(query.scalar() or 0)


@cache.memoize()
def _user_score(self: Users, admin: bool = False) -> int:
    """Replacement for ``Users.get_score``: snapshots plus awards."""
    return _solves_total(Solves.user_id, self.id, admin) + _awards_total(
        Awards.user_id, self.id, admin
    )


@cache.memoize()
def _team_score(self: Teams, admin: bool = False) -> int:
    """Replacement for ``Teams.get_score``: the sum of the members' scores."""
    return sum(member.get_score(admin=admin) for member in self.members)


def _install_score_patches() -> None:
    """Replace the score aggregation functions in every module that uses them."""
    replacements = {
        "get_standings": get_standings,
        "get_user_standings": get_user_standings,
        "get_team_standings": get_team_standings,
        "get_scoreboard_detail": get_scoreboard_detail,
    }
    for module_name in PATCHED_MODULES:
        module = importlib.import_module(module_name)
        for name, function in replacements.items():
            if hasattr(module, name):
                setattr(module, name, function)
                logger.debug("fixed_dynamic: patched %s.%s", module_name, name)


def load(app: Any) -> None:
    """Entry point called by CTFd when the plugin is imported."""
    for problem in _version_problems():
        logger.warning("fixed_dynamic: %s", problem)

    problems = _compatibility_problems()
    if problems:
        for problem in problems:
            logger.error("fixed_dynamic: compatibility check failed: %s", problem)
        logger.error(
            "fixed_dynamic: plugin disabled - its scoring patches do not match "
            "this CTFd build, so scores would be wrong. Install a release that "
            "supports CTFd %s.",
            ".".join(map(str, ctfd_version())) or "unknown",
        )
        return

    upgrade(plugin_name=PLUGIN_DIR)
    purge_orphaned_snapshots()

    DECAY_FUNCTIONS[CHALLENGE_TYPE] = fixed_dynamic
    CHALLENGE_CLASSES[CHALLENGE_TYPE] = FixedDynamicChallengeType
    _register_solve_events()

    Users.get_score = _user_score
    Teams.get_score = _team_score
    _install_score_patches()

    # Drop memoized standings produced by the original functions.
    clear_standings()
    clear_challenges()

    register_plugin_assets_directory(app, base_path=ASSETS_ROUTE, endpoint="fixed_dynamic.assets")
    register_plugin_assets_directory(
        app, base_path=TEMPLATES_ROUTE, endpoint="fixed_dynamic.templates"
    )
    logger.info(
        "fixed_dynamic: loaded (CTFd %s, plugin directory %s)",
        ".".join(map(str, ctfd_version())) or "unknown",
        PLUGIN_DIR,
    )
