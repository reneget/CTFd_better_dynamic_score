"""Scoreboard, awards, freeze and visibility behaviour of the patched scoring.

The score functions are called through the module object (``scores_utils``),
not through a bound import: the plugin replaces the module attributes when it
loads, and a ``from ... import`` executed at collection time would keep the
core implementation and silently test the wrong code.
"""

from __future__ import annotations

import datetime as dt

from CTFd.cache import clear_standings
from CTFd.models import Solves, Teams, Users, db
from CTFd.utils import scores as scores_utils
from CTFd.utils import set_config
from tests.helpers import login_as_user

from .. import AwardedValue
from .support import (
    add_award,
    client_for,
    freeze_at,
    make_challenge,
    make_team,
    make_user,
    rewind_solve,
    solve,
    users_by_name,
)


def test_api_scoreboard_uses_awarded_values(app):
    """The public scoreboard ranks by the values that were actually awarded."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)

        client = login_as_user(app, "u1")
        payload = client.get("/api/v1/scoreboard").get_json()["data"]

        assert [row["name"] for row in payload] == ["u1", "u2"]
        assert [row["score"] for row in payload] == [500, 450]


def test_scoreboard_detail_reports_each_solve_value(app):
    """Every entry of /scoreboard/top carries the snapshot of that solve."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)

        client = login_as_user(app, "u1")
        detail = client.get("/api/v1/scoreboard/top/10").get_json()["data"]

        assert detail["1"]["name"] == "u1"
        assert detail["1"]["score"] == 500
        assert detail["1"]["solves"][0]["value"] == 500
        assert detail["2"]["score"] == 450
        assert detail["2"]["solves"][0]["value"] == 450


def test_user_standings_include_team_id(app):
    """User standings carry team_id because the teams scoreboard groups by it."""
    with app.app_context():
        team = make_team(db, "alpha")
        team_id = team.id
        make_user(db, "u1", team_id=team_id)
        challenge = make_challenge(db)
        challenge_id = challenge.id
        set_config("user_mode", "teams")
        solve(client_for(app, "u1"), challenge_id)

        rows = scores_utils.get_user_standings()
        assert rows[0].team_id == team_id
        assert rows[0].score == 500


def test_team_scoreboard_works_in_teams_mode(app):
    """The teams-mode scoreboard and its members load without a 500."""
    with app.app_context():
        set_config("user_mode", "teams")
        team = make_team(db, "alpha")
        make_user(db, "u1", team_id=team.id)
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        client = client_for(app, "u1")
        solve(client, challenge_id)

        response = client.get("/api/v1/scoreboard")
        assert response.status_code == 200, response.data
        data = response.get_json()["data"]
        assert len(data) == 1
        assert data[0]["name"] == "alpha"
        assert data[0]["score"] == 500
        assert data[0]["members"][0]["name"] == "u1"
        assert data[0]["members"][0]["score"] == 500


def test_team_get_score_matches_team_standings(app):
    """Teams.get_score sums member snapshots like get_team_standings."""
    with app.app_context():
        set_config("user_mode", "teams")
        alpha = make_team(db, "alpha")
        beta = make_team(db, "beta")
        make_user(db, "u1", team_id=alpha.id)
        make_user(db, "u2", team_id=beta.id)
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)

        clear_standings()
        standings = {row.name: row.score for row in scores_utils.get_team_standings()}
        assert standings == {"alpha": 500, "beta": 450}
        assert Teams.query.filter_by(name="alpha").one().get_score() == 500
        assert Teams.query.filter_by(name="alpha").one().score == 500


def test_awards_are_added_to_awarded_values(app):
    """Awards still add to the snapshot total."""
    with app.app_context():
        user = make_user(db, "u1")
        user_id = user.id
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        add_award(db, user_id=user_id, value=100)
        clear_standings()

        standings = {row.name: row.score for row in scores_utils.get_standings()}
        assert standings == {"u1": 600}
        assert Users.query.filter_by(name="u1").one().get_score() == 600
        assert Users.query.filter_by(name="u1").one().score == 600


def test_admin_standings_include_hidden_accounts(app):
    """Admins see hidden and banned accounts with their flags; the public does not."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        make_user(db, "u3")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        for name in ("u1", "u2", "u3"):
            solve(client_for(app, name), challenge_id)

        # Hiding or banning after the solve must not change what was awarded.
        Users.query.filter_by(name="u2").one().hidden = True
        Users.query.filter_by(name="u3").one().banned = True
        db.session.commit()

        clear_standings()
        public = {row.name for row in scores_utils.get_standings()}
        assert public == {"u1"}

        admin = {row.name: row for row in scores_utils.get_standings(admin=True)}
        assert set(admin) == {"u1", "u2", "u3"}
        assert admin["u2"].hidden is True
        assert admin["u3"].banned is True
        assert admin["u2"].score == 450
        assert admin["u3"].score == 400


def test_admin_scoreboard_pages_render(app):
    """The admin scoreboard and its team mode render the patched rows."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        admin = login_as_user(app, "admin")

        response = admin.get("/admin/scoreboard")
        assert response.status_code == 200
        assert b"u1" in response.data

        response = admin.get("/admin/scoreboard?mode=teams")
        assert response.status_code == 200


def test_admin_statistics_endpoints_work(app):
    """Statistics endpoints read admin standings without erroring."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        admin = login_as_user(app, "admin")

        distribution = admin.get("/api/v1/statistics/scores/distribution")
        assert distribution.status_code == 200, distribution.data
        assert distribution.get_json()["success"] is True

        progression = admin.get("/api/v1/statistics/progression/matrix")
        assert progression.status_code == 200, progression.data
        assert progression.get_json()["success"] is True


def test_admin_scoreboard_csv_export(app):
    """CSV export of both scoreboards uses the patched standings."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        admin = login_as_user(app, "admin")

        response = admin.get("/admin/export/csv?table=scoreboard")
        assert response.status_code == 200
        assert b"u1" in response.data
        assert b"500" in response.data

        response = admin.get("/admin/export/csv?table=scoreboard-admin")
        assert response.status_code == 200


def test_freeze_hides_late_solves_from_the_public(app):
    """A frozen scoreboard keeps the awarded value from before the freeze."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)

        first, second = Solves.query.order_by(Solves.id).all()
        rewind_solve(first.id, dt.datetime(2020, 1, 1, 12, 0, 0))
        rewind_solve(second.id, dt.datetime(2021, 1, 1, 12, 0, 0))
        freeze_at(dt.datetime(2020, 6, 1, 0, 0, 0))

        clear_standings()
        public = {row.name: row.score for row in scores_utils.get_standings()}
        assert public == {"u1": 500}

        admin = {row.name: row.score for row in scores_utils.get_standings(admin=True)}
        assert admin == {"u1": 500, "u2": 450}


def test_clear_standings_invalidates_the_snapshot_totals(app):
    """clear_standings() must refresh the replaced memoized functions."""
    with app.app_context():
        user = make_user(db, "u1")
        user_id = user.id
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        assert {row.name: row.score for row in scores_utils.get_standings()} == {"u1": 500}

        add_award(db, user_id=user_id, value=100)
        # Cached results are stale until the cache is cleared, like core.
        assert {row.name: row.score for row in scores_utils.get_standings()} == {"u1": 500}

        clear_standings()
        assert {row.name: row.score for row in scores_utils.get_standings()} == {"u1": 600}
        assert users_by_name()["u1"].get_score() == 600


def test_places_follow_the_awarded_totals(app):
    """The rank a profile shows is derived from the patched standings."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        solve(client_for(app, "u2"), challenge_id)

        clear_standings()
        first = Users.query.filter_by(name="u1").one()
        second = Users.query.filter_by(name="u2").one()
        assert first.get_place() == "1st"
        assert second.get_place() == "2nd"
        assert second.get_place(numeric=True) == 2


def test_scoreboard_does_not_leak_unsolved_accounts(app):
    """An account with no solves or awards is not on the scoreboard."""
    with app.app_context():
        make_user(db, "u1")
        make_user(db, "u2")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        clear_standings()
        assert {row.name for row in scores_utils.get_standings()} == {"u1"}
        assert AwardedValue.query.count() == 1
