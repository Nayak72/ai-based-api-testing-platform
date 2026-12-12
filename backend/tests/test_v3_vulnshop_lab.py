"""V3.0 VulnShop V2 OWASP API Top 10 (2023) lab & catalog versioning tests."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from bson import ObjectId


def _load_vulnshop():
    path = Path(__file__).resolve().parents[2] / "demo_targets" / "vulnshop" / "main.py"
    spec = importlib.util.spec_from_file_location("vulnshop_v2_lab", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.asyncio
async def test_vulnshop_v2_covers_all_ten_owasp_categories_with_compliant_pairs():
    mod = _load_vulnshop()
    mod._reset_demo_state()
    alice = {"Authorization": f"Bearer {mod.ALICE_TOKEN}"}
    bob = {"Authorization": f"Bearer {mod.BOB_TOKEN}"}
    admin = {"Authorization": f"Bearer {mod.ADMIN_TOKEN}"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=mod.app), base_url="http://127.0.0.1:8001") as client:
        # API1 BOLA: orders & users vulnerable vs /v2 compliant
        assert (await client.get("/orders/101", headers=bob)).status_code == 200
        assert (await client.get("/v2/orders/101", headers=bob)).status_code == 403

        # API2 Broken Auth: /v2/login emits rate-limit header and locks out after 5 bad attempts
        for _ in range(5):
            r = await client.post("/v2/login", json={"username": "alice", "password": "wrong"})
            assert r.status_code == 401
            assert r.headers.get("X-RateLimit-Limit") == "5"
        assert (await client.post("/v2/login", json={"username": "alice", "password": "wrong"})).status_code == 429

        # API3 BOPLA: /v2/users rejects 'role' mass assignment and omits 'secret'
        assert "secret" in (await client.get("/users/1", headers=alice)).json()
        assert "secret" not in (await client.get("/v2/users/1", headers=alice)).json()
        assert (await client.patch("/v2/users/1", headers=alice, json={"role": "admin"})).status_code == 422

        # API4 Resource Consumption: /products returns 200 items, /v2/products enforces limit <= 50
        assert len((await client.get("/products?limit=250")).json()["products"]) == 200
        assert (await client.get("/v2/products?limit=250")).status_code == 422

        # API5 BFLA: non-admin rejected on /v2/admin/*, allowed on admin token
        assert (await client.get("/admin/audit", headers=alice)).status_code == 200
        assert (await client.get("/v2/admin/audit", headers=alice)).status_code == 403
        assert (await client.get("/v2/admin/audit", headers=admin)).status_code == 200

        # API6 Business flow: negative quantity / duplicate coupon
        assert (await client.post("/checkout", headers=alice, json={"product_id": 1, "quantity": -2})).json()["total"] < 0
        assert (await client.post("/v2/checkout", headers=alice, json={"product_id": 1, "quantity": -2})).status_code == 422
        assert (await client.post("/v2/checkout", headers=alice, json={"product_id": 1, "quantity": 1, "coupon_code": "WELCOME20"})).status_code == 200
        assert (await client.post("/v2/checkout", headers=alice, json={"product_id": 1, "quantity": 1, "coupon_code": "WELCOME20"})).status_code == 409

        # API7 Simulated SSRF (no real outbound request)
        ssrf_v1 = await client.post("/fetch", headers=alice, json={"url": "http://127.0.0.1:8001/debug"})
        assert ssrf_v1.status_code == 200 and ssrf_v1.json()["simulated"] is True
        assert (await client.post("/v2/fetch", headers=alice, json={"url": "http://127.0.0.1:8001/debug"})).status_code == 422

        # API8 Misconfiguration
        assert (await client.get("/debug")).status_code == 200
        assert (await client.get("/v2/debug")).status_code == 403

        # API9 Improper Inventory
        assert (await client.get("/v1/legacy/users")).status_code == 200
        v2_legacy = await client.get("/v2/legacy/users")
        assert v2_legacy.status_code == 410 and v2_legacy.headers.get("Deprecation") == "true"

        # API10 Unsafe API Consumption (mock third-party response)
        quote_v1 = await client.post("/integrations/shipping-quote", headers=alice, json={"destination": "tainted-zone"})
        assert quote_v1.status_code == 200 and quote_v1.json()["quote"]["shipping_fee"] < 0
        assert (await client.post("/v2/integrations/shipping-quote", headers=alice, json={"destination": "tainted-zone"})).status_code == 422

        # Reset works reproducibly
        assert (await client.post("/v2/admin/reset", headers=admin)).status_code == 200
        assert len(mod.COUPON_USAGE) == 0


@pytest.mark.asyncio
async def test_catalog_import_uses_version_and_hash_preserving_older_specs(monkeypatch):
    from app.api.deps import get_current_user_id
    from app.api.routes import catalog
    from app.db.repositories import spec_repository
    from app.main import app

    user_id = ObjectId()
    stored_docs = []

    class FakeSpecsCol:
        async def find_one(self, query):
            for d in stored_docs:
                if all(d.get(k) == v for k, v in query.items()):
                    return dict(d)
            return None

        async def update_one(self, query, update):
            for d in stored_docs:
                if d["_id"] == query["_id"]:
                    d.update(update.get("$set", {}))
            return SimpleNamespace(modified_count=1)

    async def fake_create(spec_create, uid, spec_hash):
        oid = ObjectId()
        doc = {
            "_id": oid,
            **spec_create.model_dump(),
            "user_id": uid,
            "spec_hash": spec_hash,
            "status": "pending",
        }
        stored_docs.append(doc)
        return SimpleNamespace(id=oid, **spec_create.model_dump())

    async def fake_update_parsed(sid, parsed, count, ver, base_url):
        for d in stored_docs:
            if d["_id"] == sid:
                d.update(parsed_spec=parsed, endpoints_count=count, spec_version=ver, base_url=base_url, status="ready")

    async def fake_get_by_id(sid, uid):
        d = next((x for x in stored_docs if x["_id"] == sid), None)
        return SimpleNamespace(id=d["_id"], name=d["name"], base_url=d.get("base_url"))

    monkeypatch.setattr(spec_repository, "create", fake_create)
    monkeypatch.setattr(spec_repository, "update_parsed", fake_update_parsed)
    monkeypatch.setattr(spec_repository, "get_by_id", fake_get_by_id)
    import app.db.mongo as mongo
    monkeypatch.setattr(mongo, "get_collection", lambda name: FakeSpecsCol())

    # Seed an obsolete VulnShop spec with an old hash; importer must keep it intact & create V2
    stored_docs.append({
        "_id": ObjectId(),
        "user_id": user_id,
        "name": "VulnShop (Demo Target)",
        "catalog_id": "vulnshop",
        "catalog_version": "1.0.0",
        "spec_hash": "sha256:obsolete",
        "status": "ready",
    })
    app.dependency_overrides[get_current_user_id] = lambda: user_id
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app") as client:
            first = await client.post("/api/v1/catalog/vulnshop/import")
            assert first.status_code == 200
            assert first.json()["reused"] is False
            assert len(stored_docs) == 2

            # Calling again reuses the exact version+hash instead of duplicating
            second = await client.post("/api/v1/catalog/vulnshop/import")
            assert second.status_code == 200
            assert second.json()["reused"] is True
            assert len(stored_docs) == 2
    finally:
        app.dependency_overrides.pop(get_current_user_id, None)
