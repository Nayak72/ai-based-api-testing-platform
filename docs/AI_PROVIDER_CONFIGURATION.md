# AI provider configuration

Copy `backend/.env.example` to `backend/.env`. Environment variables override that file; restart the backend after changes. `AI_ENABLED=false` uses deterministic generation without creating an LLM provider. To enable AI, set `AI_ENABLED=true`, choose `AI_PROVIDER=nim`, `openrouter`, `ollama`, or `compatible`, and supply the chosen provider's model, URL and any required key.

`AI_ENABLE_FALLBACK=false` disables provider fallback. When enabled, `AI_FALLBACK_PROVIDER` must select a different, configured provider. `AI_FAILURE_POLICY` is `deterministic` or `fail`. The old `AI_PRIMARY_PROVIDER` is accepted as a migration alias; conflicting old and new settings are rejected. Saved provider profiles do not override session configuration.

The Settings page displays sanitized active settings and can test the active provider. Session snapshots do not contain keys. Session AI calls, including provider retries and preflight, reserve calls and an estimated number of tokens before each attempt; attempt telemetry is available in the session view. Unknown usage and failed attempts retain their reservations. Provider-reported usage can exceed the estimate, in which case it is recorded and later calls are blocked; the token budget is therefore not a guaranteed provider-side spending ceiling.
