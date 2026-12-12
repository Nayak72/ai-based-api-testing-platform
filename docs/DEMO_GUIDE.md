# Controlled demo

Use the native setup in [RUN_GUIDE.md](../RUN_GUIDE.md). Start MongoDB, the backend, the frontend and the intentionally vulnerable VulnShop bound to loopback. Import its actual specification, create a local session, review the endpoint plan, inspect the generated cases and explicitly approve eligible cases. Inspect persisted request, response and assertion evidence before drawing a conclusion.

Explain that deterministic cases come from the contract, AI and general knowledge retrieval are optional, and the user controls the selected executable suite. Missing fixtures and inconclusive findings are expected limitations. Do not claim that a particular vulnerability was detected unless collected evidence supports it. Stop the demo target when finished; do not expose it publicly.


## Verify the evidence lifecycle

Use a read-only functional assessment of the bundled health endpoint. Approve the plan and select only `GET /public/health` at suite review. Open its result and inspect the prepared URL, automatic headers, explicit body state, response and elapsed time. Generate two reports for the same run. Each gets a separate ID and versioned files. The earlier JSON snapshot and target request count should stay the same. Note that historical reports predating `fixture_privacy_version=2` require regeneration to download a protected copy.

The opt-in integration test automates these checks using a temporary database on the supplied loopback MongoDB instance. From the backend directory, set the ports to those of the two running local services.

```bash
COE_RUN_LOCAL_INTEGRATION=1 COE_LOCAL_MONGO_URI=mongodb://127.0.0.1:27017 COE_LOCAL_TARGET=http://127.0.0.1:8001 python -m pytest -q tests/test_real_local_lifecycle.py
```
