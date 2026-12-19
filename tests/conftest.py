import os

# One BLAS thread per test process: under xdist each worker otherwise starts a thread per core (16 workers x 32 threads
# ran the machine out of memory, 2026-12-19).
for _var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_var, "1")

import pytest


@pytest.fixture(autouse=True, scope="session")
def _keep_tests_out_of_the_real_log():
    """CLI commands invoked by tests call `setup_logging`, which would attach the real `logs/fpl_agent.log`; simulated
    failures then read as production errors. Marked configured up front so it never attaches."""
    from fpl_agent import logging_setup

    logging_setup._configured = True
    yield


@pytest.fixture(autouse=True)
def _no_bsd_by_default(monkeypatch):
    """The real `.env` carries a BSD token; tests never spend it. A test that wants BSD sets `bsd.available` itself."""
    from fpl_agent.providers import bsd

    monkeypatch.setattr(bsd, "available", lambda: False)


@pytest.fixture(scope="session")
def _migrated_template(tmp_path_factory):
    """One fully migrated database per test run (per worker under xdist), copied for every test: running all the
    migrations for each test was most of the suite's time (2026-12-19)."""
    import fpl_agent.database.connection as connection
    from fpl_agent.database.migrate import run_migrations

    folder = tmp_path_factory.mktemp("template")
    saved = connection.DATA_DIR, connection.DB_PATH
    connection.DATA_DIR, connection.DB_PATH = folder, folder / "template.db"
    try:
        conn = connection.get_connection()
        run_migrations(conn)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.close()
    finally:
        connection.DATA_DIR, connection.DB_PATH = saved
    return folder / "template.db"


@pytest.fixture
def db_conn(tmp_path, monkeypatch, _migrated_template):
    import shutil

    target = tmp_path / "test.db"
    shutil.copyfile(_migrated_template, target)
    monkeypatch.setattr("fpl_agent.database.connection.DATA_DIR", tmp_path)
    monkeypatch.setattr("fpl_agent.database.connection.DB_PATH", target)

    from fpl_agent.database.connection import get_connection
    from fpl_agent.database.migrate import run_migrations

    conn = get_connection()
    run_migrations(conn)   # a no-op on the copy; kept so a test that adds a migration still gets it
    yield conn
    conn.close()
