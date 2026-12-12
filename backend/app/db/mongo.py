import structlog
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo.errors import ConfigurationError, OperationFailure, ServerSelectionTimeoutError

from app.config import get_settings

logger = structlog.get_logger()

_client: AsyncIOMotorClient | None = None
_db: AsyncIOMotorDatabase | None = None


async def connect_to_mongo() -> None:
    global _client, _db
    settings = get_settings()
    client = None
    try:
        client = AsyncIOMotorClient(settings.mongodb_uri, serverSelectionTimeoutMS=10000)
        # Motor connects lazily. Verify connectivity before reporting success or
        # running index migrations, and never include the URI in diagnostics.
        await client.admin.command("ping")
    except Exception as exc:
        if client is not None:
            client.close()
        if isinstance(exc, ConfigurationError):
            message = "MongoDB URI or DNS/SRV lookup is invalid. Check MONGODB_URI and verify the cluster's current connection string."
        elif isinstance(exc, OperationFailure):
            message = "MongoDB rejected the connection. Check credentials and database permissions."
        elif isinstance(exc, ServerSelectionTimeoutError):
            message = "MongoDB is unreachable. Check that the server is running and network access is allowed."
        else:
            message = "MongoDB connection failed. Check MONGODB_URI and network connectivity."
        logger.error("MongoDB connection failed", error_type=type(exc).__name__)
        raise RuntimeError(message) from None
    _client = client
    _db = client[settings.mongodb_db]
    logger.info("Connected to MongoDB", db=settings.mongodb_db)


async def close_mongo_connection() -> None:
    global _client, _db
    if _client:
        _client.close()
        _client = None
        logger.info("Closed MongoDB connection")
    _db = None


def get_database() -> AsyncIOMotorDatabase:
    if _db is None:
        raise RuntimeError("Database not initialized. Call connect_to_mongo first.")
    return _db


def get_collection(name: str):
    return get_database()[name]


async def create_indexes() -> None:
    db = get_database()

    # users
    await db.users.create_index("email", unique=True)
    await db.users.create_index([("is_active", 1), ("created_at", -1)])

    # token_blocklist
    await db.token_blocklist.create_index("expires_at", expireAfterSeconds=0)
    await db.token_blocklist.create_index("user_id")

    # api_specs
    await db.api_specs.create_index([("user_id", 1), ("created_at", -1)])
    await db.api_specs.create_index("status")
    await db.api_specs.create_index("spec_hash")
    await db.api_specs.create_index("created_at", expireAfterSeconds=7776000)  # 90 days optional

    # generation_cache
    try:
        await db.generation_cache.delete_many({"_id": None})
    except Exception:
        pass
    old_cache_index = "spec_id_1_endpoint_id_1_category_1_prompt_version_1"
    if old_cache_index in await db.generation_cache.index_information():
        await db.generation_cache.drop_index(old_cache_index)
    await db.generation_cache.create_index(
        [("spec_id", 1), ("endpoint_id", 1), ("category", 1), ("subcategory", 1), ("prompt_version", 1), ("model", 1)],
        unique=True,
    )
    await db.generation_cache.create_index("prompt_hash")

    # test_cases
    old_test_case_index = "spec_id_1_endpoint_id_1_category_1_subcategory_1_metadata.request_hash_1"
    if old_test_case_index in await db.test_cases.index_information():
        await db.test_cases.drop_index(old_test_case_index)
    await db.test_cases.create_index([("spec_id", 1), ("endpoint_id", 1), ("category", 1)])
    await db.test_cases.create_index([("session_id", 1), ("endpoint_id", 1), ("category", 1)])
    await db.test_cases.create_index("category")
    await db.test_cases.create_index("metadata.severity")
    await db.test_cases.create_index(
        [("spec_id", 1), ("session_id", 1), ("endpoint_id", 1), ("category", 1), ("subcategory", 1), ("metadata.request_hash", 1)],
        unique=True,
    )

    # V2.2 generation cache: owner-scoped validated templates with expiry.
    await db.generation_cache_v2.create_index([("key", 1), ("owner", 1)], unique=True)
    await db.generation_cache_v2.create_index("expires_at", expireAfterSeconds=0)

    # Correlated findings: lookups by stable finding identifier and owner.
    await db.assessment_findings.create_index([("run_id", 1), ("user_id", 1), ("finding_id", 1)])
    await db.assessment_findings.create_index([("run_id", 1), ("user_id", 1), ("evidence_result_ids", 1)])
    await db.assessment_findings.create_index([("session_id", 1), ("confirmation_status", 1)])

    await db.generation_units.create_index(
        [("session_id", 1), ("endpoint_id", 1), ("category", 1), ("subcategory", 1)], unique=True
    )
    await db.generation_units.create_index([("session_id", 1), ("status", 1)])

    # test_runs
    await db.test_runs.create_index([("user_id", 1), ("created_at", -1)])
    await db.test_runs.create_index([("spec_id", 1), ("created_at", -1)])
    await db.test_runs.create_index("status")

    # test_results
    await db.test_results.create_index([("run_id", 1), ("endpoint_id", 1), ("category", 1)])
    await db.test_results.create_index([("run_id", 1), ("status", 1)])
    await db.test_results.create_index("test_case_id")

    # reports
    await db.reports.create_index([("run_id", 1), ("generated_at", -1)])
    # Older deployments allowed only one report per run. Retain every document.
    for name, index in (await db.reports.index_information()).items():
        if index.get("unique") and list(index["key"]) == [("run_id", 1)]:
            from pymongo.errors import OperationFailure
            try:
                await db.reports.drop_index(name)
            except OperationFailure as exc:
                if exc.code != 27:  # Concurrent startup already removed the old index.
                    raise
    await db.reports.create_index([("user_id", 1), ("generated_at", -1)])

    # sessions
    await db.sessions.create_index([("user_id", 1), ("created_at", -1)])
    await db.sessions.create_index("status")

    # agent_events
    await db.agent_events.create_index([("session_id", 1), ("ts", 1)])

    # provider_profiles
    await db.provider_profiles.create_index([("user_id", 1)])

    # Standalone generation call telemetry remains attributable after a job ends.
    await db.ai_calls.create_index([("generation_job_id", 1), ("spec_id", 1), ("user_id", 1), ("stage", 1)])
    await db.ai_calls.create_index([("session_id", 1), ("stage", 1), ("status", 1)])

    # V3.0 persisted run-level AI analysis documents
    await db.run_analyses.create_index([("run_id", 1), ("user_id", 1), ("analysis_revision", 1)], unique=True)
    await db.run_analyses.create_index([("run_id", 1), ("user_id", 1), ("generated_at", -1)])

    logger.info("All indexes created")
