import logging

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

from app.core.config import settings
from app.db.mongo import get_mongo_db

logger = logging.getLogger(__name__)

engine = create_engine(
    settings.database_url,
    future=True,
    pool_pre_ping=True,
)

if settings.log_profile == "extended":
    import time

    from sqlalchemy import event

    _sql_logger = logging.getLogger("app.db.sql")

    @event.listens_for(engine, "before_cursor_execute")
    def _sql_started(conn, cursor, statement, parameters, context, executemany):
        conn.info.setdefault("lab6_sql_started", []).append(time.perf_counter())

    @event.listens_for(engine, "after_cursor_execute")
    def _sql_finished(conn, cursor, statement, parameters, context, executemany):
        duration_ms = (time.perf_counter() - conn.info["lab6_sql_started"].pop()) * 1000
        # Statement text only (placeholders), never bound parameters.
        _sql_logger.debug(
            "SQL | duration_ms=%.2f | rows=%s | statement=%s",
            duration_ms,
            cursor.rowcount,
            " ".join(statement.split())[:500],
        )


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def get_sql_db():
    db = SessionLocal()
    logger.debug("SQL database session opened")
    try:
        yield db
    finally:
        db.close()
        logger.debug("SQL database session closed")


def get_db():
    if settings.database_backend == "mongodb":
        yield from get_mongo_db()
        return
    yield from get_sql_db()
