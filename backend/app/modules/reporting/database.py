from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import create_engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings
from app.modules.reporting.exceptions import ReportingUnavailable


class ReportingBase(DeclarativeBase):
    pass


@lru_cache
def get_reporting_factory() -> sessionmaker[Session]:
    settings = get_settings()
    url = settings.reporting_database_url
    if url is None:
        raise ReportingUnavailable()
    if settings.runtime_environment == "production" and settings.database_url is not None:
        a, b = make_url(str(url)), make_url(str(settings.database_url))
        if not a.database or a.database == b.database:
            raise ReportingUnavailable()
    return sessionmaker(bind=create_engine(str(url), pool_pre_ping=True), expire_on_commit=False)


def get_reporting_session() -> Iterator[Session]:
    with get_reporting_factory()() as session:
        yield session
