"""Migration-chain integrity tests.

The structural tests always run. The PostgreSQL test runs only when
``AGENT_INTEGRATION_DATABASE_URL`` points at a server where it may create and drop a
disposable database; it never touches the database named in that URL.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.db.base import Base

BACKEND = Path(__file__).resolve().parents[1]


def _script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini")))


def _baseline_module():
    path = next((BACKEND / "alembic" / "versions").glob("20261203_0001_*.py"))
    spec = importlib.util.spec_from_file_location("baseline_0001", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_chain_is_linear_with_one_head():
    script = _script()
    assert len(script.get_heads()) == 1
    revisions = list(script.walk_revisions())
    assert revisions[-1].down_revision is None
    assert all(not isinstance(rev.down_revision, tuple) for rev in revisions), "merge revisions are not expected"


def test_initial_migration_is_a_frozen_baseline_not_the_current_models():
    module = _baseline_module()
    baseline = module.baseline_metadata()
    current = set(Base.metadata.tables)
    assert set(baseline.tables) == current - module.LATER_TABLES
    for table, columns in module.LATER_COLUMNS.items():
        assert not columns & set(baseline.tables[table].columns.keys()), table
        assert columns <= set(Base.metadata.tables[table].columns.keys()), f"{table}: LATER_COLUMNS lists a column the model no longer has"
    # Foreign keys between baseline tables survive the copy.
    assert sum(len(table.foreign_key_constraints) for table in baseline.tables.values()) >= 40


@pytest.mark.integration
def test_fresh_postgres_upgrade_downgrade_and_zero_drift():
    server_url = os.environ.get("AGENT_INTEGRATION_DATABASE_URL")
    if not server_url:
        pytest.skip("live integration unavailable: AGENT_INTEGRATION_DATABASE_URL is not set")
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    name = f"migration_check_{uuid.uuid4().hex[:10]}"
    admin = sa.create_engine(server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = sa.engine.make_url(server_url).set(database=name).render_as_string(hide_password=False)
    env = {**os.environ, "DATABASE_URL": url, "JWT_SECRET_KEY": "migration-test-secret-key-0123456789abcdef", "APP_ENV": "test"}

    def alembic(*args: str) -> None:
        result = subprocess.run([sys.executable, "-m", "alembic", *args], cwd=BACKEND, env=env, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-3000:]

    def drift() -> list:
        engine = sa.create_engine(url)
        try:
            with engine.connect() as connection:
                return compare_metadata(MigrationContext.configure(connection, opts={"compare_type": True}), Base.metadata)
        finally:
            engine.dispose()

    def insurer_history_is_append_only() -> None:
        """Raw SQL cannot change or delete insurer decisions (PostgreSQL triggers from 0014)."""
        engine = sa.create_engine(url)
        ids = {name: str(uuid.uuid4()) for name in ("insurer", "submission", "decision", "application")}
        try:
            with engine.begin() as connection:
                # Foreign keys are irrelevant here; replica mode skips them (and triggers) for the fixture rows only.
                connection.execute(sa.text("SET LOCAL session_replication_role = replica"))
                connection.execute(sa.text("INSERT INTO insurer_submissions (id, application_id, insurer_id, submission_number, claim_reference, submitted_by_user_id, "
                                           "policy_version_id, eligibility_check_id, requested_amount, inputs, rules_version, rules_snapshot, submitted_at) "
                                           "VALUES (:s, :a, :i, 1, 'T-CLM', :a, :a, :a, 1, '{}', 1, '{}', now())"), {"s": ids["submission"], "a": ids["application"], "i": ids["insurer"]})
                connection.execute(sa.text("INSERT INTO insurer_decisions (id, submission_id, application_id, insurer_id, sequence, decision, reason, conditions, "
                                           "missing_requirements, rule_results, reference_number, decided_by, engine_version, responded_at) "
                                           "VALUES (:d, :s, :a, :i, 1, 'REJECTED', 'r', '[]', '[]', '[]', 'T-DEC', 'DECISION_ENGINE', 't', now())"),
                                   {"d": ids["decision"], "s": ids["submission"], "a": ids["application"], "i": ids["insurer"]})
            for statement in ("UPDATE insurer_decisions SET decision = 'APPROVED'", "DELETE FROM insurer_decisions",
                              "UPDATE insurer_submissions SET requested_amount = 2", "DELETE FROM insurer_submissions",
                          # discharges (0015) references insurer_decisions, so TRUNCATE needs CASCADE; both tables refuse it.
                          "TRUNCATE insurer_decisions CASCADE"):
                with pytest.raises(sa.exc.DBAPIError, match="append-only"):
                    with engine.begin() as connection:
                        connection.execute(sa.text(statement))
            with engine.connect() as connection:
                assert connection.scalar(sa.text("SELECT decision FROM insurer_decisions")) == "REJECTED"
            with engine.begin() as connection:  # leave the database empty for the downgrade
                connection.execute(sa.text("SET LOCAL session_replication_role = replica"))
                connection.execute(sa.text("DELETE FROM insurer_decisions"))
                connection.execute(sa.text("DELETE FROM insurer_submissions"))
        finally:
            engine.dispose()

    try:
        alembic("upgrade", "head")
        assert drift() == []
        insurer_history_is_append_only()
        alembic("downgrade", "base")
        alembic("upgrade", "head")
        assert drift() == []
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
