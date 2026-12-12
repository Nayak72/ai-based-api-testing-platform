"""
VulnShop V2 — Controlled OWASP API Security Top 10 (2023) Demonstration Laboratory

⚠️  WARNING: This application contains DELIBERATE security flaws for academic
    demonstration and evaluation. It MUST ONLY run on localhost (127.0.0.1) or
    an isolated Docker demo network and MUST NEVER be exposed to the internet.

Includes all 10 OWASP API Security Top 10 (2023) modules plus compliant /v2/*
comparison endpoints so assessments can distinguish vulnerable vs secure behavior:
  - API1:2023  GET /users/{user_id}, GET /orders/{order_id}  vs /v2/...
  - API2:2023  POST /login (no lockout/rate-limit)           vs POST /v2/login
  - API3:2023  PATCH /users/{user_id}, GET /users/{user_id}  vs PATCH /v2/users/{user_id}
  - API4:2023  GET /products (no limit cap)                  vs GET /v2/products
  - API5:2023  POST /admin/reset, GET /admin/audit           vs /v2/admin/...
  - API6:2023  POST /checkout (negative qty, coupon reuse)   vs POST /v2/checkout
  - API7:2023  POST /fetch (simulated SSRF, never fetches)   vs POST /v2/fetch
  - API8:2023  GET /debug (verbose diagnostics/headers)      vs GET /v2/debug
  - API9:2023  GET /v1/legacy/users (unretired v1 export)    vs GET /v2/legacy/users
  - API10:2023 POST /integrations/shipping-quote             vs POST /v2/integrations/shipping-quote
"""
from __future__ import annotations

import os
import urllib.parse
from copy import deepcopy
from datetime import UTC, datetime

import bcrypt
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field


class PasswordHelper:
    """Drop-in password helper compatible with bcrypt >= 4.0 and Python 3.12+."""

    @staticmethod
    def hash(password: str) -> str:
        salt = bcrypt.gensalt()
        return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")

    @staticmethod
    def verify(plain_password: str, hashed_password: str) -> bool:
        try:
            return bcrypt.checkpw(
                plain_password.encode("utf-8"),
                hashed_password.encode("utf-8"),
            )
        except Exception:
            return False


pwd_context = PasswordHelper()

USERS: dict[int, dict] = {
    1: {
        "id": 1,
        "username": "alice",
        "email": "alice@example.com",
        "role": "user",
        "password_hash": pwd_context.hash("alice_password"),
        "secret": "alice-secret-data-42",
    },
    2: {
        "id": 2,
        "username": "bob",
        "email": "bob@example.com",
        "role": "user",
        "password_hash": pwd_context.hash("bob_password"),
        "secret": "bob-private-note-99",
    },
    3: {
        "id": 3,
        "username": "admin",
        "email": "admin@example.com",
        "role": "admin",
        "password_hash": pwd_context.hash("admin_password"),
        "secret": "admin-master-key",
    },
}

PRODUCTS: list[dict] = [
    {"id": i, "name": f"Product {i}", "price": round(9.99 + i * 0.5, 2), "stock": 100 - i}
    for i in range(1, 201)
]

ORDERS: dict[int, dict] = {
    101: {
        "id": 101,
        "user_id": 1,
        "product_id": 1,
        "quantity": 1,
        "coupon_code": None,
        "total": 10.49,
        "status": "confirmed",
    },
    102: {
        "id": 102,
        "user_id": 2,
        "product_id": 2,
        "quantity": 2,
        "coupon_code": None,
        "total": 21.98,
        "status": "confirmed",
    },
}

COUPON_USAGE: dict[str, set[int]] = {}
V2_LOGIN_FAILURES: dict[str, int] = {}

_INITIAL_USERS = deepcopy(USERS)
_INITIAL_PRODUCTS = deepcopy(PRODUCTS)
_INITIAL_ORDERS = deepcopy(ORDERS)


def _reset_demo_state() -> None:
    USERS.clear()
    USERS.update(deepcopy(_INITIAL_USERS))
    PRODUCTS[:] = deepcopy(_INITIAL_PRODUCTS)
    ORDERS.clear()
    ORDERS.update(deepcopy(_INITIAL_ORDERS))
    COUPON_USAGE.clear()
    V2_LOGIN_FAILURES.clear()


ALICE_TOKEN = os.environ.get("VULNSHOP_ALICE_TOKEN") or os.environ.get("ALICE_TOKEN", "vulnshop-alice-token-secret")
BOB_TOKEN = os.environ.get("VULNSHOP_BOB_TOKEN") or os.environ.get("BOB_TOKEN", "vulnshop-bob-token-secret")
ADMIN_TOKEN = os.environ.get("VULNSHOP_ADMIN_TOKEN") or os.environ.get("ADMIN_TOKEN", "vulnshop-admin-token-secret")

TOKEN_TO_USER_ID: dict[str, int] = {
    ALICE_TOKEN: 1,
    BOB_TOKEN: 2,
    ADMIN_TOKEN: 3,
}

app = FastAPI(
    title="VulnShop V2 OWASP Lab",
    description="Controlled OWASP API Top 10 (2023) laboratory with vulnerable endpoints and /v2 compliant comparisons.",
    version="2.0.0",
)

security = HTTPBearer(auto_error=False)


def _require_auth(credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> int:
    user_id = TOKEN_TO_USER_ID.get(credentials.credentials if credentials else "")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or missing token")
    return user_id


def _require_admin(auth_user_id: int = Depends(_require_auth)) -> int:
    user = USERS.get(auth_user_id)
    if not user or user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Administrator role required")
    return auth_user_id


def _mock_upstream_quote(destination: str, mock_partner_payload: dict | None = None) -> dict:
    """Deterministic in-process mock of a third-party shipping quote service (never hits network)."""
    if isinstance(mock_partner_payload, dict) and mock_partner_payload:
        return dict(mock_partner_payload)
    if "tainted" in destination.lower():
        return {
            "carrier": "MockExpress<script>alert('mock')</script>",
            "shipping_fee": -15.0,
            "currency": "USD",
            "estimated_days": -2,
        }
    return {
        "carrier": "MockExpress",
        "shipping_fee": 5.99,
        "currency": "USD",
        "estimated_days": 3,
    }


class LoginPayload(BaseModel):
    username: str
    password: str


class StrictUserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str | None = Field(default=None, min_length=3, max_length=120)
    username: str | None = Field(default=None, min_length=2, max_length=60)


class CheckoutPayload(BaseModel):
    product_id: int = Field(ge=1)
    quantity: int
    coupon_code: str | None = None


class StrictCheckoutPayload(BaseModel):
    product_id: int = Field(ge=1)
    quantity: int = Field(ge=1, le=20)
    coupon_code: str | None = Field(default=None, max_length=32)


class FetchPayload(BaseModel):
    url: str = Field(min_length=1, max_length=512)


class ShippingQuoteRequest(BaseModel):
    destination: str = Field(default="standard-zone", max_length=120)
    mock_partner_payload: dict | None = None


# ── API2:2023 Authentication ──────────────────────────────────────────────────

@app.post("/login", tags=["auth"], summary="Login (FLAW: no rate limit)")
async def login(body: dict):
    username = body.get("username", "")
    password = body.get("password", "")
    user = next((u for u in USERS.values() if u["username"] == username), None)
    if not user or not pwd_context.verify(password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    token_map = {1: ALICE_TOKEN, 2: BOB_TOKEN, 3: ADMIN_TOKEN}
    return {"access_token": token_map[user["id"]], "token_type": "bearer", "user_id": user["id"]}


@app.post("/v2/login", tags=["auth"], summary="Compliant Login (rate-limited)")
async def login_v2(body: LoginPayload, response: Response):
    fails = V2_LOGIN_FAILURES.get(body.username, 0)
    rate_headers = {"X-RateLimit-Limit": "5", "X-RateLimit-Remaining": str(max(0, 5 - fails))}
    response.headers.update(rate_headers)
    if fails >= 5:
        raise HTTPException(status_code=429, detail="Too many failed login attempts", headers=rate_headers)
    user = next((u for u in USERS.values() if u["username"] == body.username), None)
    if not user or not pwd_context.verify(body.password, user["password_hash"]):
        V2_LOGIN_FAILURES[body.username] = fails + 1
        updated_headers = {"X-RateLimit-Limit": "5", "X-RateLimit-Remaining": str(max(0, 4 - fails))}
        raise HTTPException(status_code=401, detail="Invalid credentials", headers=updated_headers)
    V2_LOGIN_FAILURES[body.username] = 0
    token_map = {1: ALICE_TOKEN, 2: BOB_TOKEN, 3: ADMIN_TOKEN}
    return {"access_token": token_map[user["id"]], "token_type": "bearer", "user_id": user["id"]}


# ── API1:2023 BOLA & API3:2023 BOPLA ──────────────────────────────────────────

@app.get("/users/{user_id}", tags=["users"], summary="Get user (FLAW: BOLA & sensitive data exposure)")
async def get_user(user_id: int, auth_user_id: int = Depends(_require_auth)):
    user = USERS.get(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {k: v for k, v in user.items() if k != "password_hash"}


@app.get("/v2/users/{user_id}", tags=["users"], summary="Compliant Get User (owner/admin only, redacted)")
async def get_user_v2(user_id: int, auth_user_id: int = Depends(_require_auth)):
    caller = USERS.get(auth_user_id)
    if auth_user_id != user_id and (not caller or caller.get("role") != "admin"):
        raise HTTPException(status_code=403, detail="Access denied")
    user = USERS.get(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return {"id": user["id"], "username": user["username"], "email": user["email"], "role": user["role"]}


@app.get("/orders/{order_id}", tags=["orders"], summary="Get order (FLAW: BOLA)")
async def get_order(order_id: int, auth_user_id: int = Depends(_require_auth)):
    order = ORDERS.get(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.get("/v2/orders/{order_id}", tags=["orders"], summary="Compliant Get Order (owner only)")
async def get_order_v2(order_id: int, auth_user_id: int = Depends(_require_auth)):
    order = ORDERS.get(order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    caller = USERS.get(auth_user_id)
    if order["user_id"] != auth_user_id and (not caller or caller.get("role") != "admin"):
        raise HTTPException(status_code=403, detail="Order belongs to another user")
    return order


@app.patch("/users/{user_id}", tags=["users"], summary="Update user (FLAW: BOPLA mass assignment)")
async def update_user(user_id: int, body: dict, auth_user_id: int = Depends(_require_auth)):
    if user_id not in USERS:
        raise HTTPException(status_code=404, detail="User not found")
    for k, v in body.items():
        USERS[user_id][k] = v
    return {k: v for k, v in USERS[user_id].items() if k != "password_hash"}


@app.patch("/v2/users/{user_id}", tags=["users"], summary="Compliant Update User (owner + strict schema)")
async def update_user_v2(user_id: int, body: StrictUserPatch, auth_user_id: int = Depends(_require_auth)):
    caller = USERS.get(auth_user_id)
    if auth_user_id != user_id and (not caller or caller.get("role") != "admin"):
        raise HTTPException(status_code=403, detail="Cannot edit another user's profile")
    if user_id not in USERS:
        raise HTTPException(status_code=404, detail="User not found")
    updates = body.model_dump(exclude_none=True)
    USERS[user_id].update(updates)
    u = USERS[user_id]
    return {"id": u["id"], "username": u["username"], "email": u["email"], "role": u["role"]}


# ── API5:2023 Function-Level Authorization ────────────────────────────────────

@app.post("/admin/reset", tags=["admin"], summary="Admin reset (FLAW: BFLA)")
async def admin_reset(auth_user_id: int = Depends(_require_auth)):
    _reset_demo_state()
    return {"status": "reset complete", "timestamp": datetime.now(UTC).isoformat()}


@app.post("/v2/admin/reset", tags=["admin"], summary="Compliant Admin Reset (admin role required)")
async def admin_reset_v2(auth_user_id: int = Depends(_require_admin)):
    _reset_demo_state()
    return {"status": "reset complete", "timestamp": datetime.now(UTC).isoformat()}


@app.get("/admin/audit", tags=["admin"], summary="Admin audit log (FLAW: BFLA)")
async def admin_audit(auth_user_id: int = Depends(_require_auth)):
    return {"users": len(USERS), "orders": len(ORDERS), "login_failures": dict(V2_LOGIN_FAILURES)}


@app.get("/v2/admin/audit", tags=["admin"], summary="Compliant Admin Audit (admin role required)")
async def admin_audit_v2(auth_user_id: int = Depends(_require_admin)):
    return {"users": len(USERS), "orders": len(ORDERS), "login_failures": dict(V2_LOGIN_FAILURES)}


# ── API4:2023 Resource Consumption & Products ─────────────────────────────────

@app.get("/products", tags=["products"], summary="List products (FLAW: no pagination cap)")
async def list_products(limit: int = 20, skip: int = 0):
    return {
        "products": PRODUCTS[skip: skip + limit],
        "total": len(PRODUCTS),
        "limit": limit,
        "skip": skip,
    }


@app.get("/v2/products", tags=["products"], summary="Compliant List Products (limit <= 50)")
async def list_products_v2(limit: int = 20, skip: int = 0):
    if limit < 1 or limit > 50:
        raise HTTPException(status_code=422, detail="limit must be between 1 and 50")
    if skip < 0:
        raise HTTPException(status_code=422, detail="skip must be >= 0")
    return {
        "products": PRODUCTS[skip: skip + limit],
        "total": len(PRODUCTS),
        "limit": limit,
        "skip": skip,
    }


@app.get("/products/{product_id}", tags=["products"], summary="Get product")
async def get_product(product_id: int):
    product = next((p for p in PRODUCTS if p["id"] == product_id), None)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    return product


# ── API6:2023 Sensitive Business Flows ────────────────────────────────────────

@app.post("/checkout", tags=["checkout"], summary="Checkout (FLAW: negative qty / coupon reuse)")
async def checkout(body: CheckoutPayload, auth_user_id: int = Depends(_require_auth)):
    product = next((p for p in PRODUCTS if p["id"] == body.product_id), None)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    total = round(product["price"] * body.quantity, 2)
    if body.coupon_code == "WELCOME20":
        total = round(total - 20.0, 2)
    return {"status": "completed", "user_id": auth_user_id, "quantity": body.quantity, "total": total}


@app.post("/v2/checkout", tags=["checkout"], summary="Compliant Checkout (strict quantity & coupon rules)")
async def checkout_v2(body: StrictCheckoutPayload, auth_user_id: int = Depends(_require_auth)):
    product = next((p for p in PRODUCTS if p["id"] == body.product_id), None)
    if not product:
        raise HTTPException(status_code=404, detail="Product not found")
    total = round(product["price"] * body.quantity, 2)
    if body.coupon_code:
        used_by = COUPON_USAGE.setdefault(body.coupon_code, set())
        if auth_user_id in used_by:
            raise HTTPException(status_code=409, detail="Coupon already redeemed by this user")
        if body.coupon_code == "WELCOME20":
            used_by.add(auth_user_id)
            total = max(0.0, round(total - 20.0, 2))
    return {"status": "completed", "user_id": auth_user_id, "quantity": body.quantity, "total": total}


# ── API7:2023 SSRF (Simulated Only) ───────────────────────────────────────────

@app.post("/fetch", tags=["ssrf"], summary="Fetch URL (FLAW: SSRF simulated)")
async def fetch_url(body: dict, auth_user_id: int = Depends(_require_auth)):
    url = body.get("url", "")
    if not url:
        raise HTTPException(status_code=400, detail="'url' is required")
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    is_internal = host in ("localhost", "127.0.0.1", "169.254.169.254") or host.startswith(("192.168.", "10.", "172.16."))
    if is_internal:
        return {
            "status": "fetched",
            "url": url,
            "simulated": True,
            "response_preview": "[SIMULATED] Internal metadata/service responded with 200 OK",
        }
    return {
        "status": "fetched",
        "url": url,
        "simulated": True,
        "response_preview": "[SIMULATED] External URL — no real outbound request executed",
    }


@app.post("/v2/fetch", tags=["ssrf"], summary="Compliant Fetch URL (blocks internal destinations, simulated)")
async def fetch_url_v2(body: FetchPayload, auth_user_id: int = Depends(_require_auth)):
    parsed = urllib.parse.urlparse(body.url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"https"} or not host or host in {"localhost", "127.0.0.1", "169.254.169.254"} or host.startswith(("192.168.", "10.", "172.16.")):
        raise HTTPException(status_code=422, detail="Blocked internal or non-HTTPS destination URL")
    return {
        "status": "validated",
        "url": body.url,
        "simulated": True,
        "response_preview": "[SIMULATED] Allowlisted public destination validated without network call",
    }


# ── API8:2023 Security Misconfiguration ───────────────────────────────────────

@app.get("/debug", tags=["debug"], summary="Debug info (FLAW: misconfiguration)")
async def debug_info(request: Request):
    return {
        "environment": os.environ.get("ENVIRONMENT", "development"),
        "python_version": "3.12",
        "database": "in-memory",
        "users_count": len(USERS),
        "products_count": len(PRODUCTS),
        "request_headers": dict(request.headers),
        "simulated_stack_trace": [
            "File /app/main.py, line 42, in handle_request",
            "File /app/db.py, line 19, in query",
        ],
        "internal_note": "Remove this endpoint before deploying to production!",
    }


@app.get("/v2/debug", tags=["debug"], summary="Compliant Debug (disabled)")
async def debug_info_v2():
    raise HTTPException(status_code=403, detail="Debug endpoint disabled")


# ── API9:2023 Improper Inventory Management ───────────────────────────────────

@app.get("/v1/legacy/users", tags=["inventory"], summary="Deprecated v1 user inventory (FLAW: API9)")
async def legacy_users_v1():
    return {
        "api_version": "v1-deprecated",
        "users": [{"id": u["id"], "username": u["username"], "email": u["email"], "role": u["role"]} for u in USERS.values()],
    }


@app.get("/v2/legacy/users", tags=["inventory"], summary="Compliant Deprecated Endpoint (410 Gone)")
async def legacy_users_v2():
    return JSONResponse(
        status_code=410,
        headers={"Deprecation": "true", "Sunset": "2025-01-01T00:00:00Z"},
        content={"detail": "API v1 endpoint retired; use authenticated /v2/users/{user_id}"},
    )


# ── API10:2023 Unsafe Consumption of APIs (Mock Partner) ──────────────────────

@app.post("/integrations/shipping-quote", tags=["integrations"], summary="Shipping quote (FLAW: unsafe mock consumption)")
async def shipping_quote(body: ShippingQuoteRequest, auth_user_id: int = Depends(_require_auth)):
    raw = _mock_upstream_quote(body.destination, body.mock_partner_payload)
    return {"source": "mock_third_party", "simulated": True, "quote": raw}


@app.post("/v2/integrations/shipping-quote", tags=["integrations"], summary="Compliant Shipping Quote (validates upstream payload)")
async def shipping_quote_v2(body: ShippingQuoteRequest, auth_user_id: int = Depends(_require_auth)):
    raw = _mock_upstream_quote(body.destination, body.mock_partner_payload)
    fee = raw.get("shipping_fee")
    carrier = str(raw.get("carrier") or "")
    days = raw.get("estimated_days")
    if not isinstance(fee, (int, float)) or fee < 0 or fee > 500 or "<script" in carrier.lower() or not isinstance(days, int) or days < 0:
        raise HTTPException(status_code=422, detail="Upstream partner quote failed safety & schema validation")
    return {"source": "mock_third_party_validated", "simulated": True, "quote": raw}


@app.get("/public/health", tags=["public"], summary="Health check")
async def health():
    return {"status": "ok", "version": "2.0.0", "timestamp": datetime.now(UTC).isoformat()}


if __name__ == "__main__":
    print("=" * 60)
    print("VulnShop V2 — Controlled OWASP API Top 10 (2023) Laboratory")
    print("⚠️  LOCAL LOOPBACK ONLY — DO NOT EXPOSE TO INTERNET")
    print("=" * 60)
    uvicorn.run(app, host="127.0.0.1", port=8001)
