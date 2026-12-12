# Performance benchmarks

## Generation benchmark (V2.2 — Historical Simulated Baseline)

> [!NOTE]
> The table below is the historical V2.2 simulated-provider baseline. For V2.3 / V2.3.2 bounded live OpenRouter verification (`generation_benchmark_live_20261208.json` and Assessment B), see [V2_3_2_FINAL_VERIFICATION.md](V2_3_2_FINAL_VERIFICATION.md).

`backend/eval/generation_benchmark.py` runs the real generation pipeline (context building, planning retrieval, deterministic generation, shared validation, gap analysis, enhancer, generation cache, MongoDB writes through `mongomock-motor`) against the controlled ContractShop specification (`backend/eval/fixtures/contractshop.json`, 8 operations). Every configuration uses the same specification, endpoints, categories (`functional`, `edge`, `malformed`, `security`), primary identity, declared fixtures (`productId=p-1`, `orderId=o-1`) and request budget.

**The provider is simulated.** It sleeps a fixed latency per call and returns schema-valid JSON derived from the prompt. It does not report token usage, so prompt size is measured in characters and token counts are recorded as unavailable. Live inference latency, token cost and model output quality are **not verified** by these numbers.

| Config | Strategy | Total generation ms, median of 3 (min–max), 300 ms/call | Total ms, 0 ms/call | AI requests | Prompt chars | Generation retrievals / cache hits | Planning retrievals | Generated | Validated | Rejected | Duplicates | Applicable-check coverage | Executable-check coverage | Generation-cache hit rate |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | `legacy_category`, RAG off | 2,606.1 (2,567.0–2,643.2) | 463.1 | 19 | 100,236 | 0 / 0 | 0 | 65 | 34 | 31 | n/a | n/a | n/a | n/a |
| B | `deterministic_only` | 149.6 (145.6–389.0) | 150.2 | 0 | 0 | 0 / 0 | 0 | 42 | 42 | 0 | 0 | 85.71% | 90.0% | n/a |
| C | `gap_based`, RAG off | 488.8 (488.7–493.3) | 180.7 | 3 | 9,428 | 0 / 0 | 0 | 46 | 46 | 0 | 0 | 95.24% | 100.0% | 0.0 |
| D | `gap_based`, RAG on (lexical) | 614.4 (585.0–661.3) | 300.3 | 3 | 14,534 | 3 / 0 | 12 | 46 | 46 | 0 | 0 | 95.24% | 100.0% | 0.0 |
| E | D repeated, warm caches | 337.9 (333.8–340.7) | 325.1 | 0 | 0 | 3 / 3 | 12 | 42 | 46 | 0 | 0 | 95.24% | 100.0% | 1.0 |
| F | `comprehensive`, RAG on (supplementary) | 1,608.5 (1,597.3–1,610.8) | 398.8 | 9 | 50,251 | 5 / 0 | 12 | 71 | 59 | 6 | 6 | 95.24% | 100.0% | 0.0 |

Raw runs: [`generation_benchmark.json`](../backend/eval/results/generation_benchmark.json), [`generation_benchmark_zero_latency.json`](../backend/eval/results/generation_benchmark_zero_latency.json).

### Reading the results

- **Measured duration, not only call counts.** With a 300 ms simulated call, total generation time fell from 2.61 s (A) to 0.49 s (C) and 0.34 s with warm caches (E). With zero simulated latency the pipeline-only cost of every configuration is 150–460 ms on this machine (the legacy path is the slowest), so most of the reduction comes from fewer and smaller provider calls (19 → 3 requests, 100,236 → 9,428 prompt characters); its real size depends on the live provider's latency. Absolute times vary by roughly ±150 ms between runs on this shared machine.
- **Applicable-check coverage** counts validated checks over applicable checks, including the one check blocked by a missing secondary identity, so it cannot reach 100% here. **Executable-check coverage** excludes blocked checks. Configuration A predates the coverage model and records no check coverage.
- **A's rejected cases** reflect the simulator's generic legacy output, not a real model's quality.
- **Warm start (E).** The retrieval cache served all three generation retrievals and the generation cache served all three endpoints, so no provider call was made. Cached templates were re-validated and are not counted as newly generated cases (42 generated, 46 validated).
- **RAG cost (C → D).** Lexical retrieval added about 125 ms (12 planning and 3 generation retrievals, including building the index) plus 5,106 prompt characters of passages. Vector retrieval adds model-load and embedding time (see the [retrieval evaluation](RAG_PIPELINE.md#evaluation)).
- **Comprehensive (F)** requests uncovered checks first, so it reaches the same coverage as C, but makes three times as many calls (9) for 13 extra validated scenarios on covered checks. It remains opt-in.

### Reproduce

From `backend/` with the dev dependencies installed:

```bash
python -m eval.generation_benchmark --repeats 3 --latency-ms 300
python -m eval.generation_benchmark --repeats 3 --latency-ms 0 --output eval/results/generation_benchmark_zero_latency.json
```

## Evidence capture benchmark (V2.1, unchanged)

A fixed HTTPX mock echoes six JSON values from the same POST endpoint. Each implementation uses seven newly created clients and executes 60 sequential cases per client. The timer includes case execution, assertions and evidence capture; it excludes process startup, database writes, browser rendering, network transit and model calls.

| Measurement | Original revision | Revised executor |
| --- | ---: | ---: |
| HTTP exchanges | 420 | 420 |
| Median elapsed time per 60 cases | 25.749 ms | 37.079 ms |
| Results with prepared body and effective Content-Length | 0 | 420 |

The observed time increased by 11.330 ms per batch; the measured change is evidence completeness, not throughput. [Raw measurements](../backend/eval/evidence_capture_results.json). V2.2 adds one journal insert per dispatched request (a MongoDB write before `send`), which this benchmark does not include.
