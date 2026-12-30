"""Átrio ERP — núcleo web. Use HTTPS, PostgreSQL e validação de segurança antes de produção."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import os
import secrets
import smtplib
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email.message import EmailMessage
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, VerifyMismatchError
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi import Path as ApiPath
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import (
    create_engine,
    delete,
    desc,
    event,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from dashboard_service import metrics
from models import (
    Activity,
    Base,
    Branch,
    Company,
    Customer,
    FinanceEntry,
    FinanceSettlement,
    Inquiry,
    Product,
    Record,
    Sale,
    SaleItem,
    Stock,
    StockMove,
    Supplier,
    User,
    WebSession,
)
from schemas import (
    BasicContact,
    BranchCreate,
    CompanyUpdate,
    ContactIn,
    ContactUpdate,
    FinanceRequest,
    LoginIn,
    ProductCreate,
    ProductUpdate,
    RecordRequest,
    RegisterIn,
    SaleRequest,
    StockRequest,
)
from stock_service import change_stock
from transaction_service import claim_sale, reserve_login_attempt

ROOT = Path(__file__).resolve().parent
BUSINESS_TZ = ZoneInfo(os.getenv("BUSINESS_TIMEZONE", "America/Bahia"))
MAX_MONEY_CENTS = 2_147_483_647
DB_URL = os.getenv("DATABASE_URL", "sqlite:///" + str(ROOT / "data" / "atrio.db"))
if DB_URL.startswith("sqlite:"):
    (ROOT / "data").mkdir(parents=True, exist_ok=True)
engine = create_engine(
    DB_URL,
    connect_args={"check_same_thread": False, "timeout": 30}
    if DB_URL.startswith("sqlite:")
    else {},
    pool_pre_ping=True,
)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def enable_sqlite_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")


SessionLocal = sessionmaker(engine, expire_on_commit=False)
ph = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)


Base.metadata.create_all(engine)
app = FastAPI(
    title="Átrio ERP",
    docs_url=None,
    redoc_url=None,
)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    for path, operations in schema.get("paths", {}).items():
        if path.startswith("/api/"):
            for method, operation in operations.items():
                if method in {"post", "put", "patch", "delete"}:
                    operation.setdefault("parameters", []).append(
                        {
                            "name": "X-Atrio-Request",
                            "in": "header",
                            "required": True,
                            "schema": {"type": "string", "default": "1"},
                        }
                    )
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi

app.mount(
    "/assets",
    StaticFiles(directory=ROOT / "static" / "assets", check_dir=False),
    name="assets",
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    if request.method in {
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
    } and request.url.path.startswith("/api/"):
        # JSON requests and a non-simple header prevent cross-origin HTML forms from mutating state.
        if request.headers.get("x-atrio-request") != "1":
            return JSONResponse(
                {"detail": "Cabeçalho de segurança obrigatório"}, status_code=403
            )
        origin = request.headers.get("origin")
        if origin:
            try:
                u = urlsplit(origin)
                valid = (
                    u.scheme == request.url.scheme
                    and u.netloc == request.url.netloc
                    and not (u.path or u.query or u.fragment)
                )
            except ValueError:
                valid = False
            if not valid:
                return JSONResponse(
                    {"detail": "Origem não autorizada"}, status_code=403
                )
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'; form-action 'self'"
    )
    if request.url.path == "/docs" and hasattr(request.state, "docs_nonce"):
        nonce = request.state.docs_nonce
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'nonce-{nonce}'; "
            "style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; img-src 'self' data: https://fastapi.tiangolo.com; "
            "connect-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'self'"
        )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


if os.getenv("APP_ENV") != "production":

    @app.get("/docs", include_in_schema=False)
    def docs(request: Request):
        nonce = secrets.token_urlsafe(24)
        request.state.docs_nonce = nonce
        response = get_swagger_ui_html(
            openapi_url=app.openapi_url, title="Átrio ERP - API"
        )
        html = response.body.decode().replace("<script>", f'<script nonce="{nonce}">')
        return Response(html, media_type="text/html")


@app.get("/")
def site():
    return FileResponse(ROOT / "static" / "index.html")


@app.get("/entrar")
def signin():
    return FileResponse(ROOT / "static" / "entrar.html")


@app.get("/cadastrar")
def signup():
    return FileResponse(ROOT / "static" / "cadastrar.html")


@app.get("/painel")
def panel():
    return FileResponse(ROOT / "static" / "painel.html")


@app.get("/privacidade")
def privacy():
    return FileResponse(ROOT / "static" / "privacidade.html")


# Modelos para validar os dados antes de executar as regras de negócio.

# Limite compartilhado entre processos, persistido no banco.
LOGIN_LIMIT = 5
LOGIN_WINDOW = 15 * 60


def limit_login(request: Request):
    address = request.client.host if request.client else "unknown"
    with SessionLocal.begin() as db:
        wait = reserve_login_attempt(db, address, LOGIN_LIMIT, LOGIN_WINDOW)
    if wait is not None:
        raise HTTPException(
            429,
            "Muitas tentativas. Aguarde e tente novamente.",
            headers={"Retry-After": str(wait)},
        )


def db_session():
    with SessionLocal() as db:
        try:
            yield db
        except IntegrityError as exc:
            db.rollback()
            original = exc.orig
            if (
                getattr(original, "sqlite_errorname", "")
                in ("SQLITE_CONSTRAINT_UNIQUE", "SQLITE_CONSTRAINT_PRIMARYKEY")
                or getattr(original, "sqlstate", "") == "23505"
            ):
                raise HTTPException(
                    409, "Já existe um registro com esses dados."
                ) from exc
            raise
        except Exception:
            db.rollback()
            raise


def current(request: Request, db: Session = Depends(db_session)):
    token = request.cookies.get("atrio_session", "")
    if not token:
        raise HTTPException(401, "Faça login para continuar.")
    sess = db.scalar(
        select(WebSession).where(
            WebSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
        )
    )
    if not sess or as_utc(sess.expires_at) < datetime.now(timezone.utc):
        raise HTTPException(401, "Sua sessão expirou.")
    user = db.get(User, sess.user_id)
    if not user or not user.active or user.role not in {"owner", "admin", "employee"}:
        raise HTTPException(401, "Acesso indisponível.")
    return user


def admin(user: User):
    if user.role not in ("owner", "admin"):
        raise HTTPException(403, "Permissão insuficiente.")


def require_admin(user: User = Depends(current)):
    admin(user)
    return user


RecordId = Annotated[int, ApiPath(gt=0, le=2_147_483_647)]


def as_utc(dt: datetime) -> datetime:
    # SQLite devolve timestamps sem fuso, mas os registros são gravados em UTC.
    return (
        dt.replace(tzinfo=timezone.utc)
        if dt.tzinfo is None
        else dt.astimezone(timezone.utc)
    )


def local_date(dt: datetime) -> datetime:
    return as_utc(dt).astimezone(BUSINESS_TZ)


def business_now() -> datetime:
    return datetime.now(BUSINESS_TZ)


def stamp(dt: datetime | None):
    return as_utc(dt).isoformat() if dt else ""


def money_cents(value: Any):
    try:
        amount = Decimal(str(value)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        if not amount.is_finite() or amount < 0 or amount * 100 > MAX_MONEY_CENTS:
            raise ValueError()
        return int(amount * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise HTTPException(422, "Valor monetário inválido.")


def log(db: Session, user: User, action: str, detail: str):
    db.add(
        Activity(
            company_id=user.company_id,
            user_id=user.id,
            action=action,
            detail=detail[:255],
        )
    )


def own_branch(db, company_id, branch_id):
    b = db.scalar(
        select(Branch).where(Branch.id == branch_id, Branch.company_id == company_id)
    )
    if not b:
        raise HTTPException(404, "Filial não encontrada.")
    return b


def set_cookie(response, db, user):
    db.execute(
        delete(WebSession).where(WebSession.expires_at <= datetime.now(timezone.utc))
    )
    token = secrets.token_urlsafe(48)
    db.add(
        WebSession(
            user_id=user.id,
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )
    )
    db.commit()
    response.set_cookie(
        "atrio_session",
        token,
        max_age=7 * 86400,
        httponly=True,
        secure=os.getenv("APP_ENV") == "production",
        samesite="strict",
        path="/",
    )


@app.post("/api/auth/register")
def register(
    payload: RegisterIn, response: Response, db: Session = Depends(db_session)
):
    email = str(payload.email).lower().strip()
    if db.scalar(select(User.id).where(User.email == email)):
        raise HTTPException(409, "Este e-mail já está cadastrado.")
    company = Company(name=payload.company.strip())
    db.add(company)
    db.flush()
    user = User(
        company_id=company.id,
        name=payload.name.strip(),
        email=email,
        password_hash=ph.hash(payload.password),
        role="owner",
    )
    db.add(user)
    db.flush()
    db.add(Branch(company_id=company.id, name="Matriz", city=""))
    log(db, user, "Conta criada", "Cadastro inicial da empresa")
    set_cookie(response, db, user)
    return {"ok": True}


@app.post("/api/auth/login")
def login(
    payload: LoginIn,
    response: Response,
    request: Request,
    db: Session = Depends(db_session),
):
    limit_login(request)
    # Response indistinguishable for unknown email or wrong password.
    user = db.scalar(
        select(User).where(User.email == str(payload.email).lower().strip())
    )
    valid = False
    if user and user.active:
        try:
            valid = ph.verify(user.password_hash, payload.password)
        except (VerifyMismatchError, VerificationError):
            pass
    if not valid:
        raise HTTPException(401, "E-mail ou senha inválidos.")
    set_cookie(response, db, user)
    return {"ok": True}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response, db: Session = Depends(db_session)):
    token = request.cookies.get("atrio_session")
    if token:
        sess = db.scalar(
            select(WebSession).where(
                WebSession.token_hash == hashlib.sha256(token.encode()).hexdigest()
            )
        )
        if sess:
            db.delete(sess)
            db.commit()
    response.delete_cookie("atrio_session", path="/")
    return {"ok": True}


@app.get("/api/me")
def me(user: User = Depends(current), db: Session = Depends(db_session)):
    co = db.get(Company, user.company_id)
    branches = db.scalars(
        select(Branch).where(Branch.company_id == user.company_id).order_by(Branch.id)
    ).all()
    return {
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "role": user.role,
        },
        "company": {
            "id": co.id,
            "name": co.name,
            "tax_id": co.tax_id,
            "industry": co.industry,
        },
        "branches": [{"id": b.id, "name": b.name, "city": b.city} for b in branches],
    }


@app.put("/api/company")
def edit_company(
    data: CompanyUpdate,
    user: User = Depends(current),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    admin(user)
    co = db.get(Company, user.company_id)
    for key, max_len in [("name", 120), ("tax_id", 32), ("industry", 60)]:
        if key in data:
            val = str(data[key]).strip()[:max_len]
            if key == "name" and len(val) < 2:
                raise HTTPException(422, "Nome inválido")
            setattr(co, key, val)
    log(db, user, "Empresa atualizada", "Dados cadastrais alterados")
    db.commit()
    return {"ok": True}


@app.get("/api/branches")
def branches(user: User = Depends(current), db: Session = Depends(db_session)):
    return [
        {"id": x.id, "name": x.name, "city": x.city}
        for x in db.scalars(
            select(Branch)
            .where(Branch.company_id == user.company_id)
            .order_by(Branch.id)
        )
    ]


@app.post("/api/branches")
def create_branch(
    data: BranchCreate, user: User = Depends(current), db: Session = Depends(db_session)
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    admin(user)
    name = str(data.get("name", "")).strip()[:100]
    if len(name) < 2:
        raise HTTPException(422, "Informe o nome da filial.")
    if db.scalar(
        select(Branch.id).where(
            Branch.company_id == user.company_id, Branch.name == name
        )
    ):
        raise HTTPException(409, "Já existe uma filial com esse nome.")
    b = Branch(
        company_id=user.company_id, name=name, city=str(data.get("city", ""))[:100]
    )
    db.add(b)
    log(db, user, "Filial criada", name)
    db.commit()
    return {"id": b.id}


def product_out(p, stocks):
    return {
        "id": p.id,
        "name": p.name,
        "sku": p.sku,
        "category": p.category,
        "brand": p.brand,
        "barcode": p.barcode,
        "cost": p.cost_cents / 100,
        "price": p.price_cents / 100,
        "minimum": p.minimum,
        "active": p.active,
        "stocks": stocks,
        "quantity": sum(s["quantity"] for s in stocks),
    }


@app.get("/api/products")
def get_products(user: User = Depends(current), db: Session = Depends(db_session)):
    products = db.scalars(
        select(Product)
        .where(Product.company_id == user.company_id)
        .order_by(Product.name)
    ).all()
    ids = [p.id for p in products]
    stocks = defaultdict(list)
    if ids:
        for s in db.scalars(select(Stock).where(Stock.product_id.in_(ids))):
            stocks[s.product_id].append(
                {"branch_id": s.branch_id, "quantity": s.quantity}
            )
    result = [product_out(p, stocks[p.id]) for p in products]
    if user.role == "employee":
        for row in result:
            row.pop("cost", None)
    return result


@app.post("/api/products")
def add_product(
    data: ProductCreate,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    name = str(data.get("name", "")).strip()[:160]
    sku = str(data.get("sku", "")).strip().upper()[:60]
    if len(name) < 2 or not sku:
        raise HTTPException(422, "Nome e SKU são obrigatórios.")
    if db.scalar(
        select(Product.id).where(
            Product.company_id == user.company_id, Product.sku == sku
        )
    ):
        raise HTTPException(409, "Este SKU já existe.")
    minimum = int(data.get("minimum", 0))
    if minimum < 0:
        raise HTTPException(422, "Mínimo inválido")
    p = Product(
        company_id=user.company_id,
        name=name,
        sku=sku,
        category=str(data.get("category", "Geral"))[:80],
        brand=str(data.get("brand", ""))[:80],
        barcode=str(data.get("barcode", ""))[:80],
        cost_cents=money_cents(data.get("cost", 0)),
        price_cents=money_cents(data.get("price", 0)),
        minimum=minimum,
    )
    # Estoque inicial opcional, vinculado à filial selecionada.
    try:
        initial = int(data.get("initial_quantity", 0) or 0)
    except (ValueError, TypeError):
        raise HTTPException(422, "Estoque inicial deve ser um número inteiro.")
    if initial < 0 or initial > 1000000:
        raise HTTPException(422, "Estoque inicial deve estar entre 0 e 1.000.000.")
    branch_id = data.get("branch_id")
    if initial and not branch_id:
        raise HTTPException(422, "Selecione uma unidade para o estoque inicial.")
    if branch_id:
        own_branch(db, user.company_id, int(branch_id))
    db.add(p)
    db.flush()
    if initial:
        db.add(Stock(product_id=p.id, branch_id=int(branch_id), quantity=initial))
        db.add(
            StockMove(
                company_id=user.company_id,
                branch_id=int(branch_id),
                product_id=p.id,
                delta=initial,
                reason="Estoque inicial",
                note="Saldo informado no cadastro do produto",
            )
        )
    log(db, user, "Produto cadastrado", f"{sku} · {name}")
    db.commit()
    return {"id": p.id}


@app.put("/api/products/{pid}")
def update_product(
    pid: RecordId,
    data: ProductUpdate,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    p = db.scalar(
        select(Product).where(Product.id == pid, Product.company_id == user.company_id)
    )
    if not p:
        raise HTTPException(404, "Produto não encontrado.")
    for key, n in [("name", 160), ("category", 80), ("brand", 80), ("barcode", 80)]:
        if key in data:
            value = str(data[key]).strip()[:n]
            if key == "name" and len(value) < 2:
                raise HTTPException(422, "Nome inválido.")
            setattr(p, key, value)
    for key in ("cost", "price"):
        if key in data:
            setattr(p, key + "_cents", money_cents(data[key]))
    if "minimum" in data:
        p.minimum = max(0, int(data["minimum"]))
    if "active" in data:
        p.active = bool(data["active"])
    log(db, user, "Produto atualizado", p.sku)
    db.commit()
    return {"ok": True}


@app.post("/api/stock")
def move_stock(
    data: StockRequest,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    pid = int(data.get("product_id", 0))
    bid = int(data.get("branch_id", 0))
    delta = int(data.get("delta", 0))
    if delta == 0 or abs(delta) > 1000000:
        raise HTTPException(422, "Quantidade inválida.")
    p = db.scalar(
        select(Product).where(
            Product.id == pid,
            Product.company_id == user.company_id,
            Product.active.is_(True),
        )
    )
    if not p:
        raise HTTPException(404, "Produto não encontrado")
    own_branch(db, user.company_id, bid)
    quantity = change_stock(db, pid, bid, delta)
    if quantity is None:
        raise HTTPException(
            409,
            "Saldo insuficiente para esta saída."
            if delta < 0
            else "Limite de estoque excedido.",
        )
    db.add(
        StockMove(
            company_id=user.company_id,
            branch_id=bid,
            product_id=pid,
            delta=delta,
            reason="Ajuste manual",
            note=str(data.get("note", ""))[:255],
        )
    )
    log(db, user, "Estoque movimentado", f"{p.sku} · {delta:+d} unidades")
    db.commit()
    return {"quantity": quantity}


@app.get("/api/contacts/{typ}")
def list_contacts(
    typ: str, user: User = Depends(current), db: Session = Depends(db_session)
):
    if typ == "suppliers":
        admin(user)
    if typ not in ("customers", "suppliers"):
        raise HTTPException(404)
    cls = Customer if typ == "customers" else Supplier
    rows = db.scalars(
        select(cls).where(cls.company_id == user.company_id).order_by(cls.name)
    ).all()
    return [
        {
            "id": x.id,
            "name": x.name,
            "tax_id": x.tax_id,
            "email": x.email,
            "phone": x.phone,
            "kind": getattr(x, "kind", ""),
            "category": getattr(x, "category", ""),
            "status": getattr(x, "status", "Ativo"),
        }
        for x in rows
    ]


@app.post("/api/contacts/{typ}")
def add_contact(
    typ: str,
    data: BasicContact,
    user: User = Depends(current),
    db: Session = Depends(db_session),
):
    if typ == "suppliers":
        admin(user)
    if typ not in ("customers", "suppliers"):
        raise HTTPException(404)
    if typ == "customers":
        obj = Customer(
            company_id=user.company_id,
            name=data.name.strip(),
            tax_id=data.tax_id,
            email=data.email,
            phone=data.phone,
            kind=data.kind,
        )
    else:
        obj = Supplier(
            company_id=user.company_id,
            name=data.name.strip(),
            tax_id=data.tax_id,
            email=data.email,
            phone=data.phone,
            category=data.category,
        )
    db.add(obj)
    db.flush()
    log(db, user, "Cadastro criado", data.name)
    db.commit()
    return {"id": obj.id}


@app.put("/api/contacts/{typ}/{rid}")
def edit_contact(
    typ: str,
    rid: RecordId,
    data: ContactUpdate,
    user: User = Depends(current),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    if typ == "suppliers":
        admin(user)
    if typ not in ("customers", "suppliers"):
        raise HTTPException(404)
    cls = Customer if typ == "customers" else Supplier
    obj = db.scalar(select(cls).where(cls.id == rid, cls.company_id == user.company_id))
    if not obj:
        raise HTTPException(404)
    for key, cap in [
        ("name", 160),
        ("tax_id", 32),
        ("email", 250),
        ("phone", 40),
        ("kind", 20),
        ("category", 80),
        ("status", 20),
    ]:
        if key in data and hasattr(obj, key):
            setattr(obj, key, str(data[key])[:cap])
    log(db, user, "Cadastro atualizado", obj.name)
    db.commit()
    return {"ok": True}


@app.get("/api/sales")
def sales(user: User = Depends(current), db: Session = Depends(db_session)):
    return sale_rows(db, user, 300)


def sale_rows(db, user, limit=None):
    query = (
        select(Sale).where(Sale.company_id == user.company_id).order_by(desc(Sale.id))
    )
    rows = db.scalars(query.limit(limit) if limit is not None else query)
    result = [
        {
            "id": x.id,
            "branch_id": x.branch_id,
            "customer_id": x.customer_id,
            "payment": x.payment,
            "total": x.total_cents / 100,
            "cost": x.cost_cents / 100,
            "status": x.status,
            "created_at": stamp(x.created_at),
        }
        for x in rows
    ]
    if user.role == "employee":
        for row in result:
            row.pop("cost", None)
    return result


@app.post("/api/sales")
def create_sale(
    data: SaleRequest,
    idempotency_key: Annotated[
        str, Header(min_length=16, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    ],
    user: User = Depends(current),
    db: Session = Depends(db_session),
):
    own_branch(db, user.company_id, data.branch_id)
    if data.customer_id is not None and not db.scalar(
        select(Customer.id).where(
            Customer.id == data.customer_id, Customer.company_id == user.company_id
        )
    ):
        raise HTTPException(404, "Cliente não encontrado.")
    if data.payment not in ("Pix", "Dinheiro", "Cartão", "Boleto", "Outro"):
        raise HTTPException(422, "Meio de pagamento não aceito.")
    quantities = defaultdict(int)
    for item in data.items:
        try:
            pid = item.product_id
            qty = item.quantity
        except (KeyError, ValueError, TypeError):
            raise HTTPException(422, "Item inválido.")
        if qty <= 0 or qty > 100000:
            raise HTTPException(422, "Quantidade inválida.")
        quantities[pid] += qty
        if quantities[pid] > 100000:
            raise HTTPException(422, "Quantidade total por produto excede 100.000.")
    canonical = json.dumps(
        {
            "branch": data.branch_id,
            "customer": data.customer_id,
            "payment": data.payment,
            "items": sorted(quantities.items()),
        },
        sort_keys=True,
    )
    fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
    claimed, reservation = claim_sale(db, user.company_id, idempotency_key, fingerprint)
    if not claimed:
        if reservation.request_hash != fingerprint:
            raise HTTPException(409, "Chave de venda já utilizada com outros dados.")
        previous = db.get(Sale, reservation.sale_id)
        if previous is None:
            raise HTTPException(409, "Venda ainda indisponível. Tente novamente.")
        return {"id": previous.id, "total": previous.total_cents / 100}
    prices = []
    total = cost = 0
    for pid, qty in sorted(quantities.items()):
        p = db.scalar(
            select(Product).where(
                Product.id == pid,
                Product.company_id == user.company_id,
                Product.active.is_(True),
            )
        )
        if not p:
            raise HTTPException(404, f"Produto {pid} indisponível.")
        if change_stock(db, pid, data.branch_id, -qty) is None:
            raise HTTPException(409, f"Estoque insuficiente: {p.name}.")
        prices.append((p, qty))
        total += p.price_cents * qty
        cost += p.cost_cents * qty
        if max(total, cost) > MAX_MONEY_CENTS:
            raise HTTPException(
                422, "Total ou custo da venda excede o limite monetário."
            )
    sale = Sale(
        company_id=user.company_id,
        branch_id=data.branch_id,
        customer_id=data.customer_id,
        payment=data.payment,
        total_cents=total,
        cost_cents=cost,
    )
    db.add(sale)
    db.flush()
    reservation.sale_id = sale.id
    for p, qty in prices:
        db.add(
            SaleItem(
                sale_id=sale.id,
                product_id=p.id,
                title=p.name,
                quantity=qty,
                price_cents=p.price_cents,
                cost_cents=p.cost_cents,
            )
        )
        db.add(
            StockMove(
                company_id=user.company_id,
                branch_id=data.branch_id,
                product_id=p.id,
                delta=-qty,
                reason="Venda",
                note=f"Pedido #{sale.id}",
            )
        )
    status = "Pendente" if data.payment == "Boleto" else "Pago"
    db.add(
        FinanceEntry(
            company_id=user.company_id,
            branch_id=data.branch_id,
            direction="entrada",
            description=f"Venda #{sale.id}",
            category="Vendas",
            amount_cents=total,
            status=status,
            origin="venda",
        )
    )
    log(db, user, "Venda registrada", f"Pedido #{sale.id} · R$ {total / 100:.2f}")
    db.commit()
    return {"id": sale.id, "total": total / 100}


@app.get("/api/finance")
def finance(user: User = Depends(require_admin), db: Session = Depends(db_session)):
    return finance_rows(db, user, 500)


def finance_rows(db, user, limit=None):
    query = (
        select(FinanceEntry, FinanceSettlement.paid_at)
        .outerjoin(FinanceSettlement, FinanceSettlement.entry_id == FinanceEntry.id)
        .where(FinanceEntry.company_id == user.company_id)
        .order_by(desc(FinanceEntry.id))
    )
    rows = db.execute(query.limit(limit) if limit is not None else query)
    return [
        {
            "id": x.id,
            "branch_id": x.branch_id,
            "direction": x.direction,
            "description": x.description,
            "category": x.category,
            "amount": x.amount_cents / 100,
            "status": x.status,
            "due_date": x.due_date,
            "origin": x.origin,
            "created_at": stamp(x.created_at),
            "paid_at": stamp(paid_at or x.created_at) if x.status == "Pago" else "",
        }
        for x, paid_at in rows
    ]


@app.post("/api/finance")
def add_finance(
    data: FinanceRequest,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    direction = str(data.get("direction", ""))
    if direction not in ("entrada", "saida"):
        raise HTTPException(422, "Tipo inválido")
    status = str(data.get("status", "Pago"))
    if status not in ("Pago", "Pendente"):
        raise HTTPException(422, "Situação inválida")
    amount = money_cents(data.get("amount", 0))
    description = str(data.get("description", "")).strip()[:180]
    if amount <= 0 or len(description) < 2:
        raise HTTPException(422, "Descrição e valor são obrigatórios.")
    bid = int(data.get("branch_id", 0))
    own_branch(db, user.company_id, bid)
    entry = FinanceEntry(
        company_id=user.company_id,
        branch_id=bid,
        direction=direction,
        description=description,
        category=str(data.get("category", "Geral"))[:80],
        amount_cents=amount,
        status=status,
        due_date=str(data.get("due_date", ""))[:10],
    )
    db.add(entry)
    log(db, user, "Lançamento financeiro", description)
    db.commit()
    return {"id": entry.id}


@app.put("/api/finance/{fid}")
def settle(
    fid: RecordId,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    obj = db.scalar(
        select(FinanceEntry).where(
            FinanceEntry.id == fid, FinanceEntry.company_id == user.company_id
        )
    )
    if not obj:
        raise HTTPException(404)
    changed = db.execute(
        update(FinanceEntry)
        .where(
            FinanceEntry.id == fid,
            FinanceEntry.company_id == user.company_id,
            FinanceEntry.status == "Pendente",
        )
        .values(status="Pago")
        .returning(FinanceEntry.id)
    ).scalar_one_or_none()
    if changed is not None:
        db.add(FinanceSettlement(entry_id=fid, paid_at=as_utc(business_now())))
        log(db, user, "Pagamento confirmado", obj.description)
    db.commit()
    return {"ok": True}


ALLOWED_KINDS = {
    "employees",
    "services",
    "contracts",
    "banks",
    "fiscal",
    "purchases",
    "notifications",
    "support",
}
KIND_ALLOWED_FIELDS = {
    "employees": {"name", "role", "department", "branch", "email", "phone", "status"},
    "services": {"title", "customer", "owner", "deadline", "value", "status", "notes"},
    "contracts": {"title", "party", "start", "deadline", "value", "status", "notes"},
    "banks": {"name", "agency", "account", "opening_balance", "type"},
    "fiscal": {"number", "type", "issuer", "issue_date", "value", "status", "notes"},
    "purchases": {"title", "supplier", "deadline", "value", "status", "notes"},
    "notifications": {"title", "severity", "status", "notes"},
    "support": {"subject", "message", "status"},
}


@app.get("/api/records/{kind}")
def records(
    kind: str, user: User = Depends(require_admin), db: Session = Depends(db_session)
):
    if kind not in ALLOWED_KINDS:
        raise HTTPException(404)
    rows = db.scalars(
        select(Record)
        .where(Record.company_id == user.company_id, Record.kind == kind)
        .order_by(desc(Record.id))
        .limit(400)
    ).all()
    return [
        {"id": r.id, **json.loads(r.payload), "created_at": stamp(r.created_at)}
        for r in rows
    ]


@app.post("/api/records/{kind}")
def create_record(
    kind: str,
    data: RecordRequest,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    if kind not in ALLOWED_KINDS:
        raise HTTPException(404)
    if kind == "fiscal":
        # Registry only. No issuance, tax calculation, signature or SEFAZ integration.
        data["status"] = "Registrada"
    safe = {
        k: str(v).strip()[:450]
        for k, v in data.items()
        if k in KIND_ALLOWED_FIELDS[kind] and isinstance(v, (str, int, float))
    }
    if not safe or not any(v for v in safe.values()):
        raise HTTPException(422, "Preencha os campos solicitados.")
    rec = Record(
        company_id=user.company_id,
        kind=kind,
        payload=json.dumps(safe, ensure_ascii=False),
    )
    db.add(rec)
    log(db, user, "Registro criado", f"{kind} · {next(iter(safe.values()))[:90]}")
    db.commit()
    return {"id": rec.id}


@app.put("/api/records/{kind}/{rid}")
def edit_record(
    kind: str,
    rid: RecordId,
    data: RecordRequest,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    data = data.model_dump(exclude_unset=True, exclude_none=True)
    if kind not in ALLOWED_KINDS:
        raise HTTPException(404)
    rec = db.scalar(
        select(Record).where(
            Record.id == rid, Record.company_id == user.company_id, Record.kind == kind
        )
    )
    if not rec:
        raise HTTPException(404)
    old = json.loads(rec.payload)
    for k, v in data.items():
        if k in KIND_ALLOWED_FIELDS[kind] and (k != "status" or kind != "fiscal"):
            old[k] = str(v)[:450]
    rec.payload = json.dumps(old, ensure_ascii=False)
    log(db, user, "Registro atualizado", kind + ": " + str(rid))
    db.commit()
    return {"ok": True}


@app.get("/api/dashboard")
def dashboard(user: User = Depends(require_admin), db: Session = Depends(db_session)):
    result = metrics(db, user.company_id, business_now())
    result["activities"] = [
        {"action": a.action, "detail": a.detail, "created_at": stamp(a.created_at)}
        for a in db.scalars(
            select(Activity)
            .where(Activity.company_id == user.company_id)
            .order_by(desc(Activity.id))
            .limit(8)
        )
    ]
    return result


@app.get("/api/activities")
def activities(user: User = Depends(require_admin), db: Session = Depends(db_session)):
    return [
        {
            "id": a.id,
            "action": a.action,
            "detail": a.detail,
            "created_at": stamp(a.created_at),
        }
        for a in db.scalars(
            select(Activity)
            .where(Activity.company_id == user.company_id)
            .order_by(desc(Activity.id))
            .limit(80)
        )
    ]


@app.post("/api/contact")
def contact(data: ContactIn, db: Session = Depends(db_session)):
    if data.website:
        return {"ok": True}
    db.add(
        Inquiry(
            name=data.name.strip(), email=str(data.email), message=data.message.strip()
        )
    )
    db.commit()
    if os.getenv("SMTP_HOST") and os.getenv("CONTACT_NOTIFY_EMAIL"):
        try:
            msg = EmailMessage()
            msg["Subject"] = "Átrio | Novo contato comercial"
            msg["From"] = os.getenv(
                "SMTP_FROM", os.getenv("SMTP_USER", "contato@exemplo.invalid")
            )
            msg["To"] = os.getenv("CONTACT_NOTIFY_EMAIL")
            msg["Reply-To"] = str(data.email)
            msg.set_content(
                f"Nome: {data.name}\nE-mail: {data.email}\n\n{data.message}"
            )
            port = int(os.getenv("SMTP_PORT", "587"))
            with smtplib.SMTP(os.getenv("SMTP_HOST"), port, timeout=8) as server:
                server.starttls()
                if os.getenv("SMTP_USER"):
                    server.login(os.getenv("SMTP_USER"), os.getenv("SMTP_PASSWORD", ""))
                server.send_message(msg)
        except Exception:
            logging.exception(
                "Falha ao enviar notificação de contato; o registro foi preservado."
            )
    return {
        "ok": True,
        "message": "Mensagem recebida e registrada. A equipe responsável poderá consultar seu contato.",
    }


@app.get("/api/export/{kind}")
def export_csv(
    kind: str, user: User = Depends(require_admin), db: Session = Depends(db_session)
):
    if kind not in ("products", "customers", "suppliers", "sales", "finance"):
        raise HTTPException(404)
    data = {
        "products": get_products,
        "customers": lambda **kw: list_contacts("customers", **kw),
        "suppliers": lambda **kw: list_contacts("suppliers", **kw),
        "sales": lambda **kw: sale_rows(kw["db"], kw["user"]),
        "finance": lambda **kw: finance_rows(kw["db"], kw["user"]),
    }[kind](user=user, db=db)
    if kind == "products":
        for row in data:
            row.pop("stocks", None)
    columns = list(data[0]) if data else ["Sem registros"]
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";")
    writer.writerow(columns)
    for row in data:

        def safe(v):
            s = str(v)
            return (
                "'" + s
                if isinstance(v, str)
                and (
                    s.lstrip().startswith(("=", "+", "-", "@"))
                    or s.startswith(("\t", "\r", "\n"))
                )
                else s
            )

        writer.writerow([safe(row.get(c, "")) for c in columns])
    return Response(
        "\ufeff" + out.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="atrio-{kind}.csv"'},
    )


@app.get("/api/health")
def health():
    return {"status": "ok"}
