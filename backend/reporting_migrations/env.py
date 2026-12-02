from alembic import context
from sqlalchemy import create_engine, make_url, pool

from app.core.config import get_settings
from app.modules.reporting.database import ReportingBase
from app.modules.reporting import models  # noqa: F401
from app.modules.reporting import snapshot_models  # noqa: F401


def reporting_url() -> str:
    settings = get_settings()
    if settings.reporting_database_url is None:
        raise RuntimeError("BACKEND_REPORTING_DATABASE_URL is required")
    url = str(settings.reporting_database_url)
    if settings.runtime_environment == "production" and settings.database_url is not None:
        a, b = make_url(url), make_url(str(settings.database_url))
        if not a.database or a.database == b.database:
            raise RuntimeError("Production reporting must use its own database")
    return url


if context.is_offline_mode():
    context.configure(url=reporting_url(), target_metadata=ReportingBase.metadata,
                      version_table="reporting_alembic_version", literal_binds=True,
                      dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(reporting_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=ReportingBase.metadata,
                          version_table="reporting_alembic_version")
        with context.begin_transaction():
            context.run_migrations()
