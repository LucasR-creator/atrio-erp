"""Indicadores calculados no banco e agrupados pelo fuso comercial."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from models import (
    Customer,
    FinanceEntry,
    FinanceSettlement,
    Product,
    Sale,
    Stock,
)


def month_shift(value: datetime, delta: int) -> datetime:
    year, month = divmod(value.year * 12 + value.month - 1 + delta, 12)
    return value.replace(
        year=year, month=month + 1, day=1, hour=0, minute=0, second=0, microsecond=0
    )


def metrics(db: Session, company_id: int, now: datetime) -> dict:
    def utc(value):
        return value.astimezone(timezone.utc)

    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month, following, previous = (
        month_shift(now, 0),
        month_shift(now, 1),
        month_shift(now, -1),
    )
    year = month.replace(month=1)
    next_year = year.replace(year=year.year + 1)

    def between(column, start, end):
        return (column >= utc(start)) & (column < utc(end))

    def total(column, condition):
        return func.coalesce(func.sum(case((condition, column), else_=0)), 0)

    sales_filter = (Sale.company_id == company_id, Sale.status == "Concluída")
    current_month = between(Sale.created_at, month, following)
    (
        day_revenue,
        month_revenue,
        previous_revenue,
        year_revenue,
        month_cogs,
        count,
        month_count,
    ) = db.execute(
        select(
            total(
                Sale.total_cents, between(Sale.created_at, day, day + timedelta(days=1))
            ),
            total(Sale.total_cents, current_month),
            total(Sale.total_cents, between(Sale.created_at, previous, month)),
            total(Sale.total_cents, between(Sale.created_at, year, next_year)),
            total(Sale.cost_cents, current_month),
            func.count(Sale.id),
            total(1, current_month),
        ).where(*sales_filter)
    ).one()

    paid = FinanceEntry.status == "Pago"
    pending = FinanceEntry.status == "Pendente"
    incoming = FinanceEntry.direction == "entrada"
    outgoing = FinanceEntry.direction == "saida"
    paid_at = func.coalesce(FinanceSettlement.paid_at, FinanceEntry.created_at)
    cash, expenses, pending_in, pending_out = db.execute(
        select(
            total(
                case(
                    (incoming, FinanceEntry.amount_cents),
                    else_=-FinanceEntry.amount_cents,
                ),
                paid,
            ),
            total(
                FinanceEntry.amount_cents,
                paid & outgoing & between(paid_at, month, following),
            ),
            total(FinanceEntry.amount_cents, pending & incoming),
            total(FinanceEntry.amount_cents, pending & outgoing),
        )
        .select_from(FinanceEntry)
        .outerjoin(FinanceSettlement, FinanceSettlement.entry_id == FinanceEntry.id)
        .where(FinanceEntry.company_id == company_id)
    ).one()

    balances = (
        select(
            Product.id.label("id"),
            Product.name.label("name"),
            Product.sku.label("sku"),
            Product.minimum.label("minimum"),
            func.coalesce(func.sum(Stock.quantity), 0).label("quantity"),
        )
        .outerjoin(Stock, Stock.product_id == Product.id)
        .where(Product.company_id == company_id, Product.active.is_(True))
        .group_by(Product.id, Product.name, Product.sku, Product.minimum)
        .subquery()
    )
    product_count, stock_units = db.execute(
        select(func.count(), func.coalesce(func.sum(balances.c.quantity), 0))
    ).one()
    low_filter = balances.c.quantity <= balances.c.minimum
    low_count = db.scalar(select(func.count()).select_from(balances).where(low_filter))
    low = [
        dict(row)
        for row in db.execute(
            select(balances)
            .where(low_filter)
            .order_by(balances.c.name, balances.c.id)
            .limit(12)
        ).mappings()
    ]

    # Série limitada aos oito meses do calendário recentes, sem carregar vendas individuais.
    periods = [month_shift(now, delta) for delta in range(-7, 1)]
    conditions = [
        between(Sale.created_at, start, month_shift(start, 1)) for start in periods
    ]
    series_values = db.execute(
        select(
            *[total(Sale.total_cents, x) for x in conditions],
            *[total(1, x) for x in conditions],
        ).where(
            *sales_filter,
            Sale.created_at >= utc(periods[0]),
            Sale.created_at < utc(following),
        )
    ).one()
    chart = [
        {"month": start.strftime("%Y-%m"), "revenue": series_values[i] / 100}
        for i, start in enumerate(periods)
        if series_values[i + 8]
    ]

    return {
        "day_revenue": day_revenue / 100,
        "month_revenue": month_revenue / 100,
        "previous_month_revenue": previous_revenue / 100,
        "monthly_change_percent": round(
            100 * (month_revenue - previous_revenue) / previous_revenue, 1
        )
        if previous_revenue
        else None,
        "year_revenue": year_revenue / 100,
        "gross_profit": (month_revenue - month_cogs) / 100,
        "operating_result": (month_revenue - month_cogs - expenses) / 100,
        "expenses": expenses / 100,
        "cash": cash / 100,
        "sales_count": count,
        "month_sales_count": month_count,
        "product_count": product_count,
        "stock_units": stock_units,
        "low_stock": low,
        "low_stock_count": low_count,
        "customer_count": db.scalar(
            select(func.count(Customer.id)).where(Customer.company_id == company_id)
        ),
        "pending_in": pending_in / 100,
        "pending_out": pending_out / 100,
        "monthly_series": chart,
    }
