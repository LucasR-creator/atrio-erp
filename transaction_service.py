"""Operações transacionais compartilhadas por SQLite e PostgreSQL."""

import hashlib
import time

from sqlalchemy import case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from models import LoginRateLimit, SaleRequestKey


def dialect_insert(db: Session, model):
    return {"sqlite": sqlite_insert, "postgresql": pg_insert}[
        db.get_bind().dialect.name
    ](model)


def claim_sale(db: Session, company_id: int, key: str, request_hash: str):
    """Reserva a chave na mesma transação da venda; espera uma reserva concorrente."""
    stmt = (
        dialect_insert(db, SaleRequestKey)
        .values(company_id=company_id, key=key, request_hash=request_hash)
        .on_conflict_do_nothing(
            index_elements=[SaleRequestKey.company_id, SaleRequestKey.key]
        )
    )
    created = (
        db.execute(stmt.returning(SaleRequestKey.key)).scalar_one_or_none() is not None
    )
    record = db.get(SaleRequestKey, (company_id, key))
    return created, record


def reserve_login_attempt(
    db: Session, address: str, limit: int, window: int
) -> int | None:
    """Retorna segundos de espera se a tentativa ultrapassar a janela compartilhada."""
    key = hashlib.sha256(address.encode()).hexdigest()
    now = int(time.time())
    db.execute(delete(LoginRateLimit).where(LoginRateLimit.expires_at <= now))
    expired = LoginRateLimit.expires_at <= now
    stmt = (
        dialect_insert(db, LoginRateLimit)
        .values(key=key, attempts=1, expires_at=now + window)
        .on_conflict_do_update(
            index_elements=[LoginRateLimit.key],
            set_={
                "attempts": case((expired, 1), else_=LoginRateLimit.attempts + 1),
                "expires_at": case(
                    (expired, now + window), else_=LoginRateLimit.expires_at
                ),
            },
            where=or_(expired, LoginRateLimit.attempts < limit),
        )
        .returning(LoginRateLimit.attempts)
    )
    accepted = db.execute(stmt).scalar_one_or_none() is not None
    if accepted:
        return None
    end = db.scalar(select(LoginRateLimit.expires_at).where(LoginRateLimit.key == key))
    return max(1, (end or now + window) - now)
