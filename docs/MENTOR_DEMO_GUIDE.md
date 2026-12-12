# Mentor Demonstration Guide — AI-Based API Testing Platform V3.0

This reproducible guide walks through demonstrating all V3.0 capabilities using the isolated local VulnShop V2 laboratory (covering OWASP API Security Top 10 2023 alongside compliant `/v2/*` comparison endpoints).

> **Safety Notice**: VulnShop contains deliberate demonstration vulnerabilities and binds strictly to loopback (`127.0.0.1:8001` or Docker internal `http://vulnshop:8001`). Never expose it to a public interface.

---

## 1. Prerequisites & Configuration Profiles

Choose one AI configuration profile in `backend/.env` (no paid subscription is mandatory):

1. **Deterministic-Only (Zero external LLM dependency)**:
   ```ini
   AI_ENABLED=false
   AI_GENERATION_STRATEGY=gap_based
   ```
2. **Local AI with Ollama**:
   ```ini
   AI_ENABLED=true
   AI_PROVIDER=ollama
   LOCAL_LLM_BASE_URL=http://localhost:11434/v1
   LOCAL_LLM_MODEL=qwen2.5:7b-instruct
   ```
3. **Cloud AI (NVIDIA NIM / OpenRouter / OpenAI-Compatible)**:
   ```ini
   AI_ENABLED=true
   AI_PROVIDER=nim
   NIM_API_KEY=<your-key>
   NIM_DEFAULT_MODEL=nvidia/nemotron-3.5-lightning-30b-a3b
   AI_FAILURE_POLICY=deterministic
   ```
4. **Controlled VulnShop Preset**:
   Configured automatically by `backend/app/config.py`:
   ```ini
   VULNSHOP_BASE_URL=http://127.0.0.1:8001
   ```
   Synthetic identities (`alice`, `bob`, `admin`) and non-secret resource fixtures (`user_id=1`, `order_id=101`, `product_id=1`) are injected server-side without ever exposing raw tokens to the browser or AI prompts.

---

## 2. Startup Commands

Open three terminals from the repository root:

```bash
# Terminal 1 — Start MongoDB (or use Docker Compose)
docker compose up -d mongo

# Terminal 2 — Start VulnShop V2 OWASP Laboratory (loopback only)
cd demo_targets/vulnshop
../../backend/.venv312/bin/python main.py

# Terminal 3 — Start Platform Backend & Frontend
cd backend && .venv312/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
cd frontend && npm run dev
```

Or via Docker Compose (`vulnshop` is bound strictly to `127.0.0.1:8001` and reached by the backend container over `http://vulnshop:8001`):
```bash
docker compose up --build
```

---

## 3. End-to-End Mentor Demonstration Flow

### Step A — Automatic VulnShop Setup (6-Stage New Session Wizard)
1. Open the frontend at `http://localhost:5173` and click **New Session**.
2. **Stage 1 (Target)**: Select **VulnShop V2 OWASP Lab**.
3. **Stage 2 (API Config)**: Observe automatic versioned/hash-verified VulnShop V2 selection and loopback target address (`http://127.0.0.1:8001`).
4. **Stage 3 (Auth & Fixtures)**: Point out that **Primary (Alice)**, **Secondary (Bob)**, **Admin**, and **Anonymous** identities and resource fixtures are automatically provisioned on the backend with zero raw secrets visible in the UI. Leave **"Include OWASP API2 authentication checks"** unchecked for the standard workflow (or check it to demonstrate `POST /login` vs `POST /v2/login` lockout/rate limiting).
5. **Stage 4 (Test Strategy)**: Keep all 4 categories selected (`Functional`, `Edge`, `Malformed`, `Security`) and **Hybrid** strategy.
6. **Stage 5 (AI Setup)** & **Stage 6 (Review & Start)**: Review provider readiness + deterministic fallback readiness and click **Start Assessment Session**.

### Step B — Multi-Category Hybrid Generation & Recovery
1. Review the planned endpoint scope and approve the plan in the modal.
2. Observe the **Category-Level Generation Matrix** updating across `Functional`, `Edge`, `Malformed`, and `Security` (no functional-only starvation; no missing categories silently dropped).
3. *(Optional Failure Recovery Demo)*: If testing with an invalid or rate-limited AI key (`AI_FAILURE_POLICY=deterministic`), verify that deterministic baseline cases remain intact, switch via **Partial Generation Recovery Workspace** (`Retry Failed Categories`, `Switch to Deterministic Fallback`, or `Configure Missing Fixtures`) inside the same session without restarting.

### Step C — Suite Review & Controlled Execution
1. Filter the generated suite by **Category**, **Endpoint**, **Validation State**, or **Generation Source** (`deterministic` / `ai` / `cache`).
2. Expand any malformed or edge payload to show contract vs exploratory expectation provenance (e.g., raw malformed JSON, path parameter type mutations, empty body probes).
3. Approve the immutable suite revision to execute read-only cases first, mutations second, and resets last.

### Step D — Evidence-Backed OWASP Assessment & AI Post-Execution Analysis
1. Open the completed run workspace (`/runs/<run_id>`) and click **Analyze**.
2. Inspect the **AI Analysis** tab:
   - **Header & Lifecycle**: Distinguishes `evidence_review_status` (`completed`) from `ai_analysis_status` (`completed` vs `provider_unavailable` / `budget_exhausted` / `disabled`), plus `AI-Generated` vs `Deterministic Evidence Fallback` badge.
   - **Executive Summary & Metrics**: Separates passed, failed, exploratory `observed`, blocked, and security candidate counts.
   - **Category Breakdown & Finding Cards**: Confirm or dismiss candidate findings (`Confirm` / `Dismiss`) — human decisions survive reanalysis (`Retry Incomplete` / `Reanalyze`).
   - **10-Category OWASP Coverage Matrix**: Shows all 10 categories (`API1:2023`–`API10:2023`), simulated indicators (`API7`, `API10`), and comparison compliance on `/v2/*` routes.
   - **Remediation Roadmap**: Prioritized actions grounded strictly in validated evidence IDs.

### Step E — Report Generation & Revision Sync
1. Click **Report** -> generate `HTML + PDF + JSON + CSV`.
2. Download PDF, HTML, JSON, or **Download CSV**. If you run **Reanalyze** later, observe the **Outdated Report** warning offering one-click regeneration synced to the new `analysis_revision`.

---

## 4. Reproducible Automated Evaluation Command

From `backend/`, run the independent confusion-matrix evaluator (opens `GROUND_TRUTH.json` only after execution & classification finish):
```bash
.venv312/bin/python -m eval.vulnshop_security_eval
```
