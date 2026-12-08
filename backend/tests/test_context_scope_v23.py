from types import SimpleNamespace

from bson import ObjectId

from app.assessment.context import _CACHE, build_assessment_context, clear_context_cache
from app.config import Settings


def test_standalone_context_is_owner_scoped_and_has_no_assumed_credentials():
    clear_context_cache()
    settings = Settings(_env_file=None, ai_enabled=False)
    parsed = {"openapi": "3.0.0", "paths": {}}
    first_spec = SimpleNamespace(id=ObjectId(), parsed_spec=parsed)
    second_spec = SimpleNamespace(id=ObjectId(), parsed_spec=parsed)
    first = build_assessment_context(None, first_spec, user_id="one", settings=settings)
    second = build_assessment_context(None, second_spec, user_id="two", settings=settings)
    assert first.available_identity_references == {"primary": False, "secondary": False, "anonymous": True}
    assert second.user_id == "two" and second.specification_id == str(second_spec.id)
    assert first is not second


def test_fixture_bearing_context_is_not_retained_in_cache():
    clear_context_cache()
    settings = Settings(_env_file=None, ai_enabled=False)
    spec = SimpleNamespace(id=ObjectId(), parsed_spec={"openapi": "3.0.0", "paths": {}})
    session = {"_id": ObjectId(), "path_fixtures": {"unusual": "private-fixture"}}
    context = build_assessment_context(session, spec, user_id="one", settings=settings)
    assert context.declared_fixtures["unusual"] == "private-fixture"
    assert not _CACHE
