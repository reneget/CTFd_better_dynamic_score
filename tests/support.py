"""Helpers shared by the test modules.

Nothing here is collected by pytest; the helpers only wrap the CTFd API so the
tests read as behaviour instead of setup.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterator
from contextlib import contextmanager

from CTFd.models import Awards, Challenges, Flags, Solves, Teams, Users, db
from CTFd.utils import set_config
from CTFd.utils.dates import unix_time_to_utc
from tests.helpers import gen_user, login_as_user

from .. import AwardedValue, FixedDynamicChallenge

FLAG = "flag{fixed_dynamic}"


def make_challenge(
    db,
    name="fixed",
    initial=500,
    decay=50,
    minimum=100,
    state="visible",
    flag=FLAG,
):
    """Create and commit a visible Fixed Dynamic challenge with one flag."""
    challenge = FixedDynamicChallenge(
        name=name,
        description="description",
        category="category",
        type="fixed_dynamic",
        state=state,
        initial=initial,
        decay=decay,
        minimum=minimum,
    )
    db.session.add(challenge)
    db.session.commit()
    db.session.add(Flags(challenge_id=challenge.id, content=flag, type="static"))
    db.session.commit()
    return challenge


def make_user(db, name="user", email=None, team_id=None, hidden=False, banned=False):
    """Create a user with a known password and optional team/visibility flags."""
    user = gen_user(db, name=name, email=email or f"{name}@example.com")
    user.team_id = team_id
    user.hidden = hidden
    user.banned = banned
    db.session.commit()
    return user


def make_team(db, name="team", email=None):
    """Create a team that users can join."""
    team = Teams(name=name, email=email or f"{name}@example.com", password="password")
    db.session.add(team)
    db.session.commit()
    return team


def client_for(app, name="user"):
    """Log in as a user that already exists."""
    return login_as_user(app, name=name)


def submit(client, challenge_id, flag=FLAG):
    """Submit a flag through the public API and return the parsed response."""
    response = client.post(
        "/api/v1/challenges/attempt",
        json={"challenge_id": challenge_id, "submission": flag},
    )
    return response


def solve(client, challenge_id, flag=FLAG):
    """Solve a challenge and return the awarded value recorded for the solve."""
    response = submit(client, challenge_id, flag=flag)
    payload = response.get_json()
    assert payload["success"] is True, payload
    assert payload["data"]["status"] == "correct", payload
    return payload


def snapshots():
    """Return ``[(solve_id, awarded_value), ...]`` ordered by solve id."""
    return [
        (row.solve_id, row.awarded_value)
        for row in AwardedValue.query.order_by(AwardedValue.solve_id).all()
    ]


def awarded_for(challenge_id):
    """Return the awarded values of a challenge's solves, in solve order."""
    rows = (
        db.session.query(AwardedValue.awarded_value)
        .join(Solves, Solves.id == AwardedValue.solve_id)
        .filter(Solves.challenge_id == challenge_id)
        .order_by(Solves.id)
        .all()
    )
    return [row[0] for row in rows]


def challenge_value(challenge_id):
    """Return the value CTFd stores on the challenge (the next solve's value)."""
    return db.session.query(Challenges.value).filter(Challenges.id == challenge_id).scalar()


def solve_count(challenge_id):
    """Return the number of solves recorded for a challenge."""
    return (
        db.session.query(db.func.count(Solves.id))
        .filter(Solves.challenge_id == challenge_id)
        .scalar()
    )


def rewind_solve(solve_id, when):
    """Move a solve's timestamp so scoreboard-freeze tests are deterministic."""
    solve = db.session.query(Solves).filter(Solves.id == solve_id).one()
    solve.date = when
    db.session.commit()


def freeze_at(when):
    """Freeze the public scoreboard at an UTC datetime."""
    stamp = int(when.replace(tzinfo=dt.UTC).timestamp())
    set_config("freeze", stamp)


def unfreeze():
    """Remove the scoreboard freeze."""
    set_config("freeze", None)


def add_award(db, user_id, value=100, when=None, team_id=None):
    """Give a user (or team) an award, optionally at a specific time."""
    award = Awards(
        user_id=user_id,
        team_id=team_id,
        name="bonus",
        category="bonus",
        value=value,
        date=when or unix_time_to_utc(0).replace(year=2020),
    )
    db.session.add(award)
    db.session.commit()
    return award


@contextmanager
def foreign_keys_disabled() -> Iterator[None]:
    """Disable SQLite foreign keys while legacy inconsistent rows are created.

    CTFd runs SQLite with ``PRAGMA foreign_keys=ON``, so an enforced schema can
    never hold an orphaned snapshot. A table created by an older plugin version
    may lack the ``ON DELETE CASCADE`` clause, though, and that is the state
    :func:`purge_orphaned_snapshots` exists to repair. SQLite applies the
    pragma per connection and the test database is an in-memory ``StaticPool``
    database with a single connection, so toggling it here reaches the session.
    """
    with db.engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
    try:
        yield
    finally:
        with db.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")


def users_by_name():
    """Return ``{name: Users}`` for every user in the database."""
    return {user.name: user for user in Users.query.all()}
