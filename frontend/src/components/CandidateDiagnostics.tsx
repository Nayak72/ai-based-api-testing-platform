import type { AIRejectionDiagnostics } from '../api/endpoints'

const labels: Record<string, string> = {
  invalid_structure: 'Invalid structure', invalid_coverage_target: 'Invalid coverage target',
  invalid_scenario_intent: 'Invalid scenario intent', identity_mismatch: 'Identity mismatch',
  identity_unavailable: 'Identity unavailable', invalid_request_method: 'Invalid request method',
  invalid_expected_status: 'Invalid expected status', invalid_request_body: 'Invalid request body',
  fixture_required: 'Fixture required', unsupported_constraint: 'Unsupported constraint',
  contract_or_safety: 'Contract or safety validation',
}

export function CandidateDiagnostics({ data }: { data: AIRejectionDiagnostics }) {
  return <div className="mt-2 space-y-1 text-xs">
    <p className="font-semibold">AI candidate diagnostics</p>
    <p>Known model scenarios: {data.raw_model_scenarios} · structurally rejected: {data.structurally_rejected} · semantically rejected: {data.semantically_rejected} · not inspected: {data.uninspected_scenarios}</p>
    {Object.entries(data.reason_counts).length > 0 && <p>{Object.entries(data.reason_counts).map(([code, count]) => `${labels[code] || 'Other validation'}: ${count}`).join(' · ')}</p>}
    <p>These are aggregate diagnostics, not executable test cases.{data.unknown_responses > 0 && ` ${data.unknown_responses} failed enhancement(s) have unknown candidate counts.`}{!!data.preflight_failures && ` ${data.preflight_failures} prompt preflight failure(s) occurred before a provider call.`}{!!data.admission_failures && ` ${data.admission_failures} budget or request admission failure(s) were reported.`}</p>
  </div>
}
