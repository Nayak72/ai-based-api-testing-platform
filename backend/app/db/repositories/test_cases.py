from datetime import datetime
import re

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection
from pydantic import ValidationError

from app.db.models import TestCaseCreate, TestCaseInDB
from app.db.mongo import get_collection


class TestCaseRepository:
    def __init__(self):
        self._collection: AsyncIOMotorCollection | None = None

    @property
    def collection(self) -> AsyncIOMotorCollection:
        if self._collection is None:
            self._collection = get_collection("test_cases")
        return self._collection

    async def upsert(self, test_case: TestCaseCreate) -> TestCaseInDB:
        doc = test_case.model_dump(by_alias=True)
        doc["spec_id"] = test_case.spec_id
        request_hash = doc["metadata"]["request_hash"]
        filter_query = {
            "spec_id": {"$in": [doc["spec_id"], str(doc["spec_id"])]},
            "endpoint_id": doc["endpoint_id"],
            "category": doc["category"],
            "subcategory": doc["subcategory"],
            "metadata.request_hash": request_hash,
        }
        # MongoDB's null equality also matches legacy templates lacking the field.
        # Always constrain the scope: otherwise standalone generation can update
        # a session case with the same request fingerprint.
        filter_query["session_id"] = doc.get("session_id")
        result = await self.collection.find_one_and_update(
            filter_query,
            {"$set": doc, "$setOnInsert": {"created_at": datetime.now()}},
            upsert=True,
            return_document=True,
        )
        return TestCaseInDB(**result)

    async def bulk_upsert(self, test_cases: list[TestCaseCreate]) -> int:
        if not test_cases:
            return 0
        from pymongo import UpdateOne

        operations = []
        for tc in test_cases:
            doc = tc.model_dump(by_alias=True)
            doc["spec_id"] = tc.spec_id
            request_hash = doc["metadata"]["request_hash"]
            filter_query = {
                "spec_id": {"$in": [doc["spec_id"], str(doc["spec_id"])]},
                "endpoint_id": doc["endpoint_id"],
                "category": doc["category"],
                "subcategory": doc["subcategory"],
                "metadata.request_hash": request_hash,
            }
            filter_query["session_id"] = doc.get("session_id")
            operations.append(
                UpdateOne(
                    filter_query,
                    {"$set": doc, "$setOnInsert": {"created_at": datetime.now()}},
                    upsert=True,
                )
            )
        result = await self.collection.bulk_write(operations)
        return result.upserted_count + result.modified_count

    async def get_by_id(self, test_case_id: ObjectId) -> TestCaseInDB | None:
        doc = await self.collection.find_one({"_id": test_case_id})
        return TestCaseInDB(**doc) if doc else None

    @staticmethod
    def _display_case(doc: dict) -> TestCaseInDB:
        # Old records may predate optional provenance fields. Keep this
        # compatibility handling on read-only views, away from execution/editing.
        if isinstance(doc.get("metadata"), dict):
            doc = {**doc, "metadata": {"generated_by": "unknown", "generation_prompt_hash": "",
                                      "tokens_used": None, "request_hash": "", **doc["metadata"]}}
        return TestCaseInDB(**doc)

    async def get_for_display(self, test_case_id: ObjectId, spec_id: ObjectId) -> TestCaseInDB | None:
        doc = await self.collection.find_one({"_id": test_case_id, "spec_id": {"$in": [spec_id, str(spec_id)]}})
        return self._display_case(doc) if doc else None

    async def list_by_spec(
        self,
        spec_id: ObjectId,
        endpoint_id: str | None = None,
        category: str | None = None,
        skip: int = 0,
        limit: int = 50,
        session_id: str | None = None,
        generation_scope: str | None = None,
        generation_source: str | None = None,
        validation_status: str | None = None,
    ) -> list[TestCaseInDB]:
        query = self._spec_query(spec_id, endpoint_id, category, session_id, generation_scope, generation_source, validation_status)
        cursor = self.collection.find(query).sort("created_at", 1).skip(skip).limit(limit)
        return [TestCaseInDB(**doc) async for doc in cursor]

    async def list_by_session(
        self, session_id: str, limit: int = 10000, endpoint_id: str | None = None, category: str | None = None
    ) -> list[TestCaseInDB]:
        query = {"session_id": session_id}
        if endpoint_id:
            query["endpoint_id"] = endpoint_id
        if category:
            query["category"] = category
        cursor = self.collection.find(query).sort("created_at", 1).limit(limit)
        return [TestCaseInDB(**doc) async for doc in cursor]

    async def list_page_for_display(
        self, spec_id: ObjectId, endpoint_id: str | None = None, category: str | None = None,
        skip: int = 0, limit: int = 50, session_id: str | None = None,
        generation_scope: str | None = None, generation_source: str | None = None,
        validation_status: str | None = None,
    ) -> tuple[list[TestCaseInDB], int]:
        """Read a bounded page without letting a damaged legacy record hide its neighbours.

        Pagination and total are based on stored records; the caller reports the
        number omitted on this page. Execution keeps using the strict reader.
        """
        query = self._spec_query(spec_id, endpoint_id, category, session_id, generation_scope, generation_source, validation_status)
        cursor = self.collection.find(query).sort([("created_at", 1), ("_id", 1)]).skip(skip).limit(limit)
        items, invalid = [], 0
        async for doc in cursor:
            try:
                items.append(self._display_case(doc))
            except ValidationError:
                invalid += 1
        return items, invalid

    async def count_by_spec(
        self, spec_id: ObjectId, endpoint_id: str | None = None, category: str | None = None,
        session_id: str | None = None, generation_scope: str | None = None, generation_source: str | None = None,
        validation_status: str | None = None,
    ) -> int:
        query = self._spec_query(spec_id, endpoint_id, category, session_id, generation_scope, generation_source, validation_status)
        return await self.collection.count_documents(query)

    @staticmethod
    def _spec_query(spec_id, endpoint_id, category, session_id, generation_scope, generation_source, validation_status=None):
        query = {"spec_id": {"$in": [spec_id, str(spec_id)]}}
        if endpoint_id:
            query["endpoint_id"] = {"$regex": re.escape(endpoint_id[:200]), "$options": "i"}
        if category:
            query["category"] = category
        if validation_status:
            query["validation_status"] = None if validation_status == "unknown" else validation_status
        if session_id:
            query["session_id"] = session_id
        elif generation_scope == "template":
            query["session_id"] = None
        elif generation_scope == "session":
            query["session_id"] = {"$exists": True, "$ne": None}
        if generation_source == "cache":
            query["metadata.generation.cache_hit"] = True
        elif generation_source == "ai":
            query["metadata.generation.source"] = "ai"
            query["metadata.generation.cache_hit"] = {"$ne": True}
        elif generation_source == "deterministic":
            query["metadata.generated_by"] = "deterministic"
        return query

    async def delete(self, test_case_id: ObjectId) -> bool:
        result = await self.collection.delete_one({"_id": test_case_id})
        return result.deleted_count > 0

    async def delete_by_spec(self, spec_id: ObjectId) -> int:
        result = await self.collection.delete_many({"spec_id": {"$in": [spec_id, str(spec_id)]}})
        return result.deleted_count


test_case_repository = TestCaseRepository()
