"""Migrações explícitas, sem importar ou iniciar a aplicação."""

import os
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine

from models import Base

root = Path(__file__).resolve().parents[1]
url = os.getenv("DATABASE_URL", "sqlite:///" + str(root / "data" / "atrio.db"))
if url.startswith("sqlite:"):
    (root / "data").mkdir(exist_ok=True)

if context.is_offline_mode():
    context.configure(url=url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = create_engine(url)
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=Base.metadata, compare_type=True
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()
