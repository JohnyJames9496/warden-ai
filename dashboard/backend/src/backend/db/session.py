"""
Database engine + session handling.

We use plain (sync) SQLAlchemy sessions here — simpler to reason about than
async sessions, and plenty fast for this project's scale.
"""

from collections.abc import Generator

from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import Session, sessionmaker

from backend.config import get_settings

settings = get_settings()

database_url = make_url(settings.database_url)
if database_url.get_backend_name() == "sqlite":
    engine = create_engine(database_url, pool_pre_ping=True)
else:
    engine = create_engine(
        database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
    )

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)



def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency: yields a DB session, always closed after the request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
