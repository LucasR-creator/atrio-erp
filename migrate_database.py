"""Aplica migrações em bancos novos ou existentes sem apagar dados."""

import os
from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from models import Base

ROOT = Path(__file__).resolve().parent
NEW_TABLES = {"sale_request_keys", "finance_settlements", "login_rate_limits"}
NEW_INDEXES = {
    "ix_sessions_expires_at",
    "ix_sales_company_status_date",
    "ix_finance_company_status_direction_date",
    "ix_finance_settlements_paid_at",
    "ix_login_rate_limits_expires_at",
}


def migrate():
    url = os.getenv("DATABASE_URL", "sqlite:///" + str(ROOT / "data" / "atrio.db"))
    if url.startswith("sqlite:"):
        (ROOT / "data").mkdir(exist_ok=True)
    config = Config(str(ROOT / "alembic.ini"))
    engine = create_engine(url)
    with engine.connect() as conn:
        names = set(inspect(conn).get_table_names())
        if not names or "alembic_version" in names:
            ordinary = True
        else:
            ordinary = False
            changes = compare_metadata(
                MigrationContext.configure(conn, opts={"compare_type": True}),
                Base.metadata,
            )
            for change in changes:
                if isinstance(change, tuple) and (
                    (change[0] == "add_table" and change[1].name in NEW_TABLES)
                    or (change[0] == "add_index" and change[1].name in NEW_INDEXES)
                ):
                    continue
                raise RuntimeError(
                    f"Esquema legado diferente do esperado: {change!r}. Faça backup e revise antes de migrar."
                )
    if ordinary:
        engine.dispose()
        command.upgrade(config, "head")
        return
    # A versão anterior não possuía alembic_version. Somente adições conhecidas são aceitas.
    Base.metadata.create_all(engine)
    for table in Base.metadata.tables.values():
        for index in table.indexes:
            if index.name in NEW_INDEXES:
                index.create(engine, checkfirst=True)
    with engine.connect() as conn:
        remaining = compare_metadata(
            MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata
        )
        if remaining:
            raise RuntimeError(
                f"Esquema não corresponde à revisão de adoção: {remaining!r}"
            )
    engine.dispose()
    command.stamp(config, "0002_reliability")
    command.upgrade(config, "head")


if __name__ == "__main__":
    migrate()
