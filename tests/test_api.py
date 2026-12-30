import atexit
import os
from pathlib import Path
import tempfile
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

# Só permite a execução PostgreSQL contra um banco explicitamente dedicado a testes.
test_url = os.getenv("ATRIO_TEST_POSTGRES_URL")
if test_url:
    from sqlalchemy.engine import make_url

    parsed = make_url(test_url)
    if parsed.get_backend_name() != "postgresql" or parsed.database != "atrio_test":
        raise RuntimeError("Use exclusivamente um banco PostgreSQL chamado atrio_test.")
    os.environ["DATABASE_URL"] = test_url
else:
    _db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
    _db.close()
    os.environ["DATABASE_URL"] = "sqlite:///" + _db.name

import main
from models import LoginRateLimit


@atexit.register
def cleanup_database():
    main.engine.dispose()
    if not test_url:
        Path(_db.name).unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def reset_db():
    main.Base.metadata.drop_all(main.engine)
    main.Base.metadata.create_all(main.engine)
    with main.SessionLocal.begin() as db:
        db.query(LoginRateLimit).delete()
    yield


@pytest.fixture
def client():
    with TestClient(main.app, headers={"X-Atrio-Request": "1"}) as c:
        yield c


def post_sale(client, *, json, key=None):
    return client.post(
        "/api/sales", json=json, headers={"Idempotency-Key": key or uuid4().hex}
    )


def register(client):
    r = client.post(
        "/api/auth/register",
        json={
            "company": "Empresa Teste",
            "name": "Lucas",
            "email": "lucas@example.com",
            "password": "senha-segura-123",
        },
    )
    assert r.status_code == 200, r.text
    return client.get("/api/me").json()["branches"][0]["id"]


def test_login_and_limit(client):
    register(client)
    client.post("/api/auth/logout")
    for _ in range(5):
        assert (
            client.post(
                "/api/auth/login",
                json={"email": "lucas@example.com", "password": "errada"},
            ).status_code
            == 401
        )
    limited = client.post(
        "/api/auth/login",
        json={"email": "lucas@example.com", "password": "senha-segura-123"},
    )
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) > 0
    with main.SessionLocal.begin() as db:
        db.query(LoginRateLimit).delete()
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "lucas@example.com", "password": "senha-segura-123"},
        ).status_code
        == 200
    )
    assert client.get("/api/me").status_code == 200


def test_stock_and_sale_flow(client):
    branch = register(client)
    response = client.post(
        "/api/products",
        json={
            "name": "Produto teste",
            "sku": "TESTE",
            "price": "12.50",
            "cost": "5",
            "branch_id": branch,
            "initial_quantity": 5,
        },
    )
    assert response.status_code == 200, response.text
    product = response.json()["id"]
    assert (
        client.post(
            "/api/stock", json={"product_id": product, "branch_id": branch, "delta": -6}
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/stock", json={"product_id": product, "branch_id": branch, "delta": 2}
        ).json()["quantity"]
        == 7
    )
    response = post_sale(
        client,
        json={
            "branch_id": branch,
            "payment": "Pix",
            "items": [{"product_id": product, "quantity": 3}],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 37.5
    assert client.get("/api/products").json()[0]["quantity"] == 4
    assert client.get("/api/finance").json()[0]["amount"] == 37.5
    assert (
        post_sale(
            client,
            json={
                "branch_id": branch,
                "payment": "Pix",
                "items": [{"product_id": product, "quantity": 5}],
            },
        ).status_code
        == 409
    )
    assert client.get("/api/products").json()[0]["quantity"] == 4


def test_invalid_inputs_return_422(client):
    branch = register(client)
    assert (
        client.post(
            "/api/products", json={"name": "Produto", "sku": "P", "minimum": "invalido"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/stock", json={"product_id": "abc", "branch_id": branch, "delta": 1}
        ).status_code
        == 422
    )
    assert (
        post_sale(
            client,
            json={
                "branch_id": branch,
                "payment": "Pix",
                "items": [{"product_id": 1, "quantity": "erro"}],
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/finance",
            json={
                "direction": "entrada",
                "amount": "erro",
                "description": "Teste",
                "branch_id": branch,
            },
        ).status_code
        == 422
    )


def test_static_pages_available(client):
    for path in (
        "/",
        "/entrar",
        "/cadastrar",
        "/painel",
        "/privacidade",
        "/assets/style.css",
    ):
        assert client.get(path).status_code == 200


def test_company_data_is_isolated_and_foreign_resources_rejected(client):
    first_branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Produto privado",
            "sku": "PRIVADO",
            "branch_id": first_branch,
            "initial_quantity": 4,
            "price": 10,
        },
    ).json()["id"]
    client.post("/api/auth/logout")
    other = client.post(
        "/api/auth/register",
        json={
            "company": "Outra Empresa",
            "name": "Outra Pessoa",
            "email": "outra@example.com",
            "password": "outra-senha-segura",
        },
    )
    assert other.status_code == 200
    second_branch = client.get("/api/me").json()["branches"][0]["id"]
    assert client.get("/api/products").json() == []
    assert client.put(f"/api/products/{product}", json={"price": 1}).status_code == 404
    assert (
        client.post(
            "/api/stock",
            json={"product_id": product, "branch_id": second_branch, "delta": 1},
        ).status_code
        == 404
    )
    assert (
        post_sale(
            client,
            json={
                "branch_id": first_branch,
                "payment": "Pix",
                "items": [{"product_id": product, "quantity": 1}],
            },
        ).status_code
        == 404
    )
    assert client.get("/api/sales").json() == []


def test_failed_multi_item_sale_does_not_change_stock_or_finances(client):
    branch = register(client)
    a = client.post(
        "/api/products",
        json={
            "name": "Produto A",
            "sku": "A",
            "branch_id": branch,
            "initial_quantity": 3,
            "price": 10,
        },
    ).json()["id"]
    b = client.post(
        "/api/products",
        json={
            "name": "Produto B",
            "sku": "B",
            "branch_id": branch,
            "initial_quantity": 1,
            "price": 5,
        },
    ).json()["id"]
    response = post_sale(
        client,
        json={
            "branch_id": branch,
            "payment": "Pix",
            "items": [
                {"product_id": a, "quantity": 1},
                {"product_id": b, "quantity": 2},
            ],
        },
    )
    assert response.status_code == 409
    quantities = {p["id"]: p["quantity"] for p in client.get("/api/products").json()}
    assert quantities == {a: 3, b: 1}
    assert client.get("/api/sales").json() == []
    assert client.get("/api/finance").json() == []


def test_mutations_require_security_header(client):
    register(client)
    with TestClient(main.app) as untrusted:
        response = untrusted.post(
            "/api/auth/login",
            json={"email": "lucas@example.com", "password": "senha-segura-123"},
        )
        assert response.status_code == 403


def concurrent_posts(client, path, payload, count=10):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(count)
    token = client.cookies.get("atrio_session")

    def submit():
        with TestClient(main.app, headers={"X-Atrio-Request": "1"}) as worker:
            worker.cookies.set("atrio_session", token)
            barrier.wait(timeout=10)
            return (
                post_sale(worker, json=payload)
                if path == "/api/sales"
                else worker.post(path, json=payload)
            ).status_code

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(lambda _: submit(), range(count)))


def test_concurrent_sales_never_oversell(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Última unidade",
            "sku": "LAST",
            "price": "12.50",
            "branch_id": branch,
            "initial_quantity": 1,
        },
    ).json()["id"]
    statuses = concurrent_posts(
        client,
        "/api/sales",
        {
            "branch_id": branch,
            "payment": "Pix",
            "items": [{"product_id": product, "quantity": 1}],
        },
    )
    assert sorted(statuses) == [200] + [409] * 9
    assert client.get("/api/products").json()[0]["quantity"] == 0
    assert len(client.get("/api/sales").json()) == 1
    assert len(client.get("/api/finance").json()) == 1
    with main.SessionLocal() as db:
        assert db.query(main.SaleItem).count() == 1
        assert db.query(main.StockMove).filter_by(reason="Venda").count() == 1


def test_concurrent_first_stock_entries_preserve_all_units(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Sem saldo",
            "sku": "NEW",
            "price": 10,
        },
    ).json()["id"]
    statuses = concurrent_posts(
        client,
        "/api/stock",
        {
            "branch_id": branch,
            "product_id": product,
            "delta": 1,
        },
    )
    assert statuses == [200] * 10
    assert client.get("/api/products").json()[0]["quantity"] == 10
    with main.SessionLocal() as db:
        assert db.query(main.Stock).count() == 1
        assert db.query(main.StockMove).count() == 10


def test_concurrent_manual_withdrawals_never_overdraw(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Saldo limitado",
            "sku": "LIMIT",
            "price": 10,
            "branch_id": branch,
            "initial_quantity": 3,
        },
    ).json()["id"]
    statuses = concurrent_posts(
        client,
        "/api/stock",
        {
            "branch_id": branch,
            "product_id": product,
            "delta": -1,
        },
    )
    assert sorted(statuses) == [200] * 3 + [409] * 7
    assert client.get("/api/products").json()[0]["quantity"] == 0
    with main.SessionLocal() as db:
        assert db.query(main.StockMove).filter_by(reason="Ajuste manual").count() == 3


def test_sale_and_manual_withdrawal_share_atomic_stock(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Último item",
            "sku": "MIX",
            "price": 10,
            "branch_id": branch,
            "initial_quantity": 1,
        },
    ).json()["id"]
    token = client.cookies.get("atrio_session")
    barrier = Barrier(2)

    def submit(path, payload):
        with TestClient(main.app, headers={"X-Atrio-Request": "1"}) as worker:
            worker.cookies.set("atrio_session", token)
            barrier.wait(timeout=10)
            return (
                post_sale(worker, json=payload)
                if path == "/api/sales"
                else worker.post(path, json=payload)
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        sale = pool.submit(
            submit,
            "/api/sales",
            {
                "branch_id": branch,
                "payment": "Pix",
                "items": [{"product_id": product, "quantity": 1}],
            },
        )
        move = pool.submit(
            submit,
            "/api/stock",
            {
                "branch_id": branch,
                "product_id": product,
                "delta": -1,
            },
        )
        assert sorted([sale.result(), move.result()]) == [200, 409]
    assert client.get("/api/products").json()[0]["quantity"] == 0
    with main.SessionLocal() as db:
        assert db.query(main.StockMove).count() == 2


def test_dashboard_uses_bahia_day_month_and_year(client, monkeypatch):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    branch = register(client)
    monkeypatch.setattr(main, "BUSINESS_TZ", ZoneInfo("America/Bahia"))
    monkeypatch.setattr(
        main,
        "business_now",
        lambda: datetime(2026, 12, 31, 22, 30, tzinfo=main.BUSINESS_TZ),
    )
    with main.SessionLocal() as db:
        company = db.query(main.Company).one()
        # Midnight in UTC is still the previous calendar day in Bahia.
        for value, timestamp in [
            (1000, datetime(2027, 1, 1, 1, tzinfo=timezone.utc)),
            (2000, datetime(2026, 12, 31, 2, tzinfo=timezone.utc)),
            (3000, datetime(2026, 12, 1, 1, tzinfo=timezone.utc)),
        ]:
            db.add(
                main.Sale(
                    company_id=company.id,
                    branch_id=branch,
                    payment="Pix",
                    total_cents=value,
                    cost_cents=0,
                    created_at=timestamp,
                )
            )
        db.add(
            main.FinanceEntry(
                company_id=company.id,
                branch_id=branch,
                direction="saida",
                description="Despesa",
                amount_cents=500,
                created_at=datetime(2027, 1, 1, 1, tzinfo=timezone.utc),
            )
        )
        db.commit()
    dashboard = client.get("/api/dashboard").json()
    assert dashboard["day_revenue"] == 10
    assert dashboard["month_revenue"] == 30
    assert dashboard["previous_month_revenue"] == 30
    assert dashboard["year_revenue"] == 60
    assert dashboard["expenses"] == 5
    assert dashboard["monthly_series"] == [
        {"month": "2026-11", "revenue": 30},
        {"month": "2026-12", "revenue": 30},
    ]
    assert client.get("/api/sales").json()[0]["created_at"].endswith("+00:00")


def test_money_overflow_sale_rolls_back(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Produto caro",
            "sku": "BIG",
            "price": "21474836.47",
            "branch_id": branch,
            "initial_quantity": 2,
        },
    ).json()["id"]
    response = post_sale(
        client,
        json={
            "branch_id": branch,
            "payment": "Pix",
            "items": [{"product_id": product, "quantity": 2}],
        },
    )
    assert response.status_code == 422
    assert client.get("/api/products").json()[0]["quantity"] == 2
    assert client.get("/api/sales").json() == []
    assert client.get("/api/finance").json() == []


def test_invalid_financial_date_and_customer_id(client):
    branch = register(client)
    assert (
        client.post(
            "/api/finance",
            json={
                "branch_id": branch,
                "direction": "saida",
                "description": "Despesa",
                "amount": 20,
                "due_date": "2026-02-30",
            },
        ).status_code
        == 422
    )
    assert (
        post_sale(
            client,
            json={
                "branch_id": branch,
                "customer_id": 0,
                "payment": "Pix",
                "items": [{"product_id": 1, "quantity": 1}],
            },
        ).status_code
        == 422
    )


def test_duplicate_product_entries_cannot_bypass_quantity_limit(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Produto",
            "sku": "DUP",
            "price": 1,
            "branch_id": branch,
            "initial_quantity": 200000,
        },
    ).json()["id"]
    response = post_sale(
        client,
        json={
            "branch_id": branch,
            "payment": "Pix",
            "items": [
                {"product_id": product, "quantity": 60000},
                {"product_id": product, "quantity": 60000},
            ],
        },
    )
    assert response.status_code == 422
    assert client.get("/api/products").json()[0]["quantity"] == 200000


def test_concurrent_duplicate_skus_return_conflict(client):
    register(client)
    statuses = concurrent_posts(
        client,
        "/api/products",
        {
            "name": "Mesmo SKU",
            "sku": "SAME",
            "price": 10,
        },
    )
    assert sorted(statuses) == [200] + [409] * 9
    assert len(client.get("/api/products").json()) == 1


def test_sale_retry_same_key_is_one_sale_and_conflicting_payload_rejected(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Produto",
            "sku": "RETRY",
            "branch_id": branch,
            "initial_quantity": 5,
            "price": 10,
        },
    ).json()["id"]
    payload = {
        "branch_id": branch,
        "payment": "Pix",
        "items": [{"product_id": product, "quantity": 1}],
    }
    key = uuid4().hex
    missing = client.post("/api/sales", json=payload)
    assert missing.status_code == 422
    first = post_sale(client, json=payload, key=key)
    second = post_sale(client, json=payload, key=key)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert (
        post_sale(client, json={**payload, "payment": "Dinheiro"}, key=key).status_code
        == 409
    )
    assert len(client.get("/api/sales").json()) == 1
    assert len(client.get("/api/finance").json()) == 1
    assert client.get("/api/products").json()[0]["quantity"] == 4


def test_concurrent_retries_same_key(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Retry",
            "sku": "RETRY",
            "branch_id": branch,
            "initial_quantity": 10,
            "price": 10,
        },
    ).json()["id"]
    payload = {
        "branch_id": branch,
        "payment": "Pix",
        "items": [{"product_id": product, "quantity": 1}],
    }
    key = uuid4().hex
    token = client.cookies.get("atrio_session")
    barrier = Barrier(10)

    def submit():
        with TestClient(main.app, headers={"X-Atrio-Request": "1"}) as worker:
            worker.cookies.set("atrio_session", token)
            barrier.wait(timeout=10)
            response = post_sale(worker, json=payload, key=key)
            return response.status_code, response.json()

    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: submit(), range(10)))
    assert all(status == 200 for status, _ in results)
    assert len({body["id"] for _, body in results}) == 1
    assert client.get("/api/products").json()[0]["quantity"] == 9
    assert len(client.get("/api/finance").json()) == 1


def test_failed_sale_does_not_reserve_idempotency_key(client):
    branch = register(client)
    product = client.post(
        "/api/products", json={"name": "Retry", "sku": "NO", "price": 10}
    ).json()["id"]
    payload = {
        "branch_id": branch,
        "payment": "Pix",
        "items": [{"product_id": product, "quantity": 1}],
    }
    key = uuid4().hex
    assert post_sale(client, json=payload, key=key).status_code == 409
    assert (
        client.post(
            "/api/stock", json={"product_id": product, "branch_id": branch, "delta": 1}
        ).status_code
        == 200
    )
    assert post_sale(client, json=payload, key=key).status_code == 200


def test_csv_exports_all_records(client):
    import csv, io

    branch = register(client)
    with main.SessionLocal.begin() as db:
        company = db.query(main.Company).one()
        db.add_all(
            [
                main.Sale(
                    company_id=company.id,
                    branch_id=branch,
                    payment="Pix",
                    total_cents=100,
                    cost_cents=0,
                )
                for _ in range(303)
            ]
        )
        db.add_all(
            [
                main.FinanceEntry(
                    company_id=company.id,
                    branch_id=branch,
                    direction="entrada",
                    description="Teste",
                    amount_cents=100,
                )
                for _ in range(503)
            ]
        )
    for kind, expected in [("sales", 303), ("finance", 503)]:
        response = client.get("/api/export/" + kind)
        rows = list(
            csv.reader(io.StringIO(response.text.lstrip("\ufeff")), delimiter=";")
        )
        assert response.status_code == 200
        assert len(rows) - 1 == expected


def test_employee_permissions_and_sales(client):
    branch = register(client)
    product = client.post(
        "/api/products",
        json={
            "name": "Produto",
            "sku": "P",
            "branch_id": branch,
            "initial_quantity": 3,
            "price": 10,
        },
    ).json()["id"]
    with main.SessionLocal.begin() as db:
        db.query(main.User).one().role = "employee"
    assert client.put(f"/api/products/{product}", json={"price": 1}).status_code == 403
    assert (
        client.post(
            "/api/stock", json={"product_id": product, "branch_id": branch, "delta": 1}
        ).status_code
        == 403
    )
    assert client.get("/api/finance").status_code == 403
    assert client.put("/api/finance/1").status_code == 403
    assert client.get("/api/export/sales").status_code == 403
    assert client.get("/api/contacts/suppliers").status_code == 403
    assert client.get("/api/dashboard").status_code == 403
    assert client.get("/api/products").status_code == 200
    assert "cost" not in client.get("/api/products").json()[0]
    assert (
        post_sale(
            client,
            json={
                "branch_id": branch,
                "payment": "Pix",
                "items": [{"product_id": product, "quantity": 1}],
            },
        ).status_code
        == 200
    )


def test_database_enforces_foreign_keys(client):
    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        with main.SessionLocal.begin() as db:
            db.add(
                main.Stock(
                    product_id=2_000_000_000, branch_id=2_000_000_000, quantity=1
                )
            )


def test_late_settlement_uses_payment_month_and_is_idempotent(client, monkeypatch):
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from models import FinanceSettlement

    branch = register(client)
    with main.SessionLocal.begin() as db:
        company = db.query(main.Company).one()
        entry = main.FinanceEntry(
            company_id=company.id,
            branch_id=branch,
            direction="saida",
            description="Despesa",
            amount_cents=10000,
            status="Pendente",
            created_at=datetime(2026, 11, 15, tzinfo=timezone.utc),
        )
        db.add(entry)
        db.flush()
        fid = entry.id
    monkeypatch.setattr(
        main,
        "business_now",
        lambda: datetime(2026, 12, 30, 12, tzinfo=ZoneInfo("America/Bahia")),
    )
    assert client.get("/api/dashboard").json()["expenses"] == 0
    assert client.put(f"/api/finance/{fid}").status_code == 200
    assert client.put(f"/api/finance/{fid}").status_code == 200
    result = client.get("/api/dashboard").json()
    assert result["expenses"] == 100
    assert result["cash"] == -100
    assert result["pending_out"] == 0
    assert client.get("/api/finance").json()[0]["paid_at"].startswith("2026-12-30")
    with main.SessionLocal() as db:
        assert db.query(FinanceSettlement).count() == 1
        assert (
            db.query(main.Activity).filter_by(action="Pagamento confirmado").count()
            == 1
        )


def test_blank_registration_huge_ids_and_invalid_origin(client):
    assert (
        client.post(
            "/api/auth/register",
            json={
                "company": "  ",
                "name": "  ",
                "email": "test@example.com",
                "password": "senha-segura-123",
            },
        ).status_code
        == 422
    )
    branch = register(client)
    huge = 10**30
    assert (
        post_sale(
            client,
            json={
                "branch_id": huge,
                "payment": "Pix",
                "items": [{"product_id": 1, "quantity": 1}],
            },
        ).status_code
        == 422
    )
    assert client.put(f"/api/products/{huge}", json={"price": 2}).status_code == 422
    assert (
        client.post("/api/auth/logout", headers={"origin": "http://["}).status_code
        == 403
    )
    assert client.get("/api/me").status_code == 200


def test_development_docs_nonce_matches_policy(client):
    import re

    response = client.get("/docs")
    nonce = re.search(r'<script nonce="([^"]+)">', response.text).group(1)
    assert f"'nonce-{nonce}'" in response.headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in response.headers["content-security-policy"]
    assert (
        "cdn.jsdelivr.net"
        not in client.get("/painel").headers["content-security-policy"]
    )
    schema = client.get("/openapi.json").json()
    params = schema["paths"]["/api/sales"]["post"]["parameters"]
    assert {p["name"].lower() for p in params} >= {"idempotency-key", "x-atrio-request"}


def test_expired_sessions_cleared_on_new_login(client):
    from datetime import datetime, timedelta, timezone

    register(client)
    with main.SessionLocal.begin() as db:
        db.query(main.WebSession).one().expires_at = datetime.now(
            timezone.utc
        ) - timedelta(days=1)
    assert client.get("/api/me").status_code == 401
    assert (
        client.post(
            "/api/auth/login",
            json={"email": "lucas@example.com", "password": "senha-segura-123"},
        ).status_code
        == 200
    )
    with main.SessionLocal() as db:
        assert db.query(main.WebSession).count() == 1
