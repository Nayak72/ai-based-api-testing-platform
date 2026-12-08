"""Legacy or damaged cases should not hide other stored cases in a page."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import mongomock_motor
import pytest
from bson import ObjectId
from fastapi import HTTPException

from app.api.routes import test_cases as route
from app.db.repositories.test_cases import TestCaseRepository


@pytest.mark.asyncio
async def test_listing_reports_bad_record_and_preserves_legacy_string_spec(monkeypatch):
    db = mongomock_motor.AsyncMongoMockClient()["case_listing"]
    repository = TestCaseRepository()
    repository._collection = db.test_cases
    spec_id, owner = ObjectId(), ObjectId()
    await db.test_cases.insert_many([
        {"_id": ObjectId(), "spec_id": str(spec_id), "endpoint_id": "GET /items", "category": "functional",
         "subcategory": "success", "title": "Legacy", "description": "", "request": {"method": "GET", "path": "/items"},
         "expected": {"status_code": 200}, "metadata": {}},
        {"_id": ObjectId(), "spec_id": spec_id, "endpoint_id": "GET /items", "title": "Malformed"},
    ])
    monkeypatch.setattr(route, "test_case_repository", repository)
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(route, "get_collection", lambda name: db[name])
    result = await route.list_test_cases(str(spec_id), owner, endpoint_id=None, category=None, session_id=None,
                                         generation_scope=None, generation_source=None, page=1, page_size=50)
    assert result.total == 2 and result.unreadable_records_on_page == 1
    assert len(result.test_cases) == 1 and result.test_cases[0].title == "Legacy"
    assert result.test_cases[0].metadata.generated_by == "unknown"
    detail = await route.get_test_case(str(spec_id), result.test_cases[0].id, owner)
    assert detail.title == "Legacy" and detail.spec_id == str(spec_id)


@pytest.mark.asyncio
async def test_listing_checks_owner_before_reading_records(monkeypatch):
    monkeypatch.setattr(route.spec_repository, "get_by_id", AsyncMock(return_value=None))
    with pytest.raises(HTTPException) as exc:
        await route.list_test_cases(str(ObjectId()), ObjectId(), endpoint_id=None, category=None, session_id=None,
                                    generation_scope=None, generation_source=None, page=1, page_size=50)
    assert exc.value.status_code == 404
