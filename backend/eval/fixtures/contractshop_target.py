"""In-process ContractShop target with seeded, documented defects (see contractshop_ground_truth.json).

It is an ``httpx.MockTransport`` handler: nothing listens on a network port and no
request leaves the process. Correct behaviour is implemented everywhere except the
seeded defects, so false positives are measurable.
"""
from __future__ import annotations

import json

import httpx

TOKEN = "contractshop-primary-token"
PRODUCT = {"id": "p-1", "name": "Pen", "price": 9.99, "status": "active"}


def _json(status: int, body, headers: dict | None = None) -> httpx.Response:
    return httpx.Response(status, json=body, headers=headers or {})


def handle(request: httpx.Request) -> httpx.Response:
    path, method = request.url.path, request.method
    authorized = request.headers.get("authorization") == f"Bearer {TOKEN}"
    try:
        body = json.loads(request.content) if request.content else None
    except ValueError:
        body = "malformed"
    if path == "/health" and method == "GET":
        return _json(200, {"status": "ok"})
    if path == "/products" and method == "GET":
        raw = request.url.params.get("limit")
        if raw is None:
            return _json(400, {"detail": "limit is required"})
        try:
            limit = int(raw)
        except ValueError:
            return _json(400, {"detail": "limit must be an integer"})
        category = request.url.params.get("category")
        if category is not None and category not in {"books", "toys", "food"}:
            return _json(400, {"detail": "unknown category"})
        sort = request.url.params.get("sort")
        if sort is not None and len(sort) > 10:
            return _json(400, {"detail": "sort too long"})
        # DEFECT GT-3: the documented 1..50 range is not enforced.
        return _json(200, {"items": [PRODUCT] * max(0, min(limit, 3)), "total": 3})
    if path == "/products" and method == "POST":
        if not authorized:
            return _json(401, {"detail": "unauthenticated"})
        if not isinstance(body, dict) or "name" not in body or "price" not in body:
            return _json(422, {"detail": "invalid"})
        if not isinstance(body.get("name"), str) or not 1 <= len(body["name"]) <= 40:
            return _json(422, {"detail": "invalid name"})
        if not isinstance(body.get("price"), (int, float)) or isinstance(body.get("price"), bool) or body["price"] < 0:
            return _json(422, {"detail": "invalid price"})
        if set(body) - {"name", "price", "tags", "status"}:
            return _json(422, {"detail": "unknown field"})
        tags = body.get("tags", [])
        if not isinstance(tags, list) or len(tags) > 5 or any(not isinstance(t, str) or len(t) > 12 for t in tags):
            return _json(422, {"detail": "invalid tags"})
        if body.get("status", "active") not in {"active", "retired"}:
            return _json(422, {"detail": "invalid status"})
        return _json(201, {**PRODUCT, "name": body["name"], "price": body["price"]})
    if path.startswith("/products/") and method == "GET":
        if path != "/products/p-1":
            return _json(404, {"detail": "missing"})
        # DEFECTS GT-1 and GT-2: price is a string and the documented X-Request-Id header is absent.
        return _json(200, {**PRODUCT, "price": "9.99"})
    if path.startswith("/products/") and method == "PATCH":
        if not authorized:
            return _json(401, {"detail": "unauthenticated"})
        if path != "/products/p-1":
            return _json(404, {"detail": "missing"})
        if not isinstance(body, dict) or set(body) - {"name", "price"}:
            return _json(422, {"detail": "invalid"})
        if "name" in body and (not isinstance(body["name"], str) or not 1 <= len(body["name"]) <= 40):
            return _json(422, {"detail": "invalid name"})
        if "price" in body and (not isinstance(body["price"], (int, float)) or body["price"] < 0):
            return _json(422, {"detail": "invalid price"})
        return _json(200, {**PRODUCT, **body})
    if path == "/orders" and method == "POST":
        if not authorized:
            return _json(401, {"detail": "unauthenticated"})
        if not isinstance(body, dict) or "productId" not in body or "quantity" not in body:
            return _json(422, {"detail": "invalid"})
        if not isinstance(body["productId"], str):
            return _json(422, {"detail": "invalid productId"})
        quantity = body["quantity"]
        if not isinstance(quantity, int) or isinstance(quantity, bool):
            # DEFECT GT-5: a wrong type crashes the handler instead of a documented 422.
            return httpx.Response(500, text="Internal Server Error")
        if not 1 <= quantity <= 10:
            return _json(422, {"detail": "quantity out of range"})
        return _json(201, {"id": "o-1", "total": 9.99 * quantity, "state": "open"})
    if path.startswith("/orders/") and method == "GET":
        if not authorized:
            return _json(401, {"detail": "unauthenticated"})
        if path != "/orders/o-1":
            return _json(404, {"detail": "missing"})
        # DEFECT GT-4: state is outside the documented enum.
        return _json(200, {"id": "o-1", "total": 9.99, "state": "shipped"})
    return _json(404, {"detail": "not found"})
