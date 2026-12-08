"""A controlled MockTransport handler; no listening socket or external requests."""
import httpx


def handle(request: httpx.Request) -> httpx.Response:
    scenario = request.url.path.rsplit("/", 1)[-1]
    if scenario == "transport_failure":
        raise httpx.ConnectError("controlled transport failure", request=request)
    if scenario == "accepted":
        return httpx.Response(202, json={"job": "job-1"})
    if scenario == "empty":
        return httpx.Response(204)
    if scenario == "validation":
        return httpx.Response(422, json={"detail": "invalid"})
    if scenario == "incomplete_body":
        return httpx.Response(200, content=b"{", headers={"Content-Type": "application/json", "X-Trace-Id": "trace-1"})
    record = {"name": "Paper", "state": "open", "score": 2, "comment": None}
    if scenario == "bad_type":
        record["score"] = "2"
    elif scenario == "bad_enum":
        record["state"] = "unknown"
    elif scenario == "bad_number":
        record["score"] = -1
    elif scenario == "bad_string":
        record["name"] = "x"
    elif scenario == "bad_null":
        record["name"] = None
    headers = {} if scenario == "missing_header" else {"X-Trace-Id": "trace-1"}
    return httpx.Response(200, json={"record": record}, headers=headers)
