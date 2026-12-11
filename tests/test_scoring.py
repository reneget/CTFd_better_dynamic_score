"""Tests for the awarded-value sequence and the solve-time snapshot."""

from __future__ import annotations

import pytest
from CTFd.models import Challenges, Solves, db
from CTFd.plugins.challenges.decay import DECAY_FUNCTIONS
from CTFd.utils import scores as scores_utils
from tests.helpers import login_as_user

from .. import (
    CHALLENGE_TYPE,
    AwardedValue,
    FixedDynamicChallenge,
    FixedDynamicChallengeType,
    awarded_value_for,
    fixed_dynamic,
)
from .support import (
    awarded_for,
    challenge_value,
    client_for,
    make_challenge,
    make_user,
    snapshots,
    solve,
    solve_count,
)


@pytest.mark.parametrize(
    ("initial", "decay", "minimum", "solved_before", "expected"),
    [
        (500, 50, 100, 0, 500),
        (500, 50, 100, 1, 450),
        (500, 50, 100, 2, 400),
        (500, 50, 100, 8, 100),
        (500, 50, 100, 50, 100),
        (500, 0, 100, 4, 500),
        (500, 400, 200, 1, 200),
        (100, 100, 0, 1, 0),
        (0, 0, 0, 0, 0),
    ],
)
def test_awarded_value_for(initial, decay, minimum, solved_before, expected):
    """The formula must give initial to the first solver and respect the floor."""
    assert awarded_value_for(initial, decay, minimum, solved_before) == expected


def test_challenge_type_is_registered(app):
    """The challenge type and its decay function are registered by load()."""
    with app.app_context():
        assert CHALLENGE_TYPE == "fixed_dynamic"
        from CTFd.plugins.challenges import CHALLENGE_CLASSES

        assert CHALLENGE_CLASSES[CHALLENGE_TYPE] is FixedDynamicChallengeType
        assert DECAY_FUNCTIONS[CHALLENGE_TYPE] is fixed_dynamic


def test_first_solve_receives_initial_value(app):
    """The first solver receives the initial value and it is snapshotted."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        client = client_for(app, "u1")

        solve(client, challenge_id)

        assert awarded_for(challenge_id) == [500]
        assert snapshots() == [(1, 500)]


def test_each_solve_advances_the_value_by_one_decay_step(app):
    """Solver n receives initial - decay * (n - 1), never a repeated value."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        make_user(db, "u3")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id

        for name in ("u1", "u2", "u3"):
            solve(client_for(app, name), challenge_id)

        assert awarded_for(challenge_id) == [500, 450, 400]
        assert solve_count(challenge_id) == 3


def test_minimum_floors_the_awarded_value(app):
    """A large decay cannot push a solve below the minimum."""
    with app.app_context():
        for name in ("u1", "u2", "u3"):
            make_user(db, name)
        challenge = make_challenge(db, initial=500, decay=400, minimum=200)
        challenge_id = challenge.id

        for name in ("u1", "u2", "u3"):
            solve(client_for(app, name), challenge_id)

        assert awarded_for(challenge_id) == [500, 200, 200]


def test_zero_decay_keeps_the_value_constant(app):
    """A decay of zero is allowed and keeps every solve at the initial value."""
    with app.app_context():
        for name in ("u1", "u2"):
            make_user(db, name)
        challenge = make_challenge(db, initial=500, decay=0, minimum=100)
        challenge_id = challenge.id

        for name in ("u1", "u2"):
            solve(client_for(app, name), challenge_id)

        assert awarded_for(challenge_id) == [500, 500]


def test_challenge_value_is_the_value_of_the_next_solve(app):
    """challenges.value tracks the next award, not the last one."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id

        assert challenge_value(challenge_id) == 500
        solve(client_for(app, "u1"), challenge_id)
        assert challenge_value(challenge_id) == 450
        solve(client_for(app, "u2"), challenge_id)
        assert challenge_value(challenge_id) == 400
        # The awarded values did not follow the challenge value down.
        assert awarded_for(challenge_id) == [500, 450]


def test_fixed_dynamic_reads_the_live_count_without_mutating(app):
    """The decay function reports the next award and has no side effects."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id

        assert fixed_dynamic(challenge) == 500
        assert challenge.value == 500

        solve(client_for(app, "u1"), challenge_id)
        db.session.expire_all()
        refreshed = Challenges.query.filter_by(id=challenge_id).one()
        assert fixed_dynamic(refreshed) == 450
        assert refreshed.value == 450


def test_editing_scoring_parameters_does_not_repice_old_solves(app):
    """Changing initial/decay/minimum only affects future solves."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        admin = login_as_user(app, "admin")
        response = admin.patch(
            f"/api/v1/challenges/{challenge_id}",
            json={"initial": 500, "decay": 100, "minimum": 100},
        )
        assert response.status_code == 200, response.get_json()

        assert awarded_for(challenge_id) == [500]
        assert challenge_value(challenge_id) == 400

        solve(client_for(app, "u2"), challenge_id)
        assert awarded_for(challenge_id) == [500, 400]


def test_hidden_solver_still_consumes_a_step(app):
    """Hiding an account never changes the value of a later solve."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2", hidden=True)
        make_user(db, "u3")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id

        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)
        solve(client_for(app, "u3"), challenge_id)

        assert awarded_for(challenge_id) == [500, 450, 400]

        from CTFd.cache import clear_standings

        clear_standings()
        public = {row.name: row.score for row in scores_utils.get_standings()}
        assert public == {"u1": 500, "u3": 400}

        admin = {row.name: row for row in scores_utils.get_standings(admin=True)}
        assert admin["u2"].score == 450
        assert admin["u2"].hidden is True


def test_two_challenges_are_counted_independently(app):
    """The solve counter is scoped to one challenge."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        first = make_challenge(db, name="first", initial=500, decay=50, minimum=100)
        second = make_challenge(db, name="second", initial=300, decay=10, minimum=100)
        first_id, second_id = first.id, second.id

        solve(client_for(app, "u1"), first_id)
        solve(client_for(app, "u1"), second_id)
        solve(client_for(app, "u2"), second_id)

        assert awarded_for(first_id) == [500]
        assert awarded_for(second_id) == [300, 290]


def test_standard_challenge_is_untouched(app):
    """Solving another challenge type creates no snapshot and scores normally."""
    with app.app_context():
        make_user(db, "u1")
        standard = Challenges(
            name="plain",
            description="d",
            category="c",
            value=100,
            type="standard",
            state="visible",
        )
        db.session.add(standard)
        db.session.commit()
        from tests.helpers import gen_flag

        gen_flag(db, standard.id, content="flag{plain}")
        challenge_id = standard.id

        solve(client_for(app, "u1"), challenge_id, flag="flag{plain}")

        assert AwardedValue.query.count() == 0
        assert awarded_for(challenge_id) == []
        assert {row.name: row.score for row in scores_utils.get_standings()} == {"u1": 100}


def test_snapshot_rows_are_not_created_for_failed_attempts(app):
    """A wrong flag must not consume a step."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        client = client_for(app, "u1")

        response = client.post(
            "/api/v1/challenges/attempt",
            json={"challenge_id": challenge_id, "submission": "flag{wrong}"},
        )
        assert response.get_json()["data"]["status"] != "correct"

        assert AwardedValue.query.count() == 0
        assert challenge_value(challenge_id) == 500
        assert solve_count(challenge_id) == 0


def test_type_read_exposes_scoring_parameters(app):
    """The admin API sees the parameters the form edits."""
    with app.app_context():
        challenge = make_challenge(db, initial=700, decay=25, minimum=150)
        data = FixedDynamicChallengeType.read(challenge)

        assert data["initial"] == 700
        assert data["decay"] == 25
        assert data["minimum"] == 150
        assert data["function"] == CHALLENGE_TYPE
        assert data["type"] == CHALLENGE_TYPE

    assert FixedDynamicChallenge.__mapper__.polymorphic_identity == CHALLENGE_TYPE
    assert Solves.__tablename__ == "solves"
