import { api } from './client'

export interface AIRejectionDiagnostics {
  raw_model_scenarios: number
  structurally_rejected: number
  semantically_rejected: number
  uninspected_scenarios: number
  unknown_responses: number
  preflight_failures?: number
  admission_failures?: number
  total_rejection_count?: number
  retained_history_count?: number
  reason_counts: Record<string, number>
  history?: Array<{
    generation_job_id: string
    generation_unit_id: string
    candidate_reference: string
    safe_scenario_summary: string
    rejection_reason_code: string
    validation_summary: string
    provider: string
    model: string
    timestamp: string
  }>
}

export interface User {
  id: string
  email: string
  full_name: string | null
  is_active: boolean
  is_superuser: boolean
  created_at: string
  last_login: string | null
  ai_settings?: {
    primary_provider?: string
    default_model?: string
    openrouter_api_key?: string
    nim_api_key?: string
  }
}

export interface Spec {
  id: string
  name: string
  source_type: string
  source_format: string
  endpoints_count: number
  spec_version: string | null
  base_url: string | null
  status: string
  parse_error: string | null
  created_at: string
  updated_at: string
}

export interface SpecDetail extends Spec {
  raw_content: string
  parsed_spec: any
  auth_config: any | null
}

export interface Endpoint {
  endpoint_id: string
  method: string
  path: string
  summary: string | null
  description: string | null
  parameters: any[]
  request_body: any | null
  responses: Record<string, any>
  security: any[]
}

export interface TestCase {
  id: string
  spec_id: string
  endpoint_id: string
  session_id?: string | null
  generation_scope?: string | null
  validation_status?: string | null
  validation_errors?: string[]
  required_fixtures?: string[]
  approval_status?: string | null
  category: string
  subcategory: string
  title: string
  description: string
  request: {
    method: string
    path: string
    headers: Record<string, string>
    query_params: Record<string, any>
    body: any
    raw_body?: string | null
    json_null?: boolean
    content_type?: string | null
  }
  expected: {
    status_code: number
    response_schema: any | null
    assertions: any[]
  }
  metadata: {
    scenario_intent?: string
    testing_approach?: string
    expectation_source?: string
    safety_classification?: string
    coverage_check_ids?: string[]
    provider?: string
    model?: string
    rag_sources?: unknown[]
    depends_on?: string[]
    identity?: string
    owasp_category: string | null
    severity: string
    generated_by: string
    generation_prompt_hash: string
    tokens_used: number | null
    request_hash: string
  }
  created_at: string
}

export interface Run {
  id: string
  spec_id: string
  user_id: string
  name: string
  trigger: string
  status: string
  config: {
    concurrency: number
    timeout_seconds: number
    retry_failed: number
    categories: string[]
    base_url_override: string | null
    auth_override: any | null
  }
  summary: {
    total: number
    passed: number
    failed: number
    observed?: number
    errors: number
    skipped: number
    blocked: number
    duration_seconds: number
  }
  result_integrity: {
    status: 'valid' | 'inconsistent' | 'partially_persisted' | 'failed'
    selected_count: number
    executed_count: number
    persisted_count: number
    summary_count: number
    last_error: string | null
    reconciled_at: string | null
  }
  owasp_coverage: Array<{
    id: string
    name: string
    assessment: 'assessed' | 'partially_assessed' | 'not_assessed' | 'blocked_by_execution_policy'
    applicable_endpoints: string[]
    generated_test_cases: number
    executed_test_cases: number
    passed_checks: number
    failed_checks: number
    blocked_checks: number
    not_assessed_reason: string | null
    evidence_result_ids: string[]
  }>
  started_at: string | null
  completed_at: string | null
  created_at: string
  analysis_status?: 'pending' | 'running' | 'completed' | 'completed_with_errors' | 'partially_completed' | 'budget_exhausted' | 'provider_unavailable' | 'disabled' | 'not_required' | 'legacy_unavailable' | 'failed' | null
  evidence_review_status?: string | null
  ai_analysis_status?: string | null
  analysis_total?: number
  analysis_completed?: number
  analysis_error_count?: number
  analysis_error?: string | null
  analysis_revision?: string | null
  analysis_started_at?: string | null
  analysis_completed_at?: string | null
}

export interface BodyEvidence {
  body_present: boolean
  body_format: string
  body_content: unknown
  body_size_bytes: number | null
  body_truncated: boolean
  body_redacted: boolean
  body_unavailable_reason: string | null
}

interface RequestEvidence {
  method: string
  url?: string
  endpoint_template?: string
  headers: Record<string, string>
  query_params: Record<string, unknown>
  body_evidence: BodyEvidence
  identity_reference: string
  intent?: string
}

export interface Result {
  id: string
  run_id: string
  test_case_id: string
  endpoint_id: string
  category: string
  status: string
  planned_request: RequestEvidence | null
  prepared_request: RequestEvidence | null
  dispatch_state: string | null
  dispatch_attempted: boolean | null
  evidence_version: number
  attempt_id: string | null
  duration_ms: number | null
  attempt_history?: Array<{ id: string; status: string; created_at: string; dispatch_state?: string | null; journaled?: boolean; finalized_at?: string | null }>
  request_sent: null | {
    method: string
    url: string
    headers: Record<string, string>
    body: any
  }
  response: null | {
    body_evidence?: BodyEvidence
    status_code: number
    headers: Record<string, string>
    body: any
    body_truncated: boolean
    body_hash: string | null
    duration_ms: number
  }
  assertions: Array<{
    assertion: any
    result: boolean
    outcome?: 'passed' | 'failed' | 'not_evaluable' | null
    name?: string | null
    assertion_type?: string | null
    path?: string | null
    operator?: string | null
    expected?: any
    actual?: any
    message?: string | null
    evidence?: any
  }>
  error: string | null
  analysis?: {
    status?: string
    deterministic_assessment_status?: string
    result_ai_analysis_status?: string
    related_finding_analysis_status?: string
    run_analysis_status?: string | null
    analysis_revision?: string | null
    deterministic_summary?: string
    interpretation?: string
    assertion_summary?: { total: number; passed: number; failed: number; not_evaluable: number; invalid_definition: number }
    related_findings?: Array<any>
    ai_explanations?: Array<any>
    knowledge_references?: Array<any>
    limitations?: string[]
    analysis_error?: string | null
    generated_at?: string | null
  } | null
  llm_analysis: any | null
  retried: boolean
  attempt: number
  created_at: string
}

export interface FormatAvailability {
  available: boolean
  status: string
  reason?: string | null
}

export interface Report {
  version?: string
  analysis_revision?: string | null
  outdated?: boolean
  outdated_reason?: string | null
  fixture_privacy_version?: number | null
  privacy_compatible?: boolean
  regeneration_eligible?: boolean
  regeneration_reason?: string | null
  format_availability?: Record<string, FormatAvailability>
  formats_available?: string[]
  generation_status?: string | null
  generation_errors?: Record<string, string>
  id: string
  run_id: string
  user_id: string
  format: string
  html_path: string | null
  pdf_path: string | null
  generated_at: string
  file_size_bytes: number
}

// Auth
export const authApi = {
  login: (email: string, password: string) => api.post('/auth/login', { email, password }),
  register: (email: string, password: string, full_name?: string) => api.post('/auth/register', { email, password, full_name }),
  refresh: (refresh_token: string) => api.post('/auth/refresh', { refresh_token }),
  logout: () => api.post('/auth/logout'),
  me: () => api.get<User>('/auth/me'),
  updateMe: (data: { full_name?: string; password?: string; ai_settings?: Record<string, any> }) => api.patch<User>('/auth/me', data),
}

// Specs
export const specsApi = {
  list: (params?: { page?: number; page_size?: number; status?: string }) =>
    api.get<{ specs: Spec[]; total: number; page: number; page_size: number }>('/specs', { params }),
  upload: (file: File, data: { name: string; source_type: string; source_format: string; auth_type?: string; auth_token_env_var?: string }) => {
    const formData = new FormData()
    formData.append('file', file)
    Object.entries(data).forEach(([key, value]) => {
      if (value) formData.append(key, value)
    })
    return api.post<Spec>('/specs', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },
  get: (specId: string) => api.get<SpecDetail>(`/specs/${specId}`),
  parse: (specId: string) => api.post<Spec>(`/specs/${specId}/parse`),
  endpoints: (specId: string) => api.get<{ spec_id: string; endpoints: Endpoint[]; total: number }>(`/specs/${specId}/endpoints`),
  delete: (specId: string) => api.delete(`/specs/${specId}`),
  importFromUrl: (data: { url: string; name?: string; mode?: string }) => api.post<Spec>('/specs/from-url', data),
}

// Test Cases
export const testCasesApi = {
  generate: (specId: string, data: {
    categories?: string[]
    prompt_version?: string
    dry_run?: boolean
  }) => api.post(`/specs/${specId}/test-cases/generate`, data),
  list: (specId: string, params?: { endpoint_id?: string; category?: string; session_id?: string; generation_scope?: string; generation_source?: string; validation_status?: string; page?: number; page_size?: number }) =>
    api.get<{ test_cases: TestCase[]; total: number; page: number; page_size: number; generation_status?: string | null; generation_error?: string | null; generation_job_id?: string | null; generation_summary?: Record<string, unknown> | null; unreadable_records_on_page?: number }>(`/specs/${specId}/test-cases`, { params }),
  get: (specId: string, testCaseId: string) => api.get<TestCase>(`/specs/${specId}/test-cases/${testCaseId}`),
  update: (specId: string, testCaseId: string, data: Partial<TestCase>) => api.patch<TestCase>(`/specs/${specId}/test-cases/${testCaseId}`, data),
  editForReview: (specId: string, testCaseId: string, data: { title?: string; description?: string; request?: TestCase['request']; expected?: TestCase['expected']; metadata?: { identity?: 'primary' | 'secondary' | 'anonymous'; fixture_confirmed?: boolean; depends_on?: string[]; extract?: Array<{ name: string; path: string }> } }) =>
    api.patch<TestCase>(`/specs/${specId}/test-cases/${testCaseId}`, data),
  delete: (specId: string, testCaseId: string) => api.delete(`/specs/${specId}/test-cases/${testCaseId}`),
}

// Runs
export const runsApi = {
  create: (data: { spec_id: string; name: string; config?: any }) => api.post<Run>('/runs', data),
  list: (params?: { spec_id?: string; status?: string; page?: number; page_size?: number }) =>
    api.get<{ runs: Run[]; total: number; page: number; page_size: number }>('/runs', { params }),
  get: (runId: string) => api.get<Run>(`/runs/${runId}`),
  results: (runId: string, params?: { status?: string; category?: string; page?: number; page_size?: number }) =>
    api.get<{ results: Result[]; total: number; page: number; page_size: number }>(`/runs/${runId}/results`, { params }),
  result: (runId: string, resultId: string) => api.get<Result>(`/runs/${runId}/results/${resultId}`),
  cancel: (runId: string) => api.post<Run>(`/runs/${runId}/cancel`),
  retryFailed: (runId: string) => api.post<Run>(`/runs/${runId}/retry-failed`),
  analyze: (runId: string) => api.post(`/runs/${runId}/analyze`),
  getAnalysis: (runId: string) => api.get<RunAnalysisResponse>(`/runs/${runId}/analysis`),
  getFindings: (runId: string) => api.get<{ run_id: string; total: number; findings: Finding[]; evidence_review_status?: string | null; ai_analysis_status?: string | null; analysis_status?: string | null }>(`/runs/${runId}/findings`),
  retryAnalysis: (runId: string) => api.post(`/runs/${runId}/analysis/retry`),
  reviewFinding: (runId: string, findingId: string, decision: 'confirmed' | 'dismissed' | 'reopened', note?: string) =>
    api.post<Finding>(`/runs/${runId}/findings/${findingId}/review`, { decision, note }),
}

export interface CategoryAnalysisSummary {
  outcome_interpretation: string
  important_observations: string[]
  missing_coverage: string[]
  recommended_additional_tests: string[]
}

export interface RootCauseHypothesis {
  title: string
  hypothesis: string
  is_hypothesis: boolean
  affected_endpoints: string[]
  supporting_evidence_ids: string[]
}

export interface RemediationItem {
  priority: 'critical' | 'high' | 'medium' | 'low'
  action: string
  affected_endpoints: string[]
  rationale: string
  implementation_guidance: string
  expected_improvement: string
  verification_suggestion: string
  supporting_evidence_ids: string[]
}

export interface OwaspMatrixRow {
  owasp_category: string
  name: string
  applicable: boolean
  generated: number
  executed: number
  blocked: number
  candidate_findings: number
  confirmed_findings: number
  dismissed_findings: number
  no_issue_observed: boolean
  simulated: boolean
  status: string
}

export interface RunAnalysisResponse {
  run_id: string
  user_id: string
  session_id?: string | null
  analysis_revision?: string | null
  evidence_snapshot_hash?: string
  deterministic_summary: {
    metrics: Record<string, any>
    by_category: Record<string, any>
    owasp_matrix: OwaspMatrixRow[]
    performance: { measured_responses: number; avg_ms: number | null; p95_ms: number | null; max_ms: number | null }
    limitations: string[]
    testing_strategy?: string
    mode?: string
    endpoints_covered?: string[]
  }
  structured_ai_analysis: {
    executive_summary: string
    overall_interpretation: string
    key_observations: string[]
    functional_analysis: CategoryAnalysisSummary
    edge_analysis: CategoryAnalysisSummary
    malformed_analysis: CategoryAnalysisSummary
    security_analysis: CategoryAnalysisSummary
    authentication_authorization_analysis: string
    security_findings_summary: string
    performance_observations: string
    root_cause_hypotheses: RootCauseHypothesis[]
    remediation_recommendations: RemediationItem[]
    coverage_limitations: string[]
    recommended_followup_tests: string[]
    supporting_evidence_references: string[]
    supporting_knowledge_references: string[]
    rejected_reference_ids: string[]
  } | null
  provider?: string | null
  model?: string | null
  analysis_status: string
  evidence_review_status?: string | null
  ai_analysis_status?: string | null
  analysis_source: 'ai' | 'deterministic_fallback'
  evidence_references: string[]
  knowledge_references: string[]
  rejected_reference_ids?: string[]
  token_usage?: number | null
  generated_at?: string | null
  error_code?: string | null
  limitations: string[]
}

// Reports
export interface RetrievalActivity {
  stage: string; endpoint_id?: string; status: string; method: string; duration_ms?: number; purpose?: string
  cache_hit?: boolean | null; sources_queried?: string[]; knowledge_version?: string; warnings?: string[]; warning?: string
  passages?: Array<{ id: string; text?: string; excerpt?: string }>; references?: string[]; reused_context?: boolean
  retrieval_method?: string; fallback_from?: string; fallback_reason?: string; check_id?: string; finding_id?: string
}

export interface CoverageSummary {
  evaluated_checks: number; applicable_checks: number; executable_checks: number; blocked_checks: number
  deterministically_covered_checks: number; ai_enhanced_checks: number; validated_checks: number
  approved_checks?: number; executed_checks?: number
  baseline_check_coverage: number | null; overall_generation_coverage: number | null
  ai_enhancement_coverage: number | null; applicable_check_coverage: number | null
}

export interface CoverageEntry {
  check_id: string; endpoint_id: string; category: string; applicability_status: string; prerequisite_status: string
  reason?: string; state?: string; deterministic_case_ids?: string[]; ai_case_ids?: string[]; validated_case_ids?: string[]
}

export interface ConstraintCoverage {
  covered: number; denominator: number; percentage: number | null; enumerated_total: number
  omitted_due_to_limit: number; unsupported_targets_excluded: number; denominator_label: string; limitations: string
  entries: Array<{ endpoint_id: string; location: string; target: string; constraint: string; intent: string; case_ids: string[] }>
  suite_version?: number; suite_hash?: string; approved_case_ids?: string[]
}

export interface GenerationMetrics extends Partial<CoverageSummary> {
  strategy?: string; generated_cases?: number; validated_cases?: number | null; rejected_cases?: number | null
  validation_acceptance_rate?: number | null; duplicate_cases?: number; ai_calls?: number
  provider_metrics_source?: string; provider_attempts?: number | null; completed_provider_calls?: number | null
  failed_provider_calls?: number | null; unresolved_provider_calls?: number | null; provider_retries?: number | null
  fallback_calls?: number | null; actual_reported_tokens?: number | null; unresolved_usage_attempts?: number | null
  unresolved_token_reservations?: number | null
  retrieval_operations?: number; retrieval_cache_hits?: number; retrieval_cache_hit_rate?: number | null
  generation_cache_hits?: number; generation_cache_lookups?: number; generation_cache_hit_rate?: number | null
  tokens_total?: number | null; prompt_tokens?: number | null; completion_tokens?: number | null
  timings_ms?: Record<string, number>; baseline_unit_coverage?: number | null; validated_unit_coverage?: number | null
}

export interface Finding {
  finding_id: string; endpoint_id: string; confirmation_status?: string; title?: string; confidence_reason?: string
  finding_type?: string; classification?: string; interpretation?: string; severity?: string; category?: string; recommendation?: string
  evidence_result_ids?: string[]; supporting_case_ids?: string[]; occurrences?: number; identities?: string[]
  contract_constraint_reference?: string; observed_mismatch?: string; review_state?: string; requires_review?: boolean
  rag_sources?: Array<{ id: string; text?: string; method?: string; title?: string; section?: string }>
  recommendation_detail?: { technical_guidance: string; knowledge_method?: string }
  knowledge_activity?: RetrievalActivity[]
  ai_explanation?: { plain_language: string; technical_interpretation?: string; root_cause_hypotheses?: string[]; remediation?: string[]; limitations?: string[]; model?: string; provider?: string; note?: string }
}

export interface ReportData {
  generation_metrics?: GenerationMetrics
  retrieval_activity?: RetrievalActivity[]
  check_coverage?: { complete: boolean; summary: CoverageSummary | null; entries: CoverageEntry[] }
  constraint_coverage?: ConstraintCoverage | null
  knowledge_usage?: Record<string, Record<string, number>>
  correlation?: { findings: number; correlated_findings: number; supporting_records: number }
  interpretation_summary?: Record<string, number>
  assessment?: { generation_strategy?: string; knowledge_version?: string; configured_provider?: string; configured_model?: string; [key: string]: any }
  summary: { prepared_cases?: number; dispatched_cases?: number; responses_received?: number; total: number; passed: number; failed: number; errors: number; skipped: number; blocked: number; inconclusive: number; pass_rate: number | null; assertion_pass_rate: number | null; persisted_summary_mismatch: boolean }
  finding_summary: { confirmed: number; suspected: number; inconclusive: number; dismissed: number }
  findings: Finding[]
}

export const reportsApi = {
  generate: (runId: string, format: 'html' | 'pdf' | 'both') => api.post('/reports', { run_id: runId, format }),
  list: (params?: { page?: number; page_size?: number }) =>
    api.get<{ reports: Report[]; total: number; page: number; page_size: number }>('/reports', { params }),
  get: (reportId: string) => api.get<Report>(`/reports/${reportId}`),
  download: (reportId: string, format: 'html' | 'pdf' | 'csv') => api.get(`/reports/${reportId}/download`, { params: { format }, responseType: 'blob' }),
  getByRun: (runId: string) => api.get<Report>(`/reports/runs/${runId}`),
  snapshot: (reportId: string) => api.get<ReportData>(`/reports/${reportId}/download`, { params: { format: 'json' } }),
  exportJson: (runId: string) => api.get<ReportData>(`/reports/runs/${runId}/json`),
  exportCsv: (runId: string) => api.get(`/reports/runs/${runId}/csv`, { responseType: 'blob' }),
}

// Provider Profiles
export interface ProviderProfile {
  id: string
  name: string
  preset?: string
  provider_type?: 'openrouter' | 'nim' | 'ollama' | 'lmstudio' | 'llamacpp' | 'openai_compatible'
  base_url: string
  model: string
  default_model?: string
  has_key: boolean
  is_default?: boolean
  created_at: string
}

export interface ProvidersListResponse {
  providers: ProviderProfile[]
}

export interface ProviderPreset {
  name: string
  default_base_url: string
  default_model: string
  requires_key: boolean
}

export const providersApi = {
  effectiveConfig: () => api.get<Record<string, unknown>>('/providers/effective-config'),
  active: () => api.get<{ enabled: boolean; provider: string | null; model: string | null; inference: string | null; key_configured: boolean; fallback_enabled: boolean; fallback_provider: string | null; timeout: number; failure_policy: string; health: string; last_success: string | null }>('/providers/active'),
  testActive: () => api.post<{ ok: boolean; provider: string; model: string; latency_ms?: number; error?: string }>('/providers/active/test'),
  list: () => api.get<ProvidersListResponse>('/providers'),
  create: (data: { name: string; provider_type: string; base_url: string; default_model: string; api_key?: string }) =>
    api.post<ProviderProfile>('/providers', data),
  update: (id: string, data: Partial<{ name: string; base_url: string; default_model: string; api_key?: string; is_active: boolean }>) =>
    api.patch<ProviderProfile>(`/providers/${id}`, data),
  delete: (id: string) => api.delete(`/providers/${id}`),
  test: (id: string) => api.post<{ ok: boolean; message: string; latency_ms?: number }>(`/providers/${id}/test`),
  presets: () => api.get<{ presets: Record<string, ProviderPreset> }>('/providers/presets'),
  ollamaModels: (baseUrl?: string) => api.get<{ models: string[] }>('/providers/ollama/models', { params: { base_url: baseUrl } }),
}

// Catalog
export interface CatalogItem {
  id: string
  version?: string
  spec_hash?: string
  demo_preset?: string
  name: string
  notes?: string
  description?: string
  base_url: string
  bundled_spec_path?: string
  auth?: string
  auth_type?: string
  categories?: string[]
  tags?: string[]
}

export const catalogApi = {
  list: () => api.get<{ entries: CatalogItem[] }>('/catalog'),
  import: (catalogId: string) =>
    api.post<{ spec_id: string; name: string; base_url: string; catalog_id?: string; catalog_version?: string; spec_hash?: string; demo_preset?: string; reused?: boolean }>(`/catalog/${catalogId}/import`),
}

// Sessions & Agent Events
export interface AICall {
  id: string
  stage: string
  requested_provider: string
  actual_provider: string
  requested_model: string
  actual_model: string | null
  retry_count: number
  fallback: boolean
  duration_ms: number | null
  tokens_used: number | null
  error_category: string | null
  status: string
}

export interface Session {
  id: string
  spec_id: string
  user_id: string
  name: string
  status: 'pending' | 'waiting_approval' | 'running' | 'completed' | 'completed_with_errors' | 'failed' | 'cancelled' | 'interrupted'
  ai_usage?: { attempts?: number; actual_tokens?: number; reserved_tokens?: number; unknown_usage_attempts?: number }
  current_stage?: 'ingest' | 'plan' | 'generate' | 'execute' | 'triage' | 'report'
  heartbeat_at?: string
  plan_version: number
  suite_version?: number
  waiting_reason?: string | null
  stages?: Record<string, {
    status: 'pending' | 'running' | 'waiting' | 'completed' | 'completed_with_errors' | 'failed' | 'skipped' | 'cancelled'
    started_at?: string | null
    finished_at?: string | null
    progress?: { done: number; total: number; failed: number; passed?: number; errors?: number }
    error?: string | null
  }>
  provider_health?: Record<string, { ok: boolean; error?: string; model?: string; canary?: { ok: boolean; error?: string; latency_ms?: number } }>
  mode: 'local' | 'online'
  testing_strategy?: 'contract' | 'exploratory' | 'hybrid'
  demo_preset?: 'vulnshop' | null
  include_auth_demo?: boolean
  identity_readiness?: { primary: boolean; secondary: boolean; admin: boolean; anonymous: boolean }
  fixture_readiness?: { configured_names: string[]; count: number }
  base_url?: string
  auth_type?: string
  provider_profile_id?: string
  categories?: string[]
  intensity: string
  agentic: boolean
  waiting_human?: boolean
  plan?: {
    endpoints: Array<{
      endpoint_id: string
      method: string
      path: string
      categories: string[]
      priority: string
      needs_auth: boolean
      blocked_checks?: number
      depends_on?: string[]
      checks?: Array<{ check_id: string; category: string; status: string; reason: string; required_fixtures: string[]; required_identity: string; knowledge_refs?: string[] }>
    }>
    knowledge?: Record<string, { status: string; method: string; references: Array<{ id: string; title?: string; section?: string; excerpt?: string }> }>
    estimated_work?: { endpoints: number; estimated_cases: number; blocked_checks: number }
    planning_metrics?: { planning_ms: number; retrieval_ms: number; retrieval_operations: number; retrieval_cache_hits: number }
  }
  generation_metrics?: GenerationMetrics | null
  generation_strategy?: string
  run_id?: string
  error?: string
  created_at: string
  updated_at: string
}

export interface AgentEvent {
  type: 'stage_update' | 'log'
  event_id?: string
  session_id: string
  agent: string
  step: string
  status: 'started' | 'progress' | 'completed' | 'completed_with_errors' | 'failed' | 'waiting_human'
  message: string
  ts: string
  data?: any
  tokens?: number | null
  latency_ms?: number
  provider?: string
  model?: string
  rag_used?: boolean
  rag_sources?: any[]
  repairs_used?: number
}

export const sessionsApi = {
  create: (data: {
    spec_id: string
    name: string
    mode?: string
    base_url?: string
    auth_type?: string
    auth_token?: string
    secondary_auth_type?: string
    secondary_auth_token?: string
    provider_profile_id?: string
    categories?: string[]
    intensity?: 'safe' | 'standard' | 'aggressive'
    testing_strategy?: 'contract' | 'exploratory' | 'hybrid'
    demo_preset?: 'vulnshop'
    include_auth_demo?: boolean
    force_deterministic?: boolean
    owned_host_attestation?: boolean
    agentic?: true
    path_fixtures?: Record<string, string>
  }) => api.post<{ session_id: string; id: string; status: string }>('/sessions', data),
  list: (params?: { page?: number; page_size?: number }) =>
    api.get<{ sessions: Session[]; total: number; page: number; page_size: number }>('/sessions', { params }),
  get: (sessionId: string) => api.get<Session>(`/sessions/${sessionId}`),
  aiCalls: (sessionId: string) => api.get<{ calls: AICall[]; total: number; usage: Record<string, number> }>(`/sessions/${sessionId}/ai-calls`, { params: { page_size: 10 } }),
  approvePlan: (sessionId: string, approved: boolean, plan_version: number, modified_plan?: any[]) =>
    api.post(`/sessions/${sessionId}/approve-plan`, { approved, plan_version, modified_plan }),
  suite: (sessionId: string) => api.get<{
    suite_version: number
    cases: Array<{ id: string; title: string; category: string; subcategory?: string; endpoint_id: string; request: any; expected: any; metadata: any; execution_eligible: boolean; validation_errors: string[]; validation_warnings?: string[]; requires_fixture?: boolean }>
    coverage?: { summary: CoverageSummary | null; entries: CoverageEntry[]; complete: boolean; categories?: Record<string, any> }
    constraint_coverage?: ConstraintCoverage
    generation_metrics?: GenerationMetrics | null
    ai_rejection_diagnostics?: AIRejectionDiagnostics | null
  }>(`/sessions/${sessionId}/suite`),
  approveSuite: (sessionId: string, suite_version: number, test_case_ids: string[]) =>
    api.post(`/sessions/${sessionId}/approve-suite`, { suite_version, test_case_ids }),
  regenerateSuite: (sessionId: string, suite_version: number, endpoint_id: string, category: string, bypass_cache: boolean) =>
    api.post(`/sessions/${sessionId}/regenerate-suite`, { suite_version, endpoint_id, category, bypass_cache, authorize: true }),
  retryGeneration: (sessionId: string, data: { mode: 'failed_categories' | 'endpoint' | 'missing_checks' | 'deterministic_fallback'; endpoint_id?: string; categories?: string[]; check_ids?: string[]; bypass_cache?: boolean }) =>
    api.post(`/sessions/${sessionId}/retry-generation`, data),
  configurePrerequisites: (sessionId: string, data: { path_fixtures?: Record<string, string>; auth_type?: 'bearer' | 'api_key'; auth_token?: string; secondary_auth_type?: 'bearer' | 'api_key'; secondary_auth_token?: string; retry_missing?: boolean }) =>
    api.post(`/sessions/${sessionId}/configure-prerequisites`, data),
  provideAuth: (sessionId: string, token: string) =>
    api.post(`/sessions/${sessionId}/provide-auth`, { token }),
  cancel: (sessionId: string) => api.post(`/sessions/${sessionId}/cancel`),
  retryStage: (sessionId: string, stage: 'generate' | 'report' = 'generate', only_failed = true) =>
    api.post(`/sessions/${sessionId}/retry-stage`, { stage, only_failed }),
  continuePartial: (sessionId: string) => api.post(`/sessions/${sessionId}/continue-partial`),
}

// Knowledge Base
export interface KBStatus {
  corpus?: { documents: number | null; chunks: number | null; collections: Record<string, number> }
  indexing?: { status: string; started_at?: string | null; completed_at?: string | null; report?: unknown; error?: string | null; total_documents?: number | null; processed_documents?: number; failed_documents?: number; current_document?: string | null }
  vector_state?: string
  embedding_error?: string | null
  dependency_preflight?: { discoverable: Record<string, boolean>; missing: string[]; message?: string | null; scope: string }
  owasp_count: number | null
  http_kb_count: number | null
  spec_chunks_count: number | null
  total: number | null
  rag_enabled?: boolean
  embedding_provider?: string
  embedding_model?: string | null
  knowledge_version?: string | null
  corpus_content_version?: string | null
  chunking_configuration_version?: string | null
  embedding_configuration_version?: string | null
  vector_index_version?: string | null
  indexed_knowledge_version?: string | null
  index_current?: boolean
  configured_retrieval_mode?: string
  effective_retrieval_mode?: string
  dependency_availability?: Record<string, boolean>
  dependency_import_status?: Record<string, string>
  embedding_model_lifecycle?: string
  vector_store_availability?: string
  vector_index_freshness?: string
  lexical_index_availability?: string
  overall_retrieval_readiness?: string
  actionable_warnings?: string[]
  lexical_fallback_enabled?: boolean
  collection_errors?: Record<string, string>
  manifest?: { documents: number; chunks: number; statuses: Record<string, number>; updated_at?: string | null }
  cache?: { entries: number; hits: number; misses: number; hit_rate: number | null }
}

export interface KBSearchResponse {
  query: string; status: string; method: string; knowledge_version?: string | null; cache_hit?: boolean | null
  duration_ms?: number; warnings?: string[]
  results: Array<{ id: string; collection: string; text: string; score: number; vector_similarity?: number | null; lexical_score?: number | null; metadata: any }>
}

export const kbApi = {
  status: () => api.get<KBStatus>('/kb/status'),
  reindex: () => api.post<{ status: string }>('/kb/reindex'),
  search: (q: string, specId?: string, limit?: number) =>
    api.get<KBSearchResponse>('/kb/search', { params: { q, spec_id: specId, limit } }),
}

// Quick Test
export interface QuickTestRequest {
  url: string
  method: string
  headers?: Record<string, string>
  query_params?: Record<string, string>
  body?: any
  auth_type?: string
  auth_token?: string
  mode?: string
  timeout_seconds?: number
}

export interface QuickTestResponse {
  status_code: number
  headers: Record<string, string>
  body: any
  body_truncated: boolean
  duration_ms: number
  error?: string | null
}

export const quickTestApi = {
  test: (data: QuickTestRequest) => api.post<QuickTestResponse>('/quick-test', data),
}
