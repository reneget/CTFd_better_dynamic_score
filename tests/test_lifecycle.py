"""Creation, validation, migrations, cleanup and compatibility guard tests."""

from __future__ import annotations

import datetime as dt
import importlib.util
from pathlib import Path

import pytest
from CTFd.models import Challenges, Flags, Solves, db
from CTFd.plugins import migrations as plugin_migrations
from CTFd.utils.scores import get_standings
from sqlalchemy import inspect
from tests.helpers import login_as_user

from .. import (
    PLUGIN_DIR,
    AwardedValue,
    FixedDynamicChallenge,
    FixedDynamicChallengeType,
    _compatibility_problems,
    _utcnow,
    _version_problems,
    ctfd_version,
    purge_orphaned_snapshots,
)
from .support import (
    awarded_for,
    challenge_value,
    client_for,
    foreign_keys_disabled,
    make_challenge,
    make_user,
    solve,
    solve_count,
)

MIGRATION_PATH = (
    Path(__file__).resolve().parent.parent / "migrations" / "001_create_awarded_values.py"
)


def test_api_create_uses_initial_value_as_next_award(app):
    """A challenge created through the API is worth its initial value."""
    with app.app_context():
        admin = login_as_user(app, "admin")
        response = admin.post(
            "/api/v1/challenges",
            json={
                "name": "api",
                "description": "d",
                "category": "c",
                "type": "fixed_dynamic",
                "initial": 500,
                "decay": 50,
                "minimum": 100,
            },
        )
        assert response.status_code == 200, response.get_json()
        data = response.get_json()["data"]
        assert data["initial"] == 500
        assert data["decay"] == 50
        assert data["minimum"] == 100
        assert data["value"] == 500
        assert data["function"] == "fixed_dynamic"
        assert data["type"] == "fixed_dynamic"

        challenge_id = data["id"]
        assert challenge_value(challenge_id) == 500


def test_string_parameters_are_stored_as_integers(app):
    """Numbers sent as strings are coerced, not compared as text or stored as text."""
    with app.app_context():
        admin = login_as_user(app, "admin")
        response = admin.post(
            "/api/v1/challenges",
            json={
                "name": "form",
                "description": "d",
                "category": "c",
                "type": "fixed_dynamic",
                "initial": "500",
                "decay": "50",
                "minimum": "100",
            },
        )
        assert response.status_code == 200, response.get_json()
        challenge_id = response.get_json()["data"]["id"]

        row = db.session.query(FixedDynamicChallenge).filter_by(id=challenge_id).one()
        assert isinstance(row.fixed_initial, int)
        assert isinstance(row.fixed_decay, int)
        assert isinstance(row.fixed_minimum, int)
        assert isinstance(row.value, int)
        assert (row.initial, row.decay, row.minimum) == (500, 50, 100)


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"initial": 100, "decay": 10, "minimum": 200}, "minimum"),
        ({"initial": "abc", "decay": 10, "minimum": 0}, "initial"),
        ({"initial": -1, "decay": 10, "minimum": 0}, "initial"),
    ],
)
def test_create_rejects_inconsistent_parameters(app, payload, message):
    """Bad scoring parameters produce a clear error instead of a broken challenge."""
    with app.app_context():
        admin = login_as_user(app, "admin")
        body = {
            "name": "bad",
            "description": "d",
            "category": "c",
            "type": "fixed_dynamic",
        }
        body.update(payload)
        response = admin.post("/api/v1/challenges", json=body)
        # A non-numeric value is stopped by the marshmallow schema (400), a
        # contradictory range by the challenge type (500). Both must report
        # which field is wrong and store nothing.
        assert response.status_code in (400, 500), response.get_json()
        payload_json = response.get_json()
        assert payload_json["success"] is False
        errors = payload_json["errors"]
        report = " ".join(
            [str(key) for key in errors]
            + [" ".join(str(item) for item in value) for value in errors.values()]
        )
        assert message in report.lower()

        assert Challenges.query.count() == 0


def test_create_requires_initial(app):
    """A missing initial value is reported, not stored as NULL."""
    with app.app_context():
        admin = login_as_user(app, "admin")
        response = admin.post(
            "/api/v1/challenges",
            json={
                "name": "bad",
                "description": "d",
                "category": "c",
                "type": "fixed_dynamic",
                "decay": 10,
                "minimum": 0,
            },
        )
        assert response.status_code == 500, response.get_json()
        assert "initial" in str(response.get_json()["errors"])


def test_update_recalculates_the_next_award(app):
    """Patching the parameters recomputes the value of the following solve."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db, initial=500, decay=50, minimum=100)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        admin = login_as_user(app, "admin")
        response = admin.patch(
            f"/api/v1/challenges/{challenge_id}",
            json={"initial": 800, "decay": 100, "minimum": 200},
        )
        assert response.status_code == 200, response.get_json()

        assert challenge_value(challenge_id) == 700
        assert awarded_for(challenge_id) == [500]


def test_delete_challenge_removes_snapshots(app):
    """Deleting a challenge deletes the snapshots keyed to its solves."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)
        assert AwardedValue.query.count() == 1

        admin = login_as_user(app, "admin")
        response = admin.delete(f"/api/v1/challenges/{challenge_id}", json="")
        assert response.status_code == 200, response.get_json()

        assert AwardedValue.query.count() == 0
        assert Solves.query.count() == 0


def test_orm_solve_delete_removes_snapshot(app):
    """A solve removed through the ORM deletes its snapshot immediately."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        solve_row = Solves.query.one()
        db.session.delete(solve_row)
        db.session.commit()

        assert AwardedValue.query.count() == 0


def test_bulk_solve_delete_leaves_an_orphan_that_purge_removes(app):
    """Bulk deletes bypass listeners; the start-up purge cleans up after them.

    The foreign key enforces the cascade, so this reproduces a table created by
    an older plugin version that lacks ``ON DELETE CASCADE``.
    """
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        with foreign_keys_disabled():
            Solves.query.filter_by(challenge_id=challenge_id).delete()
            db.session.commit()
            assert AwardedValue.query.count() == 1

            assert purge_orphaned_snapshots() == 1
            assert AwardedValue.query.count() == 0


def test_purge_removes_pre_existing_orphans(app):
    """Rows whose solve never existed are removed at start-up."""
    with app.app_context():
        with foreign_keys_disabled():
            db.session.execute(
                AwardedValue.__table__.insert().values(solve_id=999999, awarded_value=1)
            )
            db.session.commit()
            assert AwardedValue.query.count() == 1

            assert purge_orphaned_snapshots() == 1
            assert AwardedValue.query.count() == 0


def test_migration_is_idempotent(app):
    """Running the migration against an existing table is a no-op."""
    with app.app_context():
        spec = importlib.util.spec_from_file_location("fd_migration", MIGRATION_PATH)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        assert migration.revision == "fd000001"
        assert migration.down_revision is None

        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        AwardedValue.__table__.drop(bind=db.engine)
        assert "fixed_dynamic_awarded_values" not in inspect(db.engine).get_table_names()

        with db.engine.connect() as connection:
            context = MigrationContext.configure(connection)
            operations = Operations(context)
            migration.upgrade(op=operations)
            migration.upgrade(op=operations)  # already exists, must not raise
            migration.downgrade(op=operations)
            migration.downgrade(op=operations)
            migration.upgrade(op=operations)

        tables = inspect(db.engine).get_table_names()
        assert "fixed_dynamic_awarded_values" in tables


def test_plugin_upgrade_can_run_twice(app):
    """CTFd's plugin upgrade path is safe to call on every start-up."""
    with app.app_context():
        plugin_migrations.upgrade(plugin_name=PLUGIN_DIR)
        plugin_migrations.upgrade(plugin_name=PLUGIN_DIR)
        assert "fixed_dynamic_awarded_values" in inspect(db.engine).get_table_names()


def test_templates_are_served_from_the_runtime_directory(app):
    """Hard-coded template paths would break when the plugin directory is renamed."""
    with app.app_context():
        create_template = FixedDynamicChallengeType.templates["create"]
        assert create_template == f"/plugins/{PLUGIN_DIR}/templates/create.html"
        assert PLUGIN_DIR == Path(__file__).resolve().parent.parent.name

        client = login_as_user(app, "admin")
        response = client.get(create_template)
        assert response.status_code == 200
        assert b'name="initial"' in response.data

        update_response = client.get(FixedDynamicChallengeType.templates["update"])
        assert update_response.status_code == 200

        types = client.get("/api/v1/challenges/types").get_json()["data"]
        assert "fixed_dynamic" in types
        assert 'name="initial"' in types["fixed_dynamic"]["create"]


def test_version_guard_accepts_supported_versions():
    """The tested series passes the version check without warnings."""
    assert ctfd_version()[:2] == (3, 8)
    assert _version_problems() == []


def test_version_guard_warns_outside_the_tested_range(monkeypatch):
    """An unknown CTFd version is reported instead of silently mis-scoring."""

    monkeypatch.setattr("CTFd.__version__", "4.0.0", raising=False)
    problems = _version_problems()
    assert problems
    assert "outside the tested range" in problems[0]


def test_compatibility_check_passes_on_supported_core():
    """Every API the patches rely on exists in the running CTFd."""
    assert _compatibility_problems() == []


def test_compatibility_check_reports_a_missing_core_function(monkeypatch):
    """A removed core function disables the plugin with a precise message."""
    import CTFd.utils.scores

    monkeypatch.delattr(CTFd.utils.scores, "get_standings")
    problems = _compatibility_problems()
    assert any("CTFd.utils.scores.get_standings is missing" in item for item in problems)


def test_utcnow_is_naive_utc():
    """Timestamps match CTFd's naive UTC DateTime columns."""
    now = _utcnow()
    assert now.tzinfo is None
    reference = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    assert abs((reference - now).total_seconds()) < 5


def test_snapshot_created_is_naive_utc(app):
    """The stored snapshot timestamp has no timezone, like CTFd's columns."""
    with app.app_context():
        make_user(db, "u1")
        challenge = make_challenge(db)
        challenge_id = challenge.id
        solve(client_for(app, "u1"), challenge_id)

        snapshot = AwardedValue.query.one()
        assert snapshot.created is not None
        assert snapshot.created.tzinfo is None


def test_standard_challenge_can_still_be_created(app):
    """The plugin does not affect the standard challenge type."""
    with app.app_context():
        admin = login_as_user(app, "admin")
        response = admin.post(
            "/api/v1/challenges",
            json={
                "name": "plain",
                "description": "d",
                "category": "c",
                "type": "standard",
                "value": 100,
            },
        )
        assert response.status_code == 200, response.get_json()
        challenge_id = response.get_json()["data"]["id"]
        db.session.add(Flags(challenge_id=challenge_id, content="flag{x}", type="static"))
        db.session.commit()

        make_user(db, "u1")
        solve(client_for(app, "u1"), challenge_id, flag="flag{x}")
        assert AwardedValue.query.count() == 0
        assert {row.name: row.score for row in get_standings()} == {"u1": 100}
        assert solve_count(challenge_id) == 1
