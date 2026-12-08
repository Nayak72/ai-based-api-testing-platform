"""Compare capture overhead and evidence completeness using identical in-process HTTP exchanges."""

import asyncio
import inspect
import json
from statistics import median
from time import perf_counter

import httpx
from bson import ObjectId

from app.db.models import RunConfig, TestCaseInDB
from app.executor.engine import TestExecutor
from app.executor.runner import RunContext


async def measure(rounds=7, cases_per_round=60):
    ctx = RunContext(ObjectId(), RunConfig(base_url_override="http://127.0.0.1:8001"))
    tc = TestCaseInDB(
        _id=ObjectId(),
        spec_id=ObjectId(),
        endpoint_id="echo",
        category="functional",
        subcategory="documented",
        title="JSON echo",
        description="Echo the submitted JSON value",
        request={"method": "POST", "path": "/echo", "query_params": {"page": 1}},
        expected={"status_code": 200},
        metadata={
            "generated_by": "deterministic",
            "generation_prompt_hash": "",
            "tokens_used": 0,
            "request_hash": "fixture",
        },
    )

    def echo(request):
        return httpx.Response(200, content=request.content, headers={"content-type": "application/json"})

    timings = []
    records = 0
    for index in range(rounds):
        transport = httpx.MockTransport(echo)
        if "transport" in inspect.signature(TestExecutor).parameters:
            executor = TestExecutor(transport=transport, max_retries=0)
        else:
            executor = TestExecutor(max_retries=0)
            await executor.client.aclose()
            executor.client = httpx.AsyncClient(transport=transport, trust_env=False)
        try:
            start = perf_counter()
            for number in range(cases_per_round):
                tc.request.body = [{}, [], False, 0, "", {"n": 1}][number % 6]
                result = await executor.execute_test_case(tc, ctx)
                assert result.status == "passed"
                prepared = getattr(result, "prepared_request", None)
                if prepared and prepared.body_evidence.body_present and "content-length" in prepared.headers:
                    records += 1
            timings.append(round((perf_counter() - start) * 1000, 3))
        finally:
            await executor.close()
    return {
        "fixture": "in-process POST /echo?page=1",
        "clients": rounds,
        "cases_per_client": cases_per_round,
        "batch_ms": timings,
        "median_batch_ms": median(timings),
        "requests": cases_per_round * rounds,
        "records_with_prepared_body_and_serialized_length": records,
        "provider_calls": 0,
    }


if __name__ == "__main__":
    print(json.dumps(asyncio.run(measure()), indent=2))
