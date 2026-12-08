from datetime import datetime

from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorCollection

from app.db.models import TestResultBase, TestResultInDB
from app.db.mongo import get_collection


class ResultRepository:
    def __init__(self):
        self._collection: AsyncIOMotorCollection | None = None

    @property
    def collection(self) -> AsyncIOMotorCollection:
        if self._collection is None:
            self._collection = get_collection("test_results")
        return self._collection

    async def create(self, result: TestResultBase) -> TestResultInDB:
        doc = result.model_dump(by_alias=True)
        if result.attempt_id:
            doc["_id"] = ObjectId(result.attempt_id)
        doc["run_id"] = result.run_id
        doc["test_case_id"] = result.test_case_id
        doc["created_at"] = datetime.now()
        result_insert = await self.collection.insert_one(doc)
        doc["_id"] = result_insert.inserted_id
        return TestResultInDB(**doc)

    async def reserve(self, result: TestResultBase) -> None:
        """Journal an attempt before dispatch: plan, prepared request and reservation state."""
        doc = result.model_dump(by_alias=True)
        doc.update(_id=ObjectId(result.attempt_id), run_id=result.run_id, test_case_id=result.test_case_id,
                   status="in_progress", dispatch_state="dispatch_reserved", dispatch_attempted=None,
                   created_at=datetime.now(), journaled=True)
        await self.collection.insert_one(doc)

    async def finalize(self, result: TestResultBase) -> TestResultInDB:
        """Complete a journaled attempt exactly once; insert attempts that were never journaled."""
        if not result.attempt_id:
            return await self.create(result)
        doc = result.model_dump(by_alias=True)
        doc.update(run_id=result.run_id, test_case_id=result.test_case_id, finalized_at=datetime.now())
        doc.pop("_id", None)
        updated = await self.collection.find_one_and_update(
            {"_id": ObjectId(result.attempt_id), "status": "in_progress", "dispatch_state": "dispatch_reserved"},
            {"$set": doc}, return_document=True)
        if updated:
            return TestResultInDB(**updated)
        existing = await self.collection.find_one({"_id": ObjectId(result.attempt_id)}, {"_id": 1})
        if existing:
            # Already finalized or marked interrupted by recovery: never overwrite evidence.
            raise RuntimeError("Attempt record is no longer awaiting its outcome")
        return await self.create(result)

    async def mark_unfinished(self, run_id) -> int:
        """Recovery: reservations without a persisted outcome become explicit unknowns."""
        outcome = await self.collection.update_many(
            {"run_id": {"$in": [run_id, str(run_id)]}, "status": "in_progress", "dispatch_state": "dispatch_reserved"},
            {"$set": {"status": "interrupted", "dispatch_state": "outcome_unknown", "dispatch_attempted": None,
                      "error": "The process stopped after the request was reserved for dispatch; whether the target "
                               "received it is unknown. It was not replayed automatically."}})
        return outcome.modified_count

    async def bulk_create(self, results: list[TestResultBase]) -> int:
        if not results:
            return 0
        docs = [r.model_dump(by_alias=True) for r in results]
        for doc, result in zip(docs, results):
            if result.attempt_id:
                doc["_id"] = ObjectId(result.attempt_id)
            doc["run_id"] = result.run_id
            doc["test_case_id"] = result.test_case_id
            doc["created_at"] = datetime.now()
        result = await self.collection.insert_many(docs)
        return len(result.inserted_ids)

    async def count_distinct_test_cases(self, run_id: ObjectId) -> int:
        values = await self.collection.distinct("test_case_id", {"run_id": {"$in": [run_id, str(run_id)]}})
        return len({str(value) for value in values})

    async def get_by_id(self, result_id: ObjectId) -> TestResultInDB | None:
        doc = await self.collection.find_one({"_id": result_id})
        return TestResultInDB(**doc) if doc else None

    async def list_by_run(
        self,
        run_id: ObjectId,
        status: str | None = None,
        category: str | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> list[TestResultInDB]:
        query = {"run_id": {"$in": [run_id, str(run_id)]}}
        if status:
            query["status"] = status
        if category:
            query["category"] = category
        cursor = self.collection.find(query).sort([("created_at", 1), ("_id", 1)]).skip(skip).limit(limit)
        return [TestResultInDB(**doc) async for doc in cursor]

    async def all_by_run(self, run_id):
        rows = []
        page_size = 1000
        while True:
            page = await self.list_by_run(run_id, skip=len(rows), limit=page_size)
            rows.extend(page)
            if len(page) < page_size:
                return rows

    async def attempt_history(self, run_id, test_case_id):
        query = {"run_id": {"$in": [run_id, str(run_id)]},
                 "test_case_id": {"$in": [test_case_id, str(test_case_id)]}}
        cursor = self.collection.find(query, {"status": 1, "created_at": 1, "dispatch_state": 1,
                                              "finalized_at": 1, "journaled": 1}).sort("created_at", -1)
        return [{"id": str(row["_id"]), "status": row["status"], "created_at": row.get("created_at"),
                 "dispatch_state": row.get("dispatch_state"), "journaled": bool(row.get("journaled")),
                 "finalized_at": row.get("finalized_at")}
                async for row in cursor]

    async def count_by_run(self, run_id: ObjectId, status: str | None = None, category: str | None = None) -> int:
        query = {"run_id": {"$in": [run_id, str(run_id)]}}
        if status:
            query["status"] = status
        if category:
            query["category"] = category
        return await self.collection.count_documents(query)

    async def update_analysis(self, result_id: ObjectId, analysis: dict) -> TestResultInDB | None:
        result = await self.collection.find_one_and_update(
            {"_id": result_id}, {"$set": {"llm_analysis": analysis}}, return_document=True
        )
        return TestResultInDB(**result) if result else None


result_repository = ResultRepository()
