from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.app.config import settings


def _build_connect_args(database_url: str) -> dict:
    """Configure connect_args based on SQLite vs PostgreSQL."""
    if database_url.startswith("sqlite"):
        return {"check_same_thread": False}
    return {}


engine = create_engine(
    settings.DATABASE_URL,
    connect_args=_build_connect_args(settings.DATABASE_URL),
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def reconfigure_database(database_url: str) -> None:
    """Dispose the current engine and rebind SessionLocal to a new database URL."""
    global engine
    old_engine = engine
    new_engine = create_engine(
        database_url,
        connect_args=_build_connect_args(database_url),
        pool_pre_ping=True,
    )
    engine = new_engine
    SessionLocal.configure(bind=new_engine)
    if old_engine is not None:
        old_engine.dispose()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
