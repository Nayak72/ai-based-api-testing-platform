# Evidence capture benchmark

A fixed HTTPX mock echoes six JSON values from the same POST endpoint. Each implementation uses seven newly created clients and executes 60 sequential cases per client. The timer includes case execution, assertions and evidence capture. It excludes process startup, database writes, browser rendering, network transit and model calls. The benchmark sends no requests to a real target.

| Measurement | Original revision | Revised executor |
| --- | ---: | ---: |
| HTTP exchanges | 420 | 420 |
| Median elapsed time per 60 cases | 25.749 ms | 37.079 ms |
| Results with prepared body and effective Content-Length | 0 | 420 |
| AI calls | 0 | 0 |

The observed time increased by 11.330 ms per batch. These short runs share a development machine and do not establish a throughput improvement. The primary measured change is evidence completeness. [Raw measurements](../backend/eval/evidence_capture_results.json)

## Reproduce

From the repository root with the development dependencies installed in the active Python environment, run the same harness against both revisions.

```bash
original_dir=$(mktemp -d)
git archive b84c5dbc1de4d14087ce2c9c965c706afa4dc876 backend/app | tar -x -C "$original_dir"
PYTHONPATH="$original_dir/backend" python backend/eval/evidence_capture.py
PYTHONPATH=backend python backend/eval/evidence_capture.py
```

The retrieval regression exercises five known post-run methodology categories and one unmatched category. All five lookups returned the versioned matching passage. The unmatched category returned no reference. This checks deterministic section selection. Vector-search relevance, model variability, cold/warm generation, precision, recall and F1 on reviewed target ground truth remain unmeasured. The requested five-configuration generation benchmark has no results in this release.
