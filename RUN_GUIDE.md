# Local run guide

This guide covers native local execution of V2.3.2. See [V2_3_2_FINAL_VERIFICATION.md](docs/V2_3_2_FINAL_VERIFICATION.md) for the authoritative verification record, [V2_3_MONGO_MIGRATION.md](docs/V2_3_MONGO_MIGRATION.md) for MongoDB migration steps, and [known limitations](docs/KNOWN_LIMITATIONS.md).

## Quick start on Windows (PowerShell)

Verified with Python 3.11 and Node 26 on Windows 11. Start MongoDB separately. The first block starts at the repository root and leaves you in `backend` with the virtual environment active.

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item -Path .env.example -Destination .env -ErrorAction SilentlyContinue
python -c "import secrets; print(secrets.token_urlsafe(48))"
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Put the two printed values in `SECRET_KEY` and `SECRETS_ENCRYPTION_KEY` in `backend\.env`. Choose the AI and retrieval switches independently:

| Mode | `backend\.env` |
| --- | --- |
| deterministic, no retrieval | `AI_ENABLED=false`, `RAG_ENABLED=false` |
| deterministic + lexical retrieval (no downloads) | `AI_ENABLED=false`, `RAG_ENABLED=true`, `EMBEDDING_PROVIDER=none` |
| cloud AI (NIM) + local embeddings | `AI_ENABLED=true`, `AI_PROVIDER=nim`, `NIM_API_KEY`, `NIM_DEFAULT_MODEL`, `RAG_ENABLED=true`, `EMBEDDING_PROVIDER=sentence_transformers` |
| OpenRouter | `AI_PROVIDER=openrouter`, `OPENROUTER_API_KEY`, `OPENROUTER_DEFAULT_MODEL` |
| local Ollama | `AI_PROVIDER=ollama`, `LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL` |

Selecting a cloud provider never contacts Ollama; selecting Ollama never contacts a cloud provider unless `AI_ENABLE_FALLBACK=true`. For vector retrieval install the optional extra and index the knowledge base (re-running only embeds changed documents):

```powershell
python -m pip install -e ".[rag]"
python -m app.rag.ingest_kb
```

Start the backend from `backend` (virtual environment active), then the frontend from the repository root in a second terminal:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
cd frontend
npm ci
npm run dev
```

Tests, build and evaluations (from `backend` with the virtual environment active; the VulnShop reproduction test is opt-in):

```powershell
python -m pytest -q --ignore=tests/test_vulnshop_demo.py
```

```powershell
python -m eval.retrieval_eval
```

```powershell
python -m eval.generation_benchmark --repeats 3 --latency-ms 300
```

```powershell
python -m eval.accuracy_eval
```

```powershell
cd ..rontend
npm run build
```

The original POSIX instructions follow.

## Prerequisites

Install Python 3.12, Node.js and npm, and MongoDB. Python 3.12 is the recommended interpreter for both the core application and optional RAG dependencies. Python 3.15 currently lacks compatible ONNX Runtime packages needed by ChromaDB. WeasyPrint may require platform-specific system libraries. Start a local MongoDB service separately.

## Backend

From the repository root:

```bash
cd backend
python3.12 -m venv .venv312
source .venv312/bin/activate
python -m pip install -e '.[dev]'
```

Copy `.env.example` to `.env` only if you do not already have a `backend/.env`: `cp -n .env.example .env`. The Python-version-specific `.venv312` directory avoids modifying your existing `.venv`. Use `python --version` to confirm the active interpreter and `python -m pip --version` to confirm pip belongs to that environment. If Python 3.12 is not installed, install it using your operating system's package manager before creating the environment.

Edit `backend/.env`. The example starts in deterministic mode (`AI_ENABLED=false`). To use AI, set `AI_ENABLED=true`, select `AI_PROVIDER` (`nim`, `openrouter`, `ollama`, or `compatible`) and configure that provider's model, URL and credentials. Set `AI_ENABLE_FALLBACK=true` and a different `AI_FALLBACK_PROVIDER` only when a second provider is intended. Generate a signing key and Fernet key before using the application:

`MAX_ACTIVE_SESSIONS` limits concurrent pipeline workers in the supported single-backend process (default `1`). Additional workers wait for a slot; sessions awaiting human review do not hold one. Run one backend process because the limit and worker coordination are process-local.

```bash
python -c 'import secrets; print(secrets.token_urlsafe(48))'
python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
```

Put the values in `SECRET_KEY` and `SECRETS_ENCRYPTION_KEY`, respectively. Environment variables override `backend/.env`; restart the backend after changing the file. A conflicting legacy `AI_PRIMARY_PROVIDER` causes a configuration error. The root `.env.example` is for optional Compose setup, not native backend configuration. Existing sessions without the new configuration snapshot must be recreated.

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## Frontend

In another terminal from the repository root:

```bash
cd frontend
npm ci
npm run dev
```

Open the Vite URL printed in the terminal. For the production build, run `npm run build`.

## Local demonstration target

VulnShop is intentionally vulnerable. Keep it bound to loopback and never deploy it publicly.

```bash
cd demo_targets/vulnshop
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8001
```

Consult `demo_targets/vulnshop/README.md` for its current fixture behavior. Do not assume the platform detects any particular issue: inspect actual requests, assertions and responses.

For a session, review the plan, then review and approve the generated eligible cases. In suite review, edit case metadata to attest to literal fixture IDs or declare dependencies and scalar extractions from earlier successful responses. A fixture attestation is your confirmation, not automatic verification. A failed report stage can be retried from saved results without rerunning requests. Manual run creation and retry of prior runs are temporarily disabled until they use equivalent approval, evidence and budget controls. Online security tests and private targets require authorization attestation.

No per-host list is required. Select online mode for public targets and local mode for local or private targets. Online security testing and private network targets require the authorization checkbox.

Local hostnames, including `host.docker.internal`, are checked against their resolved addresses. If a hostname resolves to a private address, attestation is required; reserved and mixed public/private addresses are blocked.

If an edit is interrupted while its database write is in flight, its outcome may be unknown and the suite remains blocked from approval. Create a new session in that case. Existing generated report files must be regenerated to benefit from later evidence-redaction improvements.

Retrieval is optional and independent of AI. `RAG_ENABLED=true` with `EMBEDDING_PROVIDER=none` uses BM25 lexical retrieval with no extra packages. For vector retrieval install `python -m pip install -e '.[rag]'` (ChromaDB, Sentence Transformers; the embedding model is downloaded on first use) and index with `python -m app.rag.ingest_kb` (`--rebuild` forces a full rebuild). When the model or index is unavailable, retrieval falls back to lexical and is labelled as such (`RAG_LEXICAL_FALLBACK_ENABLED`). Private specification retrieval is opt-in (`RAG_SPEC_CONTEXT_ENABLED=true`) and owner-scoped.

## Tests and evaluation

```bash
cd backend
source .venv312/bin/activate
python -m pytest
```

An opt-in lifecycle check can exercise a separately started, isolated local MongoDB and VulnShop server. It creates and drops a randomly named test database and sends one reviewed read-only request to the demo:

```bash
COE_RUN_LOCAL_INTEGRATION=1 \
COE_LOCAL_MONGO_URI=mongodb://127.0.0.1:27017 \
COE_LOCAL_TARGET=http://127.0.0.1:8001 \
python -m pytest -q tests/test_real_local_lifecycle.py
```

Use a MongoDB instance dedicated to this check. The test accepts numeric loopback addresses only; it does not start or stop the services itself.

V2.2 adds lifecycle evaluations: `python -m eval.retrieval_eval`, `python -m eval.generation_benchmark` and `python -m eval.accuracy_eval` (results in `backend/eval/results/`). The older `eval/run_eval.py` utility remains an offline scorer; it does not launch an assessment or verify that its scope was exercised. Supply a JSON array of explicitly classified findings, with `category: "security"`, `confirmation_status` and stable `finding_id` or `ground_truth_id` fields:

```bash
python eval/run_eval.py /path/to/findings.json
```

The output reports matching and unmatched identifiers, marks scope as unverified, and leaves false positives, false negatives, precision, recall and F1 undefined. A full lifecycle benchmark with comparable deterministic, hybrid and RAG runs remains to be implemented.
