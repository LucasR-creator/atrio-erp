"""Restaura uma cópia SQLite em um caminho novo, sem sobrescrever o banco atual."""

import argparse
import os
import sqlite3
from contextlib import closing
from pathlib import Path


def restore_backup(source: Path, destination: Path) -> None:
    source, destination = source.resolve(), destination.resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # O_EXCL impede sobrescrever um arquivo existente, mesmo se surgir em concorrência.
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(descriptor)
    try:
        with closing(
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        ) as original:
            with closing(sqlite3.connect(destination)) as restored:
                original.backup(restored)
                if restored.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError(
                        "A cópia não passou na verificação de integridade."
                    )
                if restored.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("A cópia contém referências órfãs.")
                if not restored.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='companies'"
                ).fetchone():
                    raise ValueError("O arquivo não contém o esquema do Átrio.")
    except Exception:
        destination.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("destino_novo", type=Path)
    args = parser.parse_args()
    restore_backup(args.backup, args.destino_novo)
    print(f"Restauração verificada: {args.destino_novo}")
