import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from restaurar_backup import restore_backup

ROOT = Path(__file__).resolve().parents[1]


def alembic(db, *args):
    env = {**os.environ, "DATABASE_URL": "sqlite:///" + str(db)}
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )


def test_migrate_existing_database_and_preserve_data(tmp_path):
    db = tmp_path / "legacy.db"
    alembic(db, "upgrade", "0001_initial")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO companies (id,name,tax_id,industry,created_at) VALUES (1,'Empresa','','Comércio','2026-01-01')"
        )
        conn.commit()
    alembic(db, "upgrade", "head")
    alembic(db, "check")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT name FROM companies").fetchone() == ("Empresa",)
        assert conn.execute("SELECT version_num FROM alembic_version").fetchone() == (
            "0002_reliability",
        )
        assert conn.execute("SELECT count(*) FROM sale_request_keys").fetchone() == (0,)


def test_restore_backup_preserves_data_and_refuses_overwrite(tmp_path):
    db = tmp_path / "original.db"
    alembic(db, "upgrade", "head")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(
            "INSERT INTO companies (id,name,tax_id,industry,created_at) VALUES (1,'Empresa','','Comércio','2026-01-01')"
        )
        conn.commit()
    restored = tmp_path / "restored.db"
    restore_backup(db, restored)
    with closing(sqlite3.connect(restored)) as conn:
        assert conn.execute("SELECT name FROM companies").fetchone() == ("Empresa",)
    with pytest.raises(FileExistsError):
        restore_backup(db, restored)


def test_adopt_unversioned_legacy_database(tmp_path):
    db = tmp_path / "unversioned.db"
    alembic(db, "upgrade", "0001_initial")
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DROP TABLE alembic_version")
        conn.execute(
            "INSERT INTO companies (id,name,tax_id,industry,created_at) VALUES (1,'Empresa','','Comércio','2026-01-01')"
        )
        conn.commit()
    env = {**os.environ, "DATABASE_URL": "sqlite:///" + str(db)}
    subprocess.run(
        [sys.executable, "migrate_database.py"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    alembic(db, "check")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT name FROM companies").fetchone() == ("Empresa",)
