# VulnShop V2 — Controlled OWASP API Top 10 (2023) Laboratory

> ⚠️ **WARNING**: This application contains **intentional security flaws** for research and academic demonstration purposes.
> It **MUST only run on localhost (`127.0.0.1`) or an isolated demo network** and **MUST NEVER be exposed to the internet**.

## Purpose

VulnShop V2 is an isolated FastAPI laboratory covering all **OWASP API Security Top 10 (2023)** categories with **both vulnerable endpoints and `/v2/*` compliant comparison endpoints** so assessments can measure true positives, false positives, true negatives, and false negatives.

## Running

```bash
pip install -r requirements.txt
python demo_targets/vulnshop/main.py
# OR
uvicorn main:app --host 127.0.0.1 --port 8001
```

## Synthetic Credentials (Demo Only)

| User | Password | Default Token |
|---|---|---|
| `alice` | `alice_password` | `vulnshop-alice-token-secret` |
| `bob` | `bob_password` | `vulnshop-bob-token-secret` |
| `admin` | `admin_password` | `vulnshop-admin-token-secret` |

Override tokens via environment variables (`VULNSHOP_ALICE_TOKEN`, `VULNSHOP_BOB_TOKEN`, `VULNSHOP_ADMIN_TOKEN` or legacy `ALICE_TOKEN`, `BOB_TOKEN`, `ADMIN_TOKEN`).

## OWASP API Top 10 (2023) Modules & Compliant Comparisons

| OWASP Category | Vulnerable Endpoint | Compliant Comparison | Simulated? |
|---|---|---|---|
| API1:2023 BOLA | `GET /users/{user_id}`, `GET /orders/{order_id}` | `GET /v2/users/{user_id}`, `GET /v2/orders/{order_id}` | No |
| API2:2023 Broken Auth | `POST /login` (no lockout/rate limit) | `POST /v2/login` (`429` + `X-RateLimit-Limit`) | No |
| API3:2023 BOPLA | `PATCH /users/{user_id}` (`role`), `GET /users/{user_id}` (`secret`) | `PATCH /v2/users/{user_id}`, `GET /v2/users/{user_id}` | No |
| API4:2023 Resource Consumption | `GET /products` (uncapped `limit`) | `GET /v2/products` (`limit <= 50`) | No |
| API5:2023 BFLA | `POST /admin/reset`, `GET /admin/audit` | `POST /v2/admin/reset`, `GET /v2/admin/audit` | No |
| API6:2023 Sensitive Business Flows | `POST /checkout` (negative qty, coupon reuse) | `POST /v2/checkout` (`quantity >= 1`, `409` duplicate coupon) | No |
| API7:2023 SSRF | `POST /fetch` (internal URL probe leakage) | `POST /v2/fetch` (blocks internal targets) | **Yes** |
| API8:2023 Security Misconfiguration | `GET /debug` (stack trace/headers exposed) | `GET /v2/debug` (`403 Forbidden`) | No |
| API9:2023 Improper Inventory | `GET /v1/legacy/users` (active deprecated API) | `GET /v2/legacy/users` (`410 Gone` + `Deprecation`) | No |
| API10:2023 Unsafe API Consumption | `POST /integrations/shipping-quote` (untrusted mock payload) | `POST /v2/integrations/shipping-quote` (`422` validation) | **Yes** |

## Resetting Between Demonstrations

- Call `POST /v2/admin/reset` (admin token) or `POST /admin/reset` (intentionally unguarded BFLA endpoint) to restore all synthetic users, products, orders, coupon redemptions, and login failure counters.
- Run the independent OWASP evaluation matrix from `backend/`: `python -m eval.vulnshop_security_eval`.
