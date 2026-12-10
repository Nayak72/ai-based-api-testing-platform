import { useState, useEffect, useCallback, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AssessmentEvidence } from '../components/AssessmentEvidence'
import { CandidateDiagnostics } from '../components/CandidateDiagnostics'
import { useParams, Link } from 'react-router-dom'
import { Card, Button, Modal } from '../components/ui'
import { reportsApi, sessionsApi, testCasesApi, AICall, Session } from '../api/endpoints'
import { useSSE } from '../hooks/useSSE'
import {
  Cpu,
  CheckCircle,
  WarningCircle,
  XCircle,
  Clock,
  ShieldCheck,
  FileText,
  ThumbsUp,
  ThumbsDown,
  Lightning,
} from '@phosphor-icons/react'
import toast from 'react-hot-toast'

const AGENT_STEPS = [
  { id: 'ingest', stage: 'ingest', name: 'Specification import', desc: 'Parses the specification and identifies operations' },
  { id: 'planner', stage: 'plan', name: 'Test Planner', desc: 'Generates endpoint coverage strategy and awaits approval' },
  { id: 'generator', stage: 'generate', name: 'Test Generator', desc: 'Synthesizes targeted test payloads with schema validation' },
  { id: 'executor', stage: 'execute', name: 'Execution Engine', desc: 'Dispatches requests with rate limits and assertion checks' },
  { id: 'triage', stage: 'triage', name: 'Triage Agent', desc: 'Reviews persisted observations against available contract evidence' },
  { id: 'reporter', stage: 'report', name: 'Reporter Agent', desc: 'Exports the evidence snapshot to HTML, JSON and PDF' },
]

export function SessionDetail() {
  const { id } = useParams<{ id: string }>()
  const activeId = useRef(id)
  activeId.current = id
  const [session, setSession] = useState<Session | null>(null)
  const sessionStatus = session?.status
  const evidence = useQuery({ queryKey: ['session-evidence', session?.run_id, sessionStatus],
    queryFn: () => reportsApi.exportJson(session!.run_id!),
    enabled: !!session?.run_id && ['completed', 'completed_with_errors', 'cancelled'].includes(sessionStatus || '') })
  const [planModalOpen, setPlanModalOpen] = useState(false)
  const [approving, setApproving] = useState(false)
  const [dismissedVersion, setDismissedVersion] = useState<number | null>(null)
  const [suite, setSuite] = useState<Awaited<ReturnType<typeof sessionsApi.suite>>['data'] | null>(null)
  const [selectedCases, setSelectedCases] = useState<string[]>([])
  const [approvalErrors, setApprovalErrors] = useState<Record<string, string[]>>({})
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editText, setEditText] = useState('')
  const [savingCase, setSavingCase] = useState(false)
  const [regenerationUnit, setRegenerationUnit] = useState('')
  const [bypassCache, setBypassCache] = useState(true)
  const [regenerating, setRegenerating] = useState(false)
  const [aiCalls, setAiCalls] = useState<AICall[]>([])

  const fetchSession = useCallback(async () => {
    if (!id) return
    try {
      const res = await sessionsApi.get(id)
      if (activeId.current !== id) return
      setSession(res.data)
      void sessionsApi.aiCalls(id).then(({ data }) => { if (activeId.current === id) setAiCalls(data.calls) }).catch(() => { if (activeId.current === id) setAiCalls([]) })
      if ((res.data.status === 'waiting_approval' || res.data.waiting_human)
        && res.data.waiting_reason === 'plan_approval'
        && dismissedVersion !== res.data.plan_version) {
        setPlanModalOpen(true)
      }
    } catch {
      toast.error('Failed to load session')
    }
  }, [id, dismissedVersion])

  useEffect(() => {
    if (!id || session?.waiting_reason !== 'suite_approval') return
    sessionsApi.suite(id).then(({ data }) => {
      setSuite(data)
      setSelectedCases(data.cases.filter((item) => item.execution_eligible).map((item) => item.id))
      setApprovalErrors({})
    }).catch(() => toast.error('Could not load the generated suite'))
  }, [id, session?.waiting_reason, session?.suite_version])

  const handleApproveSuite = async () => {
    if (!id || !suite) return
    setApproving(true)
    try {
      await sessionsApi.approveSuite(id, suite.suite_version, selectedCases)
      toast.success('Selected tests approved')
      await fetchSession()
    } catch (err: any) {
      const detail = err.response?.data?.detail
      if (detail?.cases && typeof detail.cases === 'object') setApprovalErrors(detail.cases)
      toast.error(typeof detail === 'string' ? detail : detail?.message || 'Suite approval failed; refresh and review the selected cases')
    } finally { setApproving(false) }
  }

  const handleRegenerate = async () => {
    if (!id || !suite || !regenerationUnit) return
    const [endpointId, category] = JSON.parse(regenerationUnit) as [string, string]
    setRegenerating(true)
    try {
      await sessionsApi.regenerateSuite(id, suite.suite_version, endpointId, category, bypassCache)
      toast.success('Regeneration started; review the updated suite before approval')
      await fetchSession()
    } catch (err: any) {
      toast.error(typeof err.response?.data?.detail === 'string' ? err.response.data.detail : 'Could not start regeneration')
    } finally { setRegenerating(false) }
  }

  const saveCase = async () => {
    if (!session?.spec_id || !editingId || !id) return
    setSavingCase(true)
    try {
      const payload = JSON.parse(editText)
      await testCasesApi.editForReview(session.spec_id, editingId, payload)
      const { data } = await sessionsApi.suite(id)
      setSuite(data)
      const eligible = new Set(data.cases.filter((item) => item.execution_eligible).map((item) => item.id))
      setSelectedCases((previous) => previous.filter((caseId) => eligible.has(caseId)))
      setApprovalErrors({})
      setEditingId(null)
      toast.success('Case saved and revalidated; review the updated suite')
      await fetchSession()
    } catch (err: any) {
      toast.error(err instanceof SyntaxError ? 'Enter valid JSON' : typeof err.response?.data?.detail === 'string' ? err.response.data.detail : 'Could not save case')
    } finally { setSavingCase(false) }
  }

  useEffect(() => {
    fetchSession()
  }, [fetchSession])

  // Session status is persisted separately from SSE events. Poll while active
  // so the header cannot remain stale during long generation/execution phases.
  useEffect(() => {
    if (!id || !sessionStatus || ['completed', 'completed_with_errors', 'failed', 'cancelled', 'interrupted'].includes(sessionStatus)) return
    const timer = window.setInterval(fetchSession, 2000)
    return () => window.clearInterval(timer)
  }, [id, sessionStatus, fetchSession])

  const { events, isConnected, isCompleted, error: streamError } = useSSE(id || null, {
    terminal: session?.id === id && ['completed', 'completed_with_errors', 'failed', 'cancelled', 'interrupted'].includes(session?.status || ''),
    onEvent: (event) => {
      if (event.status === 'waiting_human') {
        fetchSession()
      }
      if (event.step === 'session_done' || event.step === 'session_error' || event.step === 'session_cancelled' || event.step === 'session_interrupted') {
        fetchSession()
        if (event.step === 'session_done' && event.status === 'completed_with_errors') toast('Session completed with errors; review the session and report.')
        else if (event.step === 'session_done') toast.success('Session completed successfully!')
        else if (event.step === 'session_error') toast.error(event.message || 'Session failed')
        else if (event.step === 'session_interrupted') toast.error(event.message || 'Session interrupted')
        else toast('Session cancelled')
      }
    },
  })

  const handleApprovePlan = async (approved: boolean) => {
    if (!id) return
    setApproving(true)
    try {
      await sessionsApi.approvePlan(id, approved, session?.plan_version ?? 0)
      toast.success(approved ? 'Plan approved. Generating tests for review.' : 'Plan rejected.')
      setPlanModalOpen(false)
      setDismissedVersion(session?.plan_version ?? 0)
      fetchSession()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Approval failed')
    } finally {
      setApproving(false)
    }
  }

  const handleGenerationAction = async (action: 'retry' | 'continue' | 'abort') => {
    if (!id) return
    try {
      if (action === 'retry') await sessionsApi.retryStage(id, 'generate', true)
      else if (action === 'continue') await sessionsApi.continuePartial(id)
      else await sessionsApi.cancel(id)
      await fetchSession()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Unable to update the session')
    }
  }

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed':
      case 'completed_with_errors':
        return <CheckCircle className="w-4 h-4 text-emerald-400" />
      case 'running':
      case 'progress':
      case 'started':
        return <Lightning className="w-4 h-4 text-brand-600 animate-pulse" />
      case 'waiting_human':
      case 'waiting_approval':
        return <WarningCircle className="w-4 h-4 text-zinc-600" />
      case 'failed':
      case 'cancelled':
        return <XCircle className="w-4 h-4 text-red-600" />
      default:
        return <Clock className="w-4 h-4 text-zinc-400" />
    }
  }

  const measuredTokens = session?.ai_usage?.actual_tokens
  const unknownUsage = session?.ai_usage?.unknown_usage_attempts || 0
  const totalLatency = aiCalls.reduce((acc, call) => acc + (call.duration_ms || 0), 0)
  const terminalStages = AGENT_STEPS.filter(({ stage }) => ['completed', 'completed_with_errors', 'skipped'].includes(session?.stages?.[stage]?.status || '')).length

  return (
    <div className="page-enter mx-auto max-w-[1500px] space-y-6">
      {/* Top Header Card */}
      <Card className="p-6 sm:p-7">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
          <div>
            <div className="flex items-center gap-2.5">
              <span className="w-9 h-9 rounded-12 bg-brand-600 flex items-center justify-center text-white">
                <Cpu className="w-5 h-5" />
              </span>
              <div>
                <h1 className="text-xl font-semibold tracking-tight text-[var(--app-text)] sm:text-2xl">
                  {session?.name || 'API Test Session'}
                </h1>
                <p className="mt-1 font-mono text-[11px] text-[var(--app-text-muted)]">
                  <span>SESSION</span> {id} <span className="mx-1 text-[#b4bbc7]">/</span> <span>TARGET</span> {session?.base_url || '—'}
                </p>
              </div>
            </div>
          </div>

          <div className="flex items-center gap-3 self-start md:self-auto">
            {/* Mode Badge */}
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-8 text-xs font-semibold uppercase bg-zinc-100 text-zinc-800 dark:bg-zinc-800 dark:text-zinc-200">
              <ShieldCheck className="w-4 h-4 text-brand-600" />
              {session?.mode || 'local'} Mode
            </span>

            {/* Session Status */}
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-8 text-xs font-semibold bg-brand-50 text-brand-900 border border-brand-200 dark:bg-brand-950/40 dark:text-brand-300 dark:border-brand-800">
              {getStatusIcon(session?.status || 'running')}
              <span className="capitalize">{session?.status?.replace('_', ' ') || 'Running'}</span>
            </span>

            {/* Link to Report if run created */}
            {session?.run_id && (
              <Link to={`/reports/${session.run_id}`}>
                <Button size="sm" variant="secondary">
                  <FileText className="w-4 h-4" />
                  <span>View Report</span>
                </Button>
              </Link>
            )}
          </div>
        </div>

        {/* Live Metrics Row */}
        <div className="mt-6 grid grid-cols-2 gap-4 border-t pt-5 sm:grid-cols-4">
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Stream status</p>
            <p className="text-sm font-semibold flex items-center gap-1.5 mt-0.5">
              <span
                className={`w-2 h-2 rounded-full ${
                  isConnected ? 'bg-[#25876b]' : 'bg-[#a8b0bd]'
                }`}
              />
              <span className="font-mono text-xs text-[var(--app-text)]">{isConnected ? 'CONNECTED · SSE' : isCompleted ? 'STREAM COMPLETE' : streamError ? streamError.toUpperCase() : 'CONNECTING'}</span>
            </p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Events streamed</p>
            <p className="mt-0.5 text-sm font-semibold text-[var(--app-text)]">
              {events.length}
            </p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Reported AI tokens{unknownUsage ? ' (partial)' : ''}</p>
            <p className="mt-0.5 font-mono text-sm font-semibold text-[var(--app-text)]">
              {measuredTokens === undefined ? 'Unavailable' : measuredTokens.toLocaleString()}
            </p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Recent AI call time (up to 10)</p>
            <p className="mt-0.5 font-mono text-sm font-semibold text-[var(--app-text)]">
              {aiCalls.length ? `${(totalLatency / 1000).toFixed(2)}s` : 'Unavailable'}
            </p>
          </div>
        </div>
        <div className="mt-5 border-t pt-4">
          <div className="mb-2 flex items-center justify-between gap-3">
            <span className="font-mono text-[10px] uppercase tracking-[.12em] text-[var(--app-text-muted)]">Pipeline state</span>
            <span className="font-mono text-xs text-brand-600">{terminalStages} of {AGENT_STEPS.length} stages complete</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-[var(--app-surface-muted)]">
            <div className="h-full rounded-full bg-brand-600 transition-[width] duration-500" style={{ width: `${(terminalStages / AGENT_STEPS.length) * 100}%` }} />
          </div>
        </div>
      </Card>

      {session?.run_id && evidence.data && <Card className="p-5"><AssessmentEvidence data={evidence.data.data} runId={session.run_id} /></Card>}
      {evidence.isError && <p>Assessment evidence could not be loaded.</p>}
      {/* Session Failure Banner */}
      {session?.status === 'failed' && (
        <div className="p-4 rounded-16 bg-red-50 border-2 border-red-500 text-red-950 dark:bg-red-950/40 dark:text-red-200 flex items-start gap-3 animate-fade-in shadow-sm">
          <XCircle className="w-6 h-6 text-red-600 flex-shrink-0 mt-0.5" />
          <div className="space-y-1">
            <p className="text-sm font-bold">Session Execution Failed</p>
            <p className="text-xs text-red-800 dark:text-red-300 font-mono">
              {session.error || events.find((e) => e.status === 'failed')?.message || 'An unexpected error occurred during pipeline execution.'}
            </p>
          </div>
        </div>
      )}

      {session?.stages?.report?.status === 'failed' && ['completed_with_errors', 'failed', 'interrupted'].includes(session.status) && (
        <div className="rounded-lg border border-amber-400 bg-amber-50 p-4 text-sm text-amber-950">
          <p>Report generation needs attention. Existing results remain available.</p>
          <Button size="sm" className="mt-2" onClick={async () => {
            if (!id) return
            try { await sessionsApi.retryStage(id, 'report'); toast('Report retry started'); await fetchSession() }
            catch (err: any) { toast.error(err.response?.data?.detail || 'Could not retry report') }
          }}>Retry report only</Button>
        </div>
      )}

      {/* Human Approval Interrupt Banner */}
      {(session?.waiting_human || session?.status === 'waiting_approval') && (
        session?.waiting_reason === 'suite_approval' ? (
          <Card className="p-5 space-y-4">
            <div><h2 className="font-semibold">Review generated tests</h2><p className="text-sm">Only selected eligible cases will execute. Review requests, expectations, and potential state changes before approval.</p></div>
            {suite?.generation_metrics && <div className="rounded-lg border p-3 text-xs space-y-1">
              <p className="font-semibold">Generation activity · {suite.generation_metrics.strategy}</p>
              <p>{suite.generation_metrics.applicable_checks ?? 'N/A'} applicable checks · {suite.generation_metrics.blocked_checks ?? 0} blocked · baseline {suite.generation_metrics.baseline_check_coverage == null ? 'N/A' : `${suite.generation_metrics.baseline_check_coverage}%`} of {suite.generation_metrics.executable_checks ?? 'N/A'} executable checks · validated {suite.generation_metrics.overall_generation_coverage == null ? 'N/A' : `${suite.generation_metrics.overall_generation_coverage}%`} of executable checks</p>
              <p>{suite.generation_metrics.generated_cases ?? 0} generated · {suite.generation_metrics.validated_cases ?? 'N/A'} validated · {suite.generation_metrics.rejected_cases ?? 'N/A'} rejected · {suite.generation_metrics.duplicate_cases ?? 0} duplicates · {suite.generation_metrics.ai_calls ?? 0} AI calls · {suite.generation_metrics.retrieval_operations ?? 0} retrievals ({suite.generation_metrics.retrieval_cache_hits ?? 0} cache hits) · generation cache {suite.generation_metrics.generation_cache_hits ?? 0}/{suite.generation_metrics.generation_cache_lookups ?? 0}</p>
              {suite.generation_metrics.provider_metrics_source === 'session_ledger' && <p>Provider attempts {suite.generation_metrics.provider_attempts} · completed {suite.generation_metrics.completed_provider_calls} · failed {suite.generation_metrics.failed_provider_calls} · unresolved {suite.generation_metrics.unresolved_provider_calls} · retries {suite.generation_metrics.provider_retries} · fallback attempts {suite.generation_metrics.fallback_calls} · reported tokens {suite.generation_metrics.actual_reported_tokens} · unresolved usage {suite.generation_metrics.unresolved_usage_attempts}</p>}
              {suite.ai_rejection_diagnostics && <CandidateDiagnostics data={suite.ai_rejection_diagnostics} />}
              {suite.generation_metrics.timings_ms && <p>Timings (ms): {Object.entries(suite.generation_metrics.timings_ms).map(([key, value]) => `${key.replace(/_ms$/, '')} ${Number(value).toFixed(0)}`).join(' · ')}</p>}
              {suite.coverage?.entries?.some((entry) => entry.applicability_status !== 'not_applicable' && entry.applicability_status !== 'applicable') && <details>
                <summary>Checks that need prerequisites</summary>
                {suite.coverage.entries.filter((entry) => !['not_applicable', 'applicable'].includes(entry.applicability_status)).map((entry) => <p key={`${entry.endpoint_id}-${entry.check_id}`}>{entry.endpoint_id} · {entry.check_id}: {entry.reason}</p>)}
              </details>}
            </div>}
            {suite?.constraint_coverage && <details className="rounded-lg border p-3 text-xs space-y-1">
              <summary className="font-semibold">Representative input constraints: {suite.constraint_coverage.covered} / {suite.constraint_coverage.denominator} ({suite.constraint_coverage.percentage == null ? 'N/A' : `${suite.constraint_coverage.percentage}%`})</summary>
              <p>{suite.constraint_coverage.denominator_label}. {suite.constraint_coverage.limitations}</p>
              <p>{suite.constraint_coverage.omitted_due_to_limit} omitted at the display limit · {suite.constraint_coverage.unsupported_targets_excluded} unsupported targets excluded. Blocked targets are included as uncovered.</p>
              {suite.constraint_coverage.entries.map((entry, index) => <p key={`${entry.endpoint_id}-${entry.location}-${entry.target}-${entry.constraint}-${entry.intent}-${index}`}>{entry.endpoint_id} · {entry.location} {entry.target} · {entry.constraint} · {entry.intent} · {entry.case_ids.length ? 'validated case available' : 'no validated case'}</p>)}
            </details>}
            {suite && <div className="rounded-lg border p-3 text-sm space-y-2">
              <p className="font-semibold">Regenerate a planned endpoint category</p>
              <p className="text-xs">Existing cases are retained. Review the suite again before execution.</p>
              <div className="flex flex-wrap items-center gap-2">
                <select className="input max-w-lg" value={regenerationUnit} onChange={(event) => setRegenerationUnit(event.target.value)} aria-label="Endpoint and category to regenerate">
                  <option value="">Choose an endpoint and category</option>
                  {Array.from(new Set([...(suite.coverage?.entries || []), ...suite.cases]
                    .filter((item) => ['functional', 'edge', 'malformed', 'security'].includes(item.category))
                    .map((item) => JSON.stringify([item.endpoint_id, item.category])))).sort().map((unit) => {
                      const [endpoint, category] = JSON.parse(unit) as [string, string]
                      return <option key={unit} value={unit}>{endpoint} · {category}</option>
                    })}
                </select>
                <label className="flex items-center gap-1 text-xs"><input type="checkbox" checked={bypassCache} onChange={(event) => setBypassCache(event.target.checked)} /> Bypass generation cache</label>
                <Button size="sm" variant="secondary" disabled={!regenerationUnit} loading={regenerating} onClick={handleRegenerate}>Regenerate</Button>
              </div>
            </div>}
            {!suite ? <p>Loading suite…</p> : <div className="max-h-96 overflow-auto space-y-3">{suite.cases.map((item) => (
              <div key={item.id} className="block rounded-lg border p-3 text-sm">
                <label className="flex gap-2"><input type="checkbox" disabled={!item.execution_eligible} checked={selectedCases.includes(item.id)} onChange={(event) => setSelectedCases((previous) => event.target.checked ? [...previous, item.id] : previous.filter((id) => id !== item.id))} /><strong>{item.title}</strong> <span>{item.category} · {item.metadata?.generated_by} · {['GET', 'HEAD', 'OPTIONS'].includes(item.request?.method?.toUpperCase()) ? 'read-only' : 'state-changing'}</span></label>
                <div className="mt-2 grid gap-1 text-xs sm:grid-cols-2">
                  <p>Scenario intent: {item.metadata?.scenario_intent || item.expected?.scenario_intent || 'not recorded'}</p>
                  <p>Coverage checks: {(item.metadata?.coverage_check_ids || []).join(', ') || 'none recorded'}</p>
                  <p>Contract: {item.metadata?.contract_reference || item.endpoint_id} · statuses {(item.expected?.allowed_status_codes || [item.expected?.status_code]).join(' / ')}</p>
                  <p>Source: {item.metadata?.generation?.cache_hit ? `cached template (${item.metadata?.generation?.cached_provider} / ${item.metadata?.generation?.cached_model})` : item.metadata?.generated_by === 'deterministic' ? 'deterministic contract derivation' : `${item.metadata?.generation?.actual_provider || item.metadata?.generated_by} / ${item.metadata?.generation?.actual_model || 'model unknown'}`}</p>
                  <p>Required fixtures: {(item.metadata?.required_fixtures || []).join(', ') || 'none'}</p>
                  <p>Knowledge: {(item.metadata?.generation?.validated_reference_ids || []).length} validated · {(item.metadata?.generation?.unverified_reference_ids || []).length} unverified reference(s)</p>
                </div>
                <pre className="mt-2 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify({ identity: item.metadata?.identity || 'primary', fixture_confirmed: item.metadata?.fixture_confirmed || false, depends_on: item.metadata?.depends_on || [], extract: item.metadata?.extract || [], workflow_id: item.metadata?.workflow_id, knowledge_sources: item.metadata?.rag_sources || [], request: item.request, expected: item.expected }, null, 2)}</pre>
                {item.validation_errors.map((error) => <p key={error} className="text-red-700">{error}</p>)}
                {(item.validation_warnings || []).map((warning) => <p key={warning} className="text-amber-700">{warning}</p>)}
                {(approvalErrors[item.id] || []).map((error) => <p key={error} className="text-red-700">{error}</p>)}
                {editingId === item.id ? <div className="mt-3 space-y-2">
                  <p className="text-xs">Edit the request, expectations, identity or workflow metadata. Set fixture_confirmed to true only after verifying literal resource IDs. Changes require a fresh approval.</p>
                  <textarea aria-label={`Edit ${item.title} as JSON`} className="w-full min-h-64 rounded-lg border bg-transparent p-2 font-mono text-xs" value={editText} onChange={(event) => setEditText(event.target.value)} />
                  <div className="flex gap-2"><Button size="sm" loading={savingCase} onClick={saveCase}>Save case</Button><Button size="sm" variant="secondary" onClick={() => setEditingId(null)}>Cancel</Button></div>
                </div> : <Button size="sm" variant="secondary" className="mt-2" onClick={() => {
                  setEditingId(item.id)
                  setEditText(JSON.stringify({ title: item.title, request: item.request, expected: item.expected, metadata: { identity: item.metadata?.identity || 'primary', fixture_confirmed: item.metadata?.fixture_confirmed || false, depends_on: item.metadata?.depends_on || [], extract: item.metadata?.extract || [] } }, null, 2))
                }}>Edit case</Button>}
              </div>
            ))}</div>}
            <p className="text-xs">Selected tests: {selectedCases.length}. The request limit may reduce how many run; dependent tests require their prerequisites.</p>
            <Button disabled={!selectedCases.length} loading={approving} onClick={handleApproveSuite}>Approve {selectedCases.length} selected tests</Button>
          </Card>
        ) : session?.waiting_reason === 'generation_partial' ? (
          <div className="p-4 rounded-16 bg-amber-50 border-2 border-amber-400 text-amber-950 dark:bg-amber-950/40 dark:text-amber-200 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div>
              <p className="text-sm font-bold">Generation completed below the coverage threshold</p>
              <p className="text-xs mt-1">Review the failed units, retry them, continue with generated cases, or abort.</p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => handleGenerationAction('retry')}>Retry failed units</Button>
              <Button size="sm" variant="secondary" onClick={() => handleGenerationAction('continue')}>Continue with partial</Button>
              <Button size="sm" variant="secondary" onClick={() => handleGenerationAction('abort')}>Abort</Button>
            </div>
          </div>
        ) : (
        <div className="p-4 rounded-16 bg-brand-50 border-2 border-brand-500 text-brand-900 dark:bg-brand-950/40 dark:text-brand-200 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 animate-fade-in shadow-sm">
          <div className="flex items-center gap-3">
            <WarningCircle className="w-6 h-6 text-brand-600 flex-shrink-0" />
            <div>
              <p className="text-sm font-bold">Human Approval Required</p>
              <p className="text-xs text-zinc-600 dark:text-zinc-400">
                The PlannerAgent generated a coverage strategy. Please review the plan before tests are executed against the target.
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            <Button size="sm" onClick={() => setPlanModalOpen(true)}>
              Review & Approve Plan
            </Button>
          </div>
        </div>
        )
      )}

      <Card className="p-5 sm:p-6">
        <div className="mb-5 flex items-center justify-between gap-4"><div><h2 className="text-base font-semibold text-[var(--app-text)]">Execution workflow</h2><p className="mt-1 text-sm text-[var(--app-text-muted)]">Live state synchronized from the execution pipeline.</p></div><span className="font-mono text-xs text-[var(--app-text-muted)]">{terminalStages}/{AGENT_STEPS.length} complete</span></div>
        <ol className="grid gap-3 md:grid-cols-6" aria-label="Session execution workflow">
          {AGENT_STEPS.map((s, idx) => {
            const stage = session?.stages?.[s.stage]; const status = stage?.status || 'pending'; const progress = stage?.progress;
            const complete = status === 'completed' || status === 'skipped'; const failed = status === 'failed'; const waiting = status === 'waiting'; const active = status === 'running'; const partial = status === 'completed_with_errors';
            const tone = failed ? 'border-[#e5b5ba] bg-[#fbeef0] dark:border-[#82444c] dark:bg-[#42282e]' : waiting || partial ? 'border-[#ead2ad] bg-[#fbf3e5] dark:border-[#79603a] dark:bg-[#413722]' : active ? 'border-brand-300 bg-brand-50 dark:border-brand-500 dark:bg-[#2e365c]' : complete ? 'border-[#b9dfd1] bg-[#eaf6f1] dark:border-[#477d6b] dark:bg-[#273f37]' : 'border-[var(--app-border)] bg-[var(--app-surface)]';
            const label = failed ? 'Failed' : waiting ? 'Awaiting approval' : partial ? 'Completed with errors' : active ? 'Running' : complete ? 'Completed' : 'Pending';
            return <li key={s.id} className={`relative rounded-lg border p-3 transition-colors ${tone}`}>
              {idx < AGENT_STEPS.length - 1 && <span className="absolute left-full top-7 hidden h-px w-3 bg-[var(--app-border)] md:block" />}
              <div className="flex items-start justify-between gap-2"><span className="font-mono text-[10px] text-[var(--app-text-muted)]">{String(idx + 1).padStart(2, '0')}</span>{complete ? <CheckCircle className="h-4 w-4 text-[#25876b]" /> : failed ? <XCircle className="h-4 w-4 text-[#c65c65]" /> : waiting ? <WarningCircle className="h-4 w-4 text-[#b98232]" /> : active ? <Lightning className="h-4 w-4 text-brand-600" /> : <Clock className="h-4 w-4 text-[#a7afbc]" />}</div>
              <p className="mt-4 text-xs font-semibold text-[var(--app-text)]">{s.name}</p><p className="mt-1 text-[11px] leading-4 text-[var(--app-text-muted)]">{label}</p>
              {progress?.total ? <div className="mt-3"><div className="h-1 overflow-hidden rounded-full bg-white/80 dark:bg-white/15"><div className="h-full bg-brand-600 dark:bg-brand-300 transition-[width] duration-300" style={{ width: `${Math.min(100, Math.round(progress.done / progress.total * 100))}%` }} /></div><p className="mt-1 font-mono text-[10px] text-[var(--app-text-muted)]">{progress.done}/{progress.total}</p></div> : active ? <div className="mt-3 h-1 overflow-hidden rounded-full bg-brand-100 dark:bg-brand-400/20"><span className="block h-full w-1/2 animate-pulse rounded-full bg-brand-500 dark:bg-brand-300" /></div> : null}
              {waiting && s.stage === 'plan' && <Button size="sm" className="mt-3 w-full" onClick={() => setPlanModalOpen(true)}>Review plan</Button>}
            </li>
          })}
        </ol>
      </Card>

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Card className="overflow-hidden p-0">
          <div className="flex items-center justify-between border-b px-5 py-4"><div><h2 className="text-base font-semibold text-[var(--app-text)]">Live activity</h2><p className="mt-0.5 text-xs text-[var(--app-text-muted)]">Agent activity and execution metadata.</p></div><span className="font-mono text-xs text-[var(--app-text-muted)]">{events.length} events</span></div>
          <div className="terminal-panel m-4 max-h-[420px] overflow-y-auto p-3">
            {events.length === 0 ? <div className="py-12 text-center text-sm text-[#aeb6c4]"><Clock className="mx-auto mb-2 h-6 w-6" />Connecting to the event stream…</div> : events.map((ev, i) => <div key={i} className="border-b border-white/10 px-2 py-3 last:border-0"><div className="flex flex-wrap items-center justify-between gap-2 font-mono text-[10px]"><span className="text-[#bbc4ff]">{ev.agent} / {ev.step}</span><span className="text-[#aeb6c4]">{new Date(ev.ts).toLocaleTimeString()}</span></div><p className="mt-1.5 text-sm leading-5 text-[#edf0f5]">{ev.message}</p><div className="mt-2 flex flex-wrap gap-2 font-mono text-[10px] text-[#aeb6c4]">{ev.tokens ? <span>{ev.tokens} tokens</span> : null}{ev.latency_ms ? <span>{ev.latency_ms}ms</span> : null}{ev.rag_used ? <span>RAG context</span> : null}{ev.repairs_used ? <span>{ev.repairs_used} repairs</span> : null}</div></div>)}
          </div>
        </Card>
        <Card className="p-5"><h2 className="text-base font-semibold text-[var(--app-text)]">Current session</h2><dl className="mt-5 space-y-4 text-sm"><div><dt className="text-xs text-[var(--app-text-muted)]">Mode</dt><dd className="mt-1 font-medium capitalize text-[var(--app-text)]">{session?.mode || 'local'}</dd></div><div><dt className="text-xs text-[var(--app-text-muted)]">Overall status</dt><dd className="mt-1 capitalize text-[var(--app-text)]">{session?.status?.replace('_', ' ') || 'Preparing'}</dd></div><div><dt className="text-xs text-[var(--app-text-muted)]">Current stage</dt><dd className="mt-1 text-[var(--app-text)]">{AGENT_STEPS.find(({ stage }) => session?.stages?.[stage]?.status === 'running')?.name || '—'}</dd></div></dl>
          <h3 className="mt-6 font-semibold">Recent AI attempts</h3>
          {aiCalls.length ? <ul className="mt-2 space-y-2 text-xs">{aiCalls.map((call) => <li key={call.id} className="rounded border p-2"><p>{call.stage} · {call.actual_provider}{call.fallback ? ' (fallback)' : ''} · {call.status}</p><p>{call.actual_model || call.requested_model} · {call.tokens_used === null ? 'usage unavailable' : `${call.tokens_used} tokens`}{call.error_category ? ` · ${call.error_category}` : ''}</p></li>)}</ul> : <p className="mt-2 text-xs text-[var(--app-text-muted)]">No AI attempts recorded.</p>}
        </Card>
      </div>

      {/* Plan Review Modal */}
      <Modal
        isOpen={planModalOpen}
        onClose={() => { setPlanModalOpen(false); setDismissedVersion(session?.plan_version ?? 0) }}
        title="Approve Test Plan Strategy"
        description="Review planned test categories and endpoint coverage before execution begins."
        size="lg"
      >
        <div className="space-y-4">
          <div className="p-4 rounded-12 bg-zinc-50 dark:bg-zinc-950 border border-zinc-200 dark:border-zinc-800 max-h-72 overflow-auto space-y-2">
            {session?.plan?.endpoints && session.plan.endpoints.length > 0 ? (
              session.plan.endpoints.map((ep, idx) => (
                <div
                  key={idx}
                  className="p-2.5 rounded-8 bg-white dark:bg-zinc-900 border border-zinc-200 dark:border-zinc-800 flex items-center justify-between text-xs"
                >
                  <div className="flex items-center gap-2">
                    <span className="font-bold text-brand-600 font-mono">{ep.method}</span>
                    <span className="font-mono text-zinc-800 dark:text-zinc-200">{ep.path}</span>
                  </div>
                  <div className="flex flex-col items-end gap-1">
                  {ep.checks && <span className="text-[10px] text-zinc-500" title={ep.checks.map((check) => `${check.check_id}: ${check.status} — ${check.reason}`).join('\n')}>{ep.checks.filter((check) => check.status === 'applicable').length} executable · {ep.blocked_checks ?? 0} need prerequisites{ep.depends_on?.length ? ` · depends on ${ep.depends_on.join(', ')}` : ''}</span>}
                  <div className="flex gap-1">
                    {ep.categories.map((c) => (
                      <span
                        key={c}
                        className="px-1.5 py-0.5 rounded-4 bg-zinc-100 dark:bg-zinc-800 text-[10px] capitalize text-zinc-600 dark:text-zinc-300"
                      >
                        {c}
                      </span>
                    ))}
                  </div>
                  </div>
                </div>
              ))
            ) : (
              <p className="text-xs text-zinc-500">Plan details currently generating...</p>
            )}
          </div>
          {session?.plan?.knowledge && Object.keys(session.plan.knowledge).length > 0 && <details className="text-xs">
            <summary>Knowledge used for planning rationale ({Object.keys(session.plan.knowledge).length} checks)</summary>
            {Object.entries(session.plan.knowledge).map(([checkId, item]) => <p key={checkId}>{checkId}: {item.status} via {item.method === 'hybrid' ? 'vector retrieval (lexically re-ranked)' : item.method === 'lexical' ? 'lexical retrieval' : item.method}{item.references.length ? ` · ${item.references.map((ref) => ref.section || ref.id).join('; ')}` : ''}</p>)}
          </details>}
          {session?.plan?.estimated_work && <p className="text-xs text-zinc-500">Estimated {session.plan.estimated_work.estimated_cases} deterministic cases across {session.plan.estimated_work.endpoints} endpoints; {session.plan.estimated_work.blocked_checks} checks need fixtures or identities.</p>}

          <div className="flex justify-end gap-3 pt-2">
            <Button
              variant="secondary"
              onClick={() => handleApprovePlan(false)}
              disabled={approving}
            >
              <ThumbsDown className="w-4 h-4" />
              <span>Reject plan</span>
            </Button>
            <Button
              onClick={() => handleApprovePlan(true)}
              loading={approving}
            >
              <ThumbsUp className="w-4 h-4" />
              <span>Approve plan & generate</span>
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
