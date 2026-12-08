"""Opt-in legacy-index migration check against an isolated local MongoDB.

Requires COE_RUN_MONGO_MIGRATION=1 and COE_LOCAL_MONGO_URI pointing to an
unauthenticated loopback MongoDB instance. Uses and drops only a fresh database.
"""
import os
from urllib.parse import urlsplit

import pytest
from bson import ObjectId


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_MONGO_MIGRATION") != "1", reason="opt-in local MongoDB required")
async def test_real_mongo_legacy_report_index_migration_preserves_documents():
    from motor.motor_asyncio import AsyncIOMotorClient

    from app.db import mongo

    uri = os.environ["COE_LOCAL_MONGO_URI"]
    parsed = urlsplit(uri)
    assert parsed.scheme == "mongodb" and parsed.hostname == "127.0.0.1" and parsed.port
    assert not parsed.username and not parsed.password and not parsed.query and not parsed.fragment

    database_name = f"coe_migration_test_{ObjectId()}"
    client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=5000)
    database = client[database_name]
    previous_db = mongo._db
    mongo._db = database
    document = {"_id": ObjectId(), "run_id": ObjectId(), "user_id": ObjectId(), "format": "html"}
    try:
        await client.admin.command("ping")
        await database.reports.create_index("run_id", unique=True)
        await database.reports.insert_one(document.copy())

        await mongo.create_indexes()

        assert await database.reports.find_one({"_id": document["_id"]}) == document
        indexes = await database.reports.index_information()
        assert "run_id_1" not in indexes
        assert any(index.get("key") == [("run_id", 1), ("generated_at", -1)] for index in indexes.values())
    finally:
        mongo._db = previous_db
        await client.drop_database(database_name)
        client.close()
