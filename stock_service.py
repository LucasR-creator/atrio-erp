"""Movimentação atômica de estoque para SQLite e PostgreSQL."""

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from models import Stock

# Compatível com a coluna INTEGER dos bancos já existentes.
MAX_STOCK = 2_147_483_647


def change_stock(
    db: Session, product_id: int, branch_id: int, delta: int
) -> int | None:
    """Retorna o novo saldo, ou None se a movimentação não for possível.

    O chamador valida empresa, filial e produto e controla a transação.
    """
    if delta == 0 or abs(delta) > MAX_STOCK:
        raise ValueError("Movimentação inválida")

    if delta < 0:
        # Verificação e baixa acontecem na mesma instrução SQL.
        statement = (
            update(Stock)
            .where(
                Stock.product_id == product_id,
                Stock.branch_id == branch_id,
                Stock.quantity >= -delta,
            )
            .values(quantity=Stock.quantity + delta)
            .returning(Stock.quantity)
        )
    else:
        # Cria o saldo ausente ou soma ao existente, inclusive em concorrência.
        dialect = db.get_bind().dialect.name
        insert = {"sqlite": sqlite_insert, "postgresql": pg_insert}[dialect]
        statement = (
            insert(Stock)
            .values(product_id=product_id, branch_id=branch_id, quantity=delta)
            .on_conflict_do_update(
                index_elements=[Stock.product_id, Stock.branch_id],
                set_={"quantity": Stock.quantity + delta},
                where=Stock.quantity <= MAX_STOCK - delta,
            )
            .returning(Stock.quantity)
        )
    return db.execute(statement).scalar_one_or_none()
