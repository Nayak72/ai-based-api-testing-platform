"""Opt-in migration verification on a fresh, randomly named MongoDB database.

Set COE_RUN_REMOTE_MIGRATION=1; the URI comes from COE_MONGO_TEST_URI or
backend/.env. Never pass credentials as command-line arguments. This creates
and drops only a new disposable database, and does not touch MONGODB_DB.
"""
import os

import pytest
from bson import ObjectId
from dotenv import dotenv_values


@pytest.mark.asyncio
@pytest.mark.skipif(os.getenv("COE_RUN_REMOTE_MIGRATION") != "1", reason="explicit remote migration opt-in required")
async def test_legacy_indexes_and_case_scopes_on_disposable_remote_database():
    from motor.motor_asyncio import AsyncIOMotorClient

    from app.db import mongo
    from app.agents.pipeline import upgrade_snapshot
    from app.db.models import ReportInDB, TestCaseCreate, TestResultInDB
    from app.db.repositories.test_cases import TestCaseRepository

    uri = os.getenv("COE_MONGO_TEST_URI") or dotenv_values(".env").get("MONGODB_URI")
    if not uri:
        pytest.fail("Missing MongoDB test URI; set COE_MONGO_TEST_URI or backend/.env", pytrace=False)
    database_name = f"coe_it_{ObjectId()}"  # 31 bytes, within Atlas's 38-byte limit
    client = None
    created = False
    previous_db = mongo._db
    try:
        client = AsyncIOMotorClient(uri, serverSelectionTimeoutMS=10000, connectTimeoutMS=10000)
        database = client[database_name]
        await client.admin.command("ping")
        # Never clear an existing database, even in the unlikely event of a collision.
        if await database.list_collection_names():
            pytest.fail("Randomly selected test database already exists; refusing to modify it", pytrace=False)
        await database.create_collection("migration_marker")
        created = True
        mongo._db = database

        owner, spec_id, run_id = ObjectId(), ObjectId(), ObjectId()
        session_id, legacy_result_id, finding_id = ObjectId(), ObjectId(), ObjectId()
        legacy_id, report_id = ObjectId(), ObjectId()
        case = {"spec_id": str(spec_id), "endpoint_id": "get_fixture", "category": "functional",
                "subcategory": "success", "title": "Legacy case", "description": "Controlled fixture",
                "request": {"method": "GET", "path": "/fixture"}, "expected": {"status_code": 200},
                "metadata": {"generated_by": "fixture", "generation_prompt_hash": "fixture", "tokens_used": None,
                             "request_hash": "fixture-fingerprint"}}
        legacy_case = {"_id": legacy_id, **case}  # legacy string spec ID, no session_id
        legacy_report = {"_id": report_id, "run_id": run_id, "user_id": owner, "format": "html"}
        stored_snapshot = {"provider": "nim", "model": "legacy-model"}
        legacy_docs = {
            "users": {"_id": owner, "email": "isolated-fixture@example.invalid", "password_hash": "fixture-hash"},
            "api_specs": {"_id": spec_id, "user_id": owner, "status": "ready", "name": "fixture"},
            "sessions": {"_id": session_id, "user_id": owner, "spec_id": spec_id, "status": "completed",
                         "ai_config_snapshot": stored_snapshot, "auth_token_encrypted": "fixture-ciphertext"},
            "test_runs": {"_id": run_id, "user_id": owner, "spec_id": spec_id, "status": "completed"},
            "test_results": {"_id": legacy_result_id, "run_id": run_id, "test_case_id": legacy_id,
                             "endpoint_id": "get_fixture", "category": "functional", "status": "passed",
                             "response": {"status_code": 200, "headers": {}, "duration_ms": 1}},
            "assessment_findings": {"_id": finding_id, "run_id": str(run_id), "user_id": str(owner),
                                    "finding_id": "fixture-finding", "review_state": "dismissed",
                                    "confirmation_status": "dismissed"},
        }
        for collection_name, document in legacy_docs.items():
            await database[collection_name].insert_one(document.copy())
        await database.test_cases.insert_one(legacy_case.copy())
        await database.reports.insert_one(legacy_report.copy())
        await database.test_cases.create_index([("spec_id", 1), ("endpoint_id", 1), ("category", 1),
            ("subcategory", 1), ("metadata.request_hash", 1)], unique=True)
        await database.reports.create_index("run_id", unique=True)

        await mongo.create_indexes()
        assert await database.test_cases.find_one({"_id": legacy_id}) == legacy_case
        assert await database.reports.find_one({"_id": report_id}) == legacy_report
        for collection_name, document in legacy_docs.items():
            assert await database[collection_name].find_one({"_id": document["_id"]}) == document
        old_case = TestCaseRepository._display_case(await database.test_cases.find_one({"_id": legacy_id}))
        assert old_case.expected.accepted_statuses() == [200]
        old_result = TestResultInDB(**await database.test_results.find_one({"_id": legacy_result_id}))
        assert old_result.response.status_code == 200 and old_result.prepared_request is None
        assert old_result.response.body_evidence is None  # historical capture was not available
        assert ReportInDB(**await database.reports.find_one({"_id": report_id})).format == "html"

        # Upgrades only add fields if every stored configuration value agrees.
        compatible = {**stored_snapshot, "generation_strategy": "gap_based"}
        assert await upgrade_snapshot(legacy_docs["sessions"], stored_snapshot, compatible)
        session = await database.sessions.find_one({"_id": session_id})
        assert session["ai_config_snapshot"] == compatible and session["auth_token_encrypted"] == "fixture-ciphertext"
        assert not await upgrade_snapshot(session, compatible, {**compatible, "model": "different", "extra": True})
        assert (await database.sessions.find_one({"_id": session_id}))["ai_config_snapshot"] == compatible
        indexes = await database.test_cases.index_information()
        assert "spec_id_1_endpoint_id_1_category_1_subcategory_1_metadata.request_hash_1" not in indexes
        assert any(index.get("unique") and index.get("key") == [("spec_id", 1), ("session_id", 1),
                   ("endpoint_id", 1), ("category", 1), ("subcategory", 1), ("metadata.request_hash", 1)]
                   for index in indexes.values())
        report_indexes = await database.reports.index_information()
        assert not any(index.get("unique") and index.get("key") == [("run_id", 1)]
                       for index in report_indexes.values())

        # A same-fingerprint session case must remain separate from the legacy
        # standalone template even though the stored spec identifier is a string.
        repo = TestCaseRepository()
        repo._collection = database.test_cases
        session_case = TestCaseCreate(**{**case, "spec_id": spec_id, "session_id": "controlled-session"})
        await repo.upsert(session_case)
        standalone = TestCaseCreate(**{**case, "spec_id": spec_id, "title": "Standalone updated"})
        await repo.upsert(standalone)
        records = await database.test_cases.find({"endpoint_id": "get_fixture"}).to_list(length=10)
        assert len(records) == 2
        by_session = {row.get("session_id"): row for row in records}
        assert by_session[None]["_id"] == legacy_id
        assert by_session["controlled-session"]["title"] == "Legacy case"
        await database.reports.insert_one({"run_id": run_id, "user_id": owner, "format": "pdf"})
        assert await database.reports.count_documents({"run_id": run_id}) == 2
    except Exception as exc:
        # Driver exception messages can contain sensitive connection details.
        pytest.fail(f"Disposable MongoDB migration check failed: {type(exc).__name__}", pytrace=False)
    finally:
        mongo._db = previous_db
        if client is not None:
            try:
                if created:
                    await client.drop_database(database_name)
                    if await client[database_name].list_collection_names():
                        pytest.fail("Disposable MongoDB cleanup did not remove all collections", pytrace=False)
            except Exception as exc:
                pytest.fail(f"Disposable MongoDB cleanup failed: {type(exc).__name__}", pytrace=False)
            finally:
                client.close()
