"""Loopback-only acceptance target with one intentional response-schema defect.

Run with: uvicorn eval.fixtures.controlled_assessment_target:app --host 127.0.0.1 --port 18110
The associated test imports SPEC; the implementation intentionally returns a
string where the independently specified contract requires an array.
"""
from fastapi import FastAPI

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
calls = 0

SPEC = {
    "openapi": "3.0.3", "info": {"title": "Controlled assessment", "version": "1.0"},
    "servers": [{"url": "http://127.0.0.1:18110"}],
    "paths": {"/items": {"get": {"operationId": "listItems", "responses": {
        "200": {"description": "item listing", "content": {"application/json": {"schema": {
            "type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {"type": "string"}}}
        }}}}
    }}}},
}


@app.get("/items")
async def items():
    global calls
    calls += 1
    return {"items": "not-an-array"}


@app.get("/__acceptance/calls")
async def call_count():
    return {"target_calls": calls}
