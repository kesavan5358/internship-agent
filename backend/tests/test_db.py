from sqlalchemy import inspect, text

from internship_agent.db import init_db

EXPECTED_TABLES = {
    "profile_fact", "verified_answer", "job", "match", "document", "application",
    "application_event", "approval", "ai_task", "ai_call", "audit_log",
}


def test_all_tables_created(engine):
    assert EXPECTED_TABLES <= set(inspect(engine).get_table_names())


def test_sqlite_pragmas(engine):
    with engine.connect() as c:
        assert c.execute(text("PRAGMA journal_mode")).scalar().lower() == "wal"
        assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert c.execute(text("PRAGMA busy_timeout")).scalar() == 5000


def test_schema_comes_from_alembic(engine):
    with engine.connect() as c:
        assert c.execute(text("SELECT version_num FROM alembic_version")).scalar()


def test_init_db_is_idempotent(engine):
    init_db(engine)
    init_db(engine)
