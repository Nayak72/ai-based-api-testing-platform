"""Known fixture values cannot leak through numeric contract or cache fields."""
from bson import ObjectId
import pytest

from app.db.models import TestCaseCreate
from app.generators.cache import cacheable
from app.generators.enhancer import EndpointEnhancer


def endpoint(example):
    return {"endpoint_id": "post_items", "method": "POST", "path": "/items", "responses": {"200": {}},
            "request_schema": {"type": "object", "properties": {"reference": {"type": "integer", "example": example}}}}


@pytest.mark.parametrize("example,fixture", [(7654321, "7654321"), (42.0, "42"), (0, "0")])
def test_numeric_fixture_in_contract_fails_closed(example, fixture):
    with pytest.raises(ValueError, match="runtime fixture value"):
        EndpointEnhancer(object()).build_prompt(endpoint=endpoint(example), gaps=[], baseline=[], identities={},
                                                fixtures={"unconventional": fixture}, passages=[], max_cases=1)


@pytest.mark.parametrize("value,fixture", [(7654321, "7654321"), (42.0, "42"), (0, "0")])
def test_numeric_fixture_is_not_cached_in_any_artifact_field(value, fixture):
    case = TestCaseCreate(spec_id=ObjectId(), endpoint_id="post_items", category="functional", subcategory="success",
                          title="Example", description="Example", request={"method": "POST", "path": "/items"},
                          expected={"status_code": 200}, metadata={"generated_by": "mock",
                          "generation_prompt_hash": "prompt", "tokens_used": None, "request_hash": "hash",
                          "generation": {"unconventional": value}})
    assert not cacheable(case, fixture_values=[fixture])


def test_boolean_is_not_compared_as_a_number():
    prompt = EndpointEnhancer(object()).build_prompt(endpoint=endpoint(True), gaps=[], baseline=[], identities={},
                                                     fixtures={"id": "1"}, passages=[], max_cases=1)
    assert '"example":true' in prompt
    case = TestCaseCreate(spec_id=ObjectId(), endpoint_id="post_items", category="functional", subcategory="success",
                          title="Example", description="Example", request={"method": "POST", "path": "/items"},
                          expected={"status_code": 200}, metadata={"generated_by": "mock",
                          "generation_prompt_hash": "prompt", "tokens_used": None, "request_hash": "hash",
                          "generation": {"flag": True}})
    assert cacheable(case, fixture_values=["1"])
