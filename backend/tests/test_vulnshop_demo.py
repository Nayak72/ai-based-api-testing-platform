"""Controlled ASGI checks for the bundled intentionally vulnerable demo."""
import importlib.util
from pathlib import Path

import httpx
import pytest


@pytest.mark.asyncio
async def test_demo_reset_restores_fixtures_and_keeps_intentional_authorization_flaw():
    path = Path(__file__).resolve().parents[2] / "demo_targets" / "vulnshop" / "main.py"
    spec = importlib.util.spec_from_file_location("vulnshop_fixture", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    alice = {"Authorization": f"Bearer {module.ALICE_TOKEN}"}
    bob = {"Authorization": f"Bearer {module.BOB_TOKEN}"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=module.app), base_url="http://test") as client:
        denied = await client.post("/admin/reset")
        assert denied.status_code == 401
        initial = (await client.get("/users/1", headers=alice)).json()
        changed = await client.patch("/users/1", headers=alice,
                                     json={"username": "changed", "role": "admin", "added": {"nested": [1]}})
        assert changed.status_code == 200 and changed.json()["role"] == "admin"
        module.PRODUCTS[0]["stock"] = -1

        # The lack of an admin role check is deliberate ground truth for this
        # fixture; the endpoint must nevertheless restore state correctly.
        reset = await client.post("/admin/reset", headers=bob)
        assert reset.status_code == 200 and reset.json()["status"] == "reset complete"
        assert (await client.get("/users/1", headers=alice)).json() == initial
        assert (await client.get("/products/1")).json()["stock"] == 99
        login = await client.post("/login", json={"username": "alice", "password": "alice_password"})
        assert login.status_code == 200 and login.json()["access_token"] == module.ALICE_TOKEN
