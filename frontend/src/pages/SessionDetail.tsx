import { useState, useEffect, useCallback, useMemo, useRef } from 'react'
import { useQuery } from '@tanstack/react-query'
import { AssessmentEvidence } from '../components/AssessmentEvidence'
import { CandidateDiagnostics } from '../components/CandidateDiagnostics'
import { useParams, Link } from 'react-router-dom'
import { Card, Button, Modal, Badge } from '../components/ui'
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
  ArrowsClockwise,
  Funnel,
} from '@phosphor-icons/react'
import toast from 'react-hot-toast'

const AGENT_STEPS = [
  { id: 'ingest', stage: 'ingest', name: 'Specification', desc: 'Normalizes endpoints and capabilities' },
  { id: 'planner', stage: 'plan', name: 'Planning', desc: 'Builds category plan and checks prerequisites' },
  { id: 'generator', stage: 'generate', name: 'Baseline & AI Gen', desc: 'Synthesizes baseline, RAG & AI scenarios + validation' },
  { id: 'executor', stage: 'execute', name: 'Execution', desc: 'Dispatches approved requests with safety limits' },
  { id: 'triage', stage: 'triage', name: 'AI Analysis', desc: 'Classifies evidence and generates AI run interpretation' },
  { id: 'reporter', stage: 'report', name: 'Report', desc: 'Exports PDF, HTML, JSON and CSV artifacts' },
]

const CATEGORIES = ['functional', 'edge', 'malformed', 'security'] as const

export function SessionDetail() {
  const { id } = useParams<{ id: string }>()
  const activeId = useRef(id)
  activeId.current = id
  const [session, setSession] = useState<Session | null>(null)
  const sessionStatus = session?.status

  const evidence = useQuery({
    queryKey: ['session-evidence', session?.run_id, sessionStatus],
    queryFn: () => reportsApi.exportJson(session!.run_id!),
    enabled: !!session?.run_id && ['completed', 'completed_with_errors', 'cancelled'].includes(sessionStatus || ''),
  })

  const [planModalOpen, setPlanModalOpen] = useState(false)
  const [approving, setApproving] = useState(false)
  const [dismissedVersion, setDismissedVersion] = useState<number | null>(null)
  const [suite, setSuite] = useState<Awaited<ReturnType<typeof sessionsApi.suite>>['data'] | null>(null)
  const [selectedCases, setSelectedCases] = useState<string[]>([])
  const [partialAck, setPartialAck] = useState(false)
  const [approvalErrors, setApprovalErrors] = useState<Record<string, string[]>>({})
  const [editingId, setEditingId] = useState<string | null>(null)
  const [editText, setEditText] = useState('')
  const [savingCase, setSavingCase] = useState(false)
  const [regenerationUnit, setRegenerationUnit] = useState('')
  const [bypassCache, setBypassCache] = useState(true)
  const [regenerating, setRegenerating] = useState(false)
  const [aiCalls, setAiCalls] = useState<AICall[]>([])
  const [fixtureInput, setFixtureInput] = useState('')
  const [configuringPrereqs, setConfiguringPrereqs] = useState(false)

  // Suite Review Filters
  const [catFilter, setCatFilter] = useState<string>('all')
  const [epFilter, setEpFilter] = useState<string>('all')
  const [valFilter, setValFilter] = useState<string>('all')
  const [sourceFilter, setSourceFilter] = useState<string>('all')

  const fetchSession = useCallback(async () => {
    if (!id) return
    try {
      const res = await sessionsApi.get(id)
      if (activeId.current !== id) return
      setSession(res.data)
      void sessionsApi.aiCalls(id).then(({ data }) => {
        if (activeId.current === id) setAiCalls(data.calls)
      }).catch(() => {
        if (activeId.current === id) setAiCalls([])
      })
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
    if (!id || !['suite_approval', 'generation_partial'].includes(session?.waiting_reason || '')) return
    sessionsApi.suite(id).then(({ data }) => {
      setSuite(data)
      setSelectedCases(data.cases.filter((item) => item.execution_eligible).map((item) => item.id))
      setApprovalErrors({})
    }).catch(() => {
      if (session?.waiting_reason === 'suite_approval') toast.error('Could not load generated suite')
    })
  }, [id, session?.waiting_reason, session?.suite_version])

  useEffect(() => {
    fetchSession()
  }, [fetchSession])

  useEffect(() => {
    if (!id || !sessionStatus || ['completed', 'completed_with_errors', 'failed', 'cancelled', 'interrupted'].includes(sessionStatus)) return
    const timer = window.setInterval(fetchSession, 2000)
    return () => window.clearInterval(timer)
  }, [id, sessionStatus, fetchSession])

  const { events, isConnected, isCompleted, error: streamError } = useSSE(id || null, {
    terminal: session?.id === id && ['completed', 'completed_with_errors', 'failed', 'cancelled', 'interrupted'].includes(session?.status || ''),
    onEvent: (event) => {
      if (event.status === 'waiting_human') void fetchSession()
      if (['session_done', 'session_error', 'session_cancelled', 'session_interrupted'].includes(event.step)) {
        void fetchSession()
        if (event.step === 'session_done' && event.status === 'completed_with_errors') toast('Session completed with errors.')
        else if (event.step === 'session_done') toast.success('Session completed!')
        else if (event.step === 'session_error') toast.error(event.message || 'Session failed')
        else if (event.step === 'session_interrupted') toast.error(event.message || 'Session interrupted')
        else toast('Session cancelled')
      }
    },
  })

  // Persisted Category-Level Progress Matrix
  const categoryMatrix = useMemo(() => {
    const entries = suite?.coverage?.entries || []
    const cases = suite?.cases || []
    const planEndpoints = session?.plan?.endpoints || []
    return CATEGORIES.map((cat) => {
      const catEntries = entries.filter((e) => e.category === cat)
      const plannedFromPlan = planEndpoints.reduce((acc, ep) => {
        const epCat = (ep.checks || []).filter((c) => c.category === cat && c.status !== 'not_applicable')
        return acc + epCat.length
      }, 0)
      const planned = catEntries.length || plannedFromPlan
      const validated = catEntries.length
        ? catEntries.filter((e) => (e.validated_case_ids?.length || 0) > 0).length
        : cases.filter((c) => c.category === cat && (!c.validation_errors || c.validation_errors.length === 0)).length
      const blocked = catEntries.length
        ? catEntries.filter((e) => ['requires_fixture', 'requires_identity', 'blocked_by_policy', 'unsupported'].includes(e.applicability_status)).length
        : planEndpoints.reduce((acc, ep) => acc + (ep.checks || []).filter((c) => c.category === cat && ['requires_fixture', 'requires_identity', 'blocked_by_policy'].includes(c.status)).length, 0)
      const failed = catEntries.filter((e) => e.state === 'failed' || e.state === 'generation_failed').length
      const pending = Math.max(0, planned - validated - blocked - failed)
      return { cat, planned, validated, pending, blocked, failed }
    })
  }, [suite, session?.plan?.endpoints])

  const hasPartialGaps = useMemo(
    () => categoryMatrix.some((r) => r.failed > 0 || r.pending > 0 || r.blocked > 0),
    [categoryMatrix]
  )

  const filteredCases = useMemo(() => {
    const items = suite?.cases || []
    return items.filter((item) => {
      if (catFilter !== 'all' && item.category !== catFilter) return false
      if (epFilter !== 'all' && item.endpoint_id !== epFilter) return false
      if (valFilter === 'valid' && !item.execution_eligible) return false
      if (valFilter === 'invalid' && item.execution_eligible) return false
      const src = String(item.metadata?.generated_by || '')
      if (sourceFilter === 'deterministic' && src !== 'deterministic') return false
      if (sourceFilter === 'cache' && !src.startsWith('cache:')) return false
      if (sourceFilter === 'ai' && (src === 'deterministic' || src.startsWith('cache:'))) return false
      return true
    })
  }, [suite?.cases, catFilter, epFilter, valFilter, sourceFilter])

  const endpointOptions = useMemo(
    () => Array.from(new Set((suite?.cases || []).map((c) => c.endpoint_id))).sort(),
    [suite?.cases]
  )

  const handleApproveSuite = async () => {
    if (!id || !suite) return
    if (hasPartialGaps && !partialAck) {
      toast.error('Please acknowledge partial/blocked coverage before executing')
      return
    }
    setApproving(true)
    try {
      await sessionsApi.approveSuite(id, suite.suite_version, selectedCases)
      toast.success('Selected tests approved for execution')
      await fetchSession()
    } catch (err: any) {
      const detail = err.response?.data?.detail
      if (detail?.cases && typeof detail.cases === 'object') setApprovalErrors(detail.cases)
      toast.error(typeof detail === 'string' ? detail : detail?.message || 'Suite approval failed')
    } finally {
      setApproving(false)
    }
  }

  const handleRetryAction = async (mode: 'failed_categories' | 'endpoint' | 'deterministic_fallback') => {
    if (!id) return
    setRegenerating(true)
    try {
      const endpointId = mode === 'endpoint' && regenerationUnit ? (JSON.parse(regenerationUnit) as [string, string])[0] : undefined
      await sessionsApi.retryGeneration(id, { mode, endpoint_id: endpointId, bypass_cache: bypassCache })
      toast.success(`Started targeted recovery (${mode.replace(/_/g, ' ')})`)
      await fetchSession()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Retry failed')
    } finally {
      setRegenerating(false)
    }
  }

  const handleConfigureFixtures = async (retryMissing: boolean) => {
    if (!id) return
    const pathFixtures: Record<string, string> = {}
    for (const line of fixtureInput.split('\n').map((l) => l.trim()).filter(Boolean)) {
      const [k, ...rest] = line.split('=')
      if (!k || !rest.length) {
        toast.error(`Invalid fixture format: ${line}`)
        return
      }
      pathFixtures[k.trim()] = rest.join('=').trim()
    }
    if (!Object.keys(pathFixtures).length) {
      toast.error('Enter at least one key=value fixture')
      return
    }
    setConfiguringPrereqs(true)
    try {
      await sessionsApi.configurePrerequisites(id, { path_fixtures: pathFixtures, retry_missing: retryMissing })
      toast.success(retryMissing ? 'Fixtures saved and regeneration queued' : 'Fixtures saved')
      await fetchSession()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to update prerequisites')
    } finally {
      setConfiguringPrereqs(false)
    }
  }

  const handleRegenerate = async () => {
    if (!id || !suite || !regenerationUnit) return
    const [endpointId, category] = JSON.parse(regenerationUnit) as [string, string]
    setRegenerating(true)
    try {
      await sessionsApi.regenerateSuite(id, suite.suite_version, endpointId, category, bypassCache)
      toast.success('Regeneration started')
      await fetchSession()
    } catch (err: any) {
      toast.error(typeof err.response?.data?.detail === 'string' ? err.response.data.detail : 'Could not start regeneration')
    } finally {
      setRegenerating(false)
    }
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
      toast.success('Case saved and revalidated')
      await fetchSession()
    } catch (err: any) {
      toast.error(err instanceof SyntaxError ? 'Enter valid JSON' : typeof err.response?.data?.detail === 'string' ? err.response.data.detail : 'Could not save case')
    } finally {
      setSavingCase(false)
    }
  }

  const handleApprovePlan = async (approved: boolean) => {
    if (!id) return
    setApproving(true)
    try {
      await sessionsApi.approvePlan(id, approved, session?.plan_version ?? 0)
      toast.success(approved ? 'Plan approved. Generating suite.' : 'Plan rejected.')
      setPlanModalOpen(false)
      setDismissedVersion(session?.plan_version ?? 0)
      void fetchSession()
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
      toast.error(err.response?.data?.detail || 'Unable to update session')
    }
  }

  const getStatusIcon = (status: string) => {
    switch (status) {
      case 'completed':
      case 'completed_with_errors':
        return <CheckCircle className="w-4 h-4 text-emerald-500" />
      case 'running':
      case 'progress':
      case 'started':
        return <Lightning className="w-4 h-4 text-brand-600 animate-pulse" />
      case 'waiting_human':
      case 'waiting_approval':
        return <WarningCircle className="w-4 h-4 text-amber-500" />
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
      <Card className="p-6">
        <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
          <div className="flex items-center gap-3">
            <span className="w-9 h-9 rounded-xl bg-brand-600 flex items-center justify-center text-white">
              <Cpu className="w-5 h-5" />
            </span>
            <div>
              <h1 className="text-xl font-semibold tracking-tight text-[var(--app-text)] sm:text-2xl">
                {session?.name || 'API Test Session'}
              </h1>
              <p className="mt-0.5 font-mono text-[11px] text-[var(--app-text-muted)]">
                SESSION {id} · TARGET {session?.base_url || '—'} · STRATEGY {session?.testing_strategy || 'hybrid'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5 flex-wrap">
            <Badge variant="info" size="sm">
              <ShieldCheck className="w-3.5 h-3.5 mr-1" />
              {session?.mode || 'local'} mode
            </Badge>
            <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-lg text-xs font-semibold border bg-[var(--app-surface-muted)]">
              {getStatusIcon(session?.status || 'running')}
              <span className="capitalize">{session?.status?.replace(/_/g, ' ') || 'Running'}</span>
            </span>
            {session?.run_id && (
              <>
                <Link to={`/runs/${session.run_id}`}>
                  <Button size="sm" variant="secondary">Open Run Workspace</Button>
                </Link>
                <Link to={`/reports/${session.run_id}`}>
                  <Button size="sm" variant="secondary">
                    <FileText className="w-4 h-4" /> View Report
                  </Button>
                </Link>
              </>
            )}
          </div>
        </div>

        <div className="mt-5 grid grid-cols-2 sm:grid-cols-4 gap-4 border-t pt-4">
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Stream status</p>
            <p className="text-xs font-mono font-semibold flex items-center gap-1.5 mt-1">
              <span className={`w-2 h-2 rounded-full ${isConnected ? 'bg-emerald-500' : 'bg-zinc-400'}`} />
              {isConnected ? 'CONNECTED · SSE' : isCompleted ? 'STREAM COMPLETE' : streamError ? streamError.toUpperCase() : 'CONNECTING'}
            </p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Events streamed</p>
            <p className="mt-1 text-sm font-semibold tabular-nums">{events.length}</p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">AI tokens{unknownUsage ? ' (partial)' : ''}</p>
            <p className="mt-1 font-mono text-sm font-semibold tabular-nums">{measuredTokens === undefined ? '—' : measuredTokens.toLocaleString()}</p>
          </div>
          <div>
            <p className="text-xs text-[var(--app-text-muted)]">Identities ready</p>
            <p className="mt-1 text-xs font-medium">
              {session?.identity_readiness
                ? ['primary', 'secondary', 'admin', 'anonymous'].filter((k) => (session.identity_readiness as any)[k]).join(', ')
                : 'anonymous'}
            </p>
          </div>
        </div>
      </Card>

      {/* LIVE CATEGORY PROGRESS MATRIX */}
      <Card className="p-5 space-y-3">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div>
            <h2 className="text-sm font-semibold text-[var(--app-text)]">Category-Level Generation Matrix</h2>
            <p className="text-xs text-[var(--app-text-muted)]">Measured counts from persisted planning and generation units (zero simulated values).</p>
          </div>
          <span className="font-mono text-xs text-brand-600">{terminalStages}/{AGENT_STEPS.length} stages complete</span>
        </div>
        <div tabIndex={0} role="region" aria-label="Category progress matrix" className="table-container">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Category</th>
                <th scope="col">Planned Checks</th>
                <th scope="col">Validated</th>
                <th scope="col">Pending</th>
                <th scope="col">Blocked</th>
                <th scope="col">Failed</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {categoryMatrix.map((row) => (
                <tr key={row.cat}>
                  <td className="font-semibold capitalize">{row.cat}</td>
                  <td>{row.planned}</td>
                  <td className="text-emerald-600 font-medium">{row.validated}</td>
                  <td>{row.pending}</td>
                  <td className="text-amber-600">{row.blocked}</td>
                  <td className="text-rose-600">{row.failed}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      {/* PARTIAL-GENERATION & PREREQUISITE RECOVERY WORKSPACE */}
      {session?.waiting_reason === 'generation_partial' && (
        <Card className="p-5 border-2 border-amber-400 bg-amber-50/40 dark:bg-amber-950/20 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h2 className="text-sm font-bold text-amber-950 dark:text-amber-200">Partial Generation Recovery Workspace</h2>
              <p className="text-xs text-amber-900 dark:text-amber-300 mt-0.5">
                Existing validated cases are preserved. Retry missing categories/endpoints, supply missing fixtures, switch to deterministic fallback, or proceed cleanly.
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => handleRetryAction('failed_categories')} loading={regenerating}>
                <ArrowsClockwise className="w-4 h-4" /> Retry Failed Categories
              </Button>
              <Button size="sm" variant="secondary" onClick={() => handleRetryAction('deterministic_fallback')} loading={regenerating}>
                Switch to Deterministic Fallback
              </Button>
              <Button size="sm" variant="secondary" onClick={() => handleGenerationAction('continue')}>
                Continue with Partial Coverage
              </Button>
              <Button size="sm" variant="danger" onClick={() => handleGenerationAction('abort')}>
                Cancel Session
              </Button>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 pt-2 border-t border-amber-200 dark:border-amber-900/50 text-xs">
            <div className="space-y-2">
              <p className="font-semibold">Configure Missing Fixtures (<code>key=value</code> per line)</p>
              <textarea
                className="input font-mono text-xs min-h-16 p-2"
                placeholder="user_id=1&#10;order_id=101"
                value={fixtureInput}
                onChange={(e) => setFixtureInput(e.target.value)}
              />
              <Button size="sm" variant="secondary" loading={configuringPrereqs} onClick={() => handleConfigureFixtures(true)}>
                Save Fixtures &amp; Retry Missing Checks
              </Button>
            </div>
            {suite?.ai_rejection_diagnostics && (
              <div className="rounded-lg border bg-[var(--app-surface)] p-3">
                <CandidateDiagnostics data={suite.ai_rejection_diagnostics} />
              </div>
            )}
          </div>
        </Card>
      )}

      {/* SUITE APPROVAL GATE */}
      {session?.waiting_reason === 'suite_approval' && (
        <Card className="p-5 space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h2 className="text-base font-semibold text-[var(--app-text)]">Review &amp; Approve Generated Suite</h2>
              <p className="text-xs text-[var(--app-text-muted)]">
                Approved revision becomes immutable before execution. Filter by category, endpoint, validation status, or source.
              </p>
            </div>
            <div className="flex items-center gap-2 text-xs">
              <Button size="sm" variant="secondary" onClick={() => setSelectedCases((suite?.cases || []).filter((c) => c.execution_eligible).map((c) => c.id))}>
                Select All Executable
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setSelectedCases([])}>
                Clear
              </Button>
            </div>
          </div>

          {/* Filters */}
          <div className="flex flex-wrap items-center gap-2.5 rounded-lg border bg-[var(--app-surface-muted)] p-3 text-xs">
            <Funnel className="w-4 h-4 text-[var(--app-text-muted)]" />
            <select className="input w-auto" aria-label="Filter by category" value={catFilter} onChange={(e) => setCatFilter(e.target.value)}>
              <option value="all">All Categories</option>
              {CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
            <select className="input w-auto max-w-xs" aria-label="Filter by endpoint" value={epFilter} onChange={(e) => setEpFilter(e.target.value)}>
              <option value="all">All Endpoints</option>
              {endpointOptions.map((ep) => <option key={ep} value={ep}>{ep}</option>)}
            </select>
            <select className="input w-auto" aria-label="Filter by validation status" value={valFilter} onChange={(e) => setValFilter(e.target.value)}>
              <option value="all">All Validation States</option>
              <option value="valid">Executable Only</option>
              <option value="invalid">Blocked / Invalid Only</option>
            </select>
            <select className="input w-auto" aria-label="Filter by generation source" value={sourceFilter} onChange={(e) => setSourceFilter(e.target.value)}>
              <option value="all">All Sources</option>
              <option value="deterministic">Deterministic</option>
              <option value="ai">AI Enhanced</option>
              <option value="cache">Cached Template</option>
            </select>
            <span className="ml-auto font-mono text-[var(--app-text-muted)]">
              Showing {filteredCases.length} / {suite?.cases.length ?? 0}
            </span>
          </div>

          {suite && (
            <div className="rounded-lg border p-3 text-xs flex flex-wrap items-center gap-2">
              <span className="font-semibold">Targeted Endpoint Regeneration:</span>
              <select className="input max-w-xs" value={regenerationUnit} onChange={(e) => setRegenerationUnit(e.target.value)} aria-label="Endpoint and category to regenerate">
                <option value="">Choose endpoint &amp; category...</option>
                {Array.from(new Set([...(suite.coverage?.entries || []), ...suite.cases]
                  .filter((item) => CATEGORIES.includes(item.category as any))
                  .map((item) => JSON.stringify([item.endpoint_id, item.category])))).sort().map((unit) => {
                  const [ep, cat] = JSON.parse(unit) as [string, string]
                  return <option key={unit} value={unit}>{ep} · {cat}</option>
                })}
              </select>
              <label className="flex items-center gap-1"><input type="checkbox" checked={bypassCache} onChange={(e) => setBypassCache(e.target.checked)} /> Bypass cache</label>
              <Button size="sm" variant="secondary" disabled={!regenerationUnit} loading={regenerating} onClick={handleRegenerate}>Regenerate</Button>
            </div>
          )}

          {!suite ? (
            <p className="text-sm text-[var(--app-text-muted)]">Loading generated suite…</p>
          ) : (
            <div className="max-h-[420px] overflow-y-auto space-y-2.5">
              {filteredCases.map((item) => {
                const isExploratory = item.metadata?.testing_approach === 'exploratory' || String(item.metadata?.scenario_intent || '').includes('exploratory')
                return (
                  <div key={item.id} className="rounded-lg border p-3 text-xs space-y-2">
                    <div className="flex items-start justify-between gap-2 flex-wrap">
                      <label className="flex items-center gap-2 cursor-pointer">
                        <input
                          type="checkbox"
                          disabled={!item.execution_eligible}
                          checked={selectedCases.includes(item.id)}
                          onChange={(e) => setSelectedCases((prev) => e.target.checked ? [...prev, item.id] : prev.filter((x) => x !== item.id))}
                        />
                        <span className="font-semibold text-sm text-[var(--app-text)]">{item.title}</span>
                      </label>
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <Badge variant="info" size="sm">{item.category}</Badge>
                        <Badge variant={isExploratory ? 'warning' : 'success'} size="sm">{isExploratory ? 'exploratory' : 'contract'}</Badge>
                        <Badge variant={item.execution_eligible ? 'success' : 'error'} size="sm">{item.execution_eligible ? 'executable' : 'blocked/invalid'}</Badge>
                        <span className="font-mono text-[11px] text-[var(--app-text-muted)]">{item.metadata?.generated_by}</span>
                      </div>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-1 text-[var(--app-text-muted)]">
                      <span>Request: <code className="text-[var(--app-text)]">{item.request?.method} {item.request?.path}</code></span>
                      <span>Expected Status: <code>{(item.expected as any)?.allowed_status_codes?.join(' / ') || item.expected?.status_code}</code></span>
                      <span>Identity: <code>{item.metadata?.identity || 'primary'}</code></span>
                    </div>
                    <details>
                      <summary className="cursor-pointer text-brand-600 font-medium">Preview sanitized request &amp; checks</summary>
                      <pre className="mt-2 overflow-auto whitespace-pre-wrap rounded bg-[var(--app-surface-muted)] p-2 font-mono text-[11px]">
                        {JSON.stringify({ checks: item.metadata?.coverage_check_ids || [], required_fixtures: item.metadata?.required_fixtures || [], request: item.request, expected: item.expected }, null, 2)}
                      </pre>
                    </details>
                    {item.validation_errors?.map((err) => <p key={err} className="text-rose-600 font-medium">{err}</p>)}
                    {approvalErrors[item.id]?.map((err) => <p key={err} className="text-rose-600 font-medium">{err}</p>)}
                    {editingId === item.id ? (
                      <div className="space-y-2 pt-1">
                        <textarea aria-label={`Edit ${item.title} JSON`} className="w-full min-h-48 rounded-lg border p-2 font-mono text-xs" value={editText} onChange={(e) => setEditText(e.target.value)} />
                        <div className="flex gap-2">
                          <Button size="sm" loading={savingCase} onClick={saveCase}>Save Case</Button>
                          <Button size="sm" variant="secondary" onClick={() => setEditingId(null)}>Cancel</Button>
                        </div>
                      </div>
                    ) : (
                      <Button size="sm" variant="ghost" onClick={() => {
                        setEditingId(item.id)
                        setEditText(JSON.stringify({ title: item.title, request: item.request, expected: item.expected, metadata: { identity: item.metadata?.identity || 'primary' } }, null, 2))
                      }}>Edit Request</Button>
                    )}
                  </div>
                )
              })}
            </div>
          )}

          {hasPartialGaps && (
            <label className="flex items-center gap-2 rounded-lg border border-amber-300 bg-amber-50/50 dark:bg-amber-950/20 p-3 text-xs cursor-pointer">
              <input type="checkbox" checked={partialAck} onChange={(e) => setPartialAck(e.target.checked)} />
              <span>I acknowledge this suite has blocked, pending, or failed coverage checks and want to proceed with the {selectedCases.length} selected executable test(s).</span>
            </label>
          )}

          <div className="flex items-center justify-between pt-2">
            <span className="text-xs text-[var(--app-text-muted)]">{selectedCases.length} executable test(s) selected for immutable suite approval.</span>
            <Button disabled={!selectedCases.length} loading={approving} onClick={handleApproveSuite}>
              Approve &amp; Execute {selectedCases.length} Test(s)
            </Button>
          </div>
        </Card>
      )}

      {/* PLAN APPROVAL BANNER */}
      {(session?.waiting_human || session?.status === 'waiting_approval') && session?.waiting_reason === 'plan_approval' && (
        <div className="p-4 rounded-xl bg-brand-50 border-2 border-brand-500 text-brand-900 dark:bg-brand-950/40 dark:text-brand-200 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div className="flex items-center gap-3">
            <WarningCircle className="w-6 h-6 text-brand-600 shrink-0" />
            <div>
              <p className="text-sm font-bold">Human Approval Required · Coverage Plan</p>
              <p className="text-xs text-[var(--app-text-muted)]">Inspect endpoints, selected categories, and prerequisite readiness before generation starts.</p>
            </div>
          </div>
          <Button size="sm" onClick={() => setPlanModalOpen(true)}>Review &amp; Approve Plan</Button>
        </div>
      )}

      {/* PIPELINE WORKFLOW & LIVE STREAM */}
      <Card className="p-5">
        <h2 className="text-sm font-semibold text-[var(--app-text)] mb-3">Pipeline Stages</h2>
        <ol className="grid gap-3 md:grid-cols-6">
          {AGENT_STEPS.map((s, idx) => {
            const stage = session?.stages?.[s.stage]
            const status = stage?.status || 'pending'
            const progress = stage?.progress
            const complete = status === 'completed' || status === 'skipped'
            const failed = status === 'failed'
            const waiting = status === 'waiting'
            const active = status === 'running'
            return (
              <li key={s.id} className={`rounded-lg border p-3 text-xs ${complete ? 'border-emerald-300 bg-emerald-50/40 dark:bg-emerald-950/20' : failed ? 'border-rose-300 bg-rose-50/40' : active ? 'border-brand-400 bg-brand-50/40' : waiting ? 'border-amber-300 bg-amber-50/40' : ''}`}>
                <div className="flex items-center justify-between">
                  <span className="font-mono text-[10px] text-[var(--app-text-muted)]">{String(idx + 1).padStart(2, '0')}</span>
                  {complete ? <CheckCircle className="w-4 h-4 text-emerald-500" /> : failed ? <XCircle className="w-4 h-4 text-rose-500" /> : active ? <Lightning className="w-4 h-4 text-brand-600" /> : <Clock className="w-4 h-4 text-zinc-400" />}
                </div>
                <p className="mt-2 font-semibold text-[var(--app-text)]">{s.name}</p>
                <p className="text-[11px] text-[var(--app-text-muted)] capitalize">{status.replace(/_/g, ' ')}</p>
                {progress?.total ? <p className="mt-1 font-mono text-[10px] tabular-nums">{progress.done}/{progress.total}</p> : null}
              </li>
            )
          })}
        </ol>
      </Card>

      {session?.run_id && evidence.data && (
        <Card className="p-5"><AssessmentEvidence data={evidence.data.data} runId={session.run_id} /></Card>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_340px]">
        <Card className="overflow-hidden p-0">
          <div className="flex items-center justify-between border-b px-5 py-3.5">
            <h2 className="text-sm font-semibold text-[var(--app-text)]">Live Agent Event Log</h2>
            <span className="font-mono text-xs text-[var(--app-text-muted)]">{events.length} events</span>
          </div>
          <div className="terminal-panel m-4 max-h-[380px] overflow-y-auto p-3">
            {events.length === 0 ? (
              <div className="py-10 text-center text-sm text-[#aeb6c4]">Waiting for pipeline events…</div>
            ) : events.map((ev, i) => (
              <div key={ev.event_id || i} className="border-b border-white/10 px-2 py-2.5 last:border-0">
                <div className="flex justify-between font-mono text-[10px] text-[#aeb6c4]">
                  <span className="text-[#bbc4ff]">{ev.agent} / {ev.step}</span>
                  <span>{new Date(ev.ts).toLocaleTimeString()}</span>
                </div>
                <p className="mt-1 text-xs text-[#edf0f5]">{ev.message}</p>
              </div>
            ))}
          </div>
        </Card>
        <Card className="p-5 space-y-3">
          <h2 className="text-sm font-semibold text-[var(--app-text)]">Recent AI Calls</h2>
          <p className="text-xs text-[var(--app-text-muted)]">Latency total: {aiCalls.length ? `${(totalLatency / 1000).toFixed(2)}s` : '—'}</p>
          {aiCalls.length ? (
            <ul className="space-y-2 text-xs">
              {aiCalls.map((c) => (
                <li key={c.id} className="rounded border p-2">
                  <p className="font-medium">{c.stage} · {c.actual_provider} · {c.status}</p>
                  <p className="text-[var(--app-text-muted)]">{c.actual_model || c.requested_model} · {c.tokens_used ?? '—'} tokens</p>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-[var(--app-text-muted)]">No AI calls recorded yet.</p>
          )}
        </Card>
      </div>

      <Modal
        isOpen={planModalOpen}
        onClose={() => { setPlanModalOpen(false); setDismissedVersion(session?.plan_version ?? 0) }}
        title="Approve Test Plan Strategy"
        description="Review planned test categories, blocked prerequisites, and endpoint scope."
        size="lg"
      >
        <div className="space-y-4">
          <div className="p-3 rounded-xl border bg-[var(--app-surface-muted)] max-h-72 overflow-auto space-y-2">
            {(session?.plan?.endpoints || []).map((ep, idx) => (
              <div key={ep.endpoint_id || idx} className="p-2.5 rounded-lg border bg-[var(--app-surface)] flex items-center justify-between text-xs gap-2">
                <div>
                  <span className="font-bold text-brand-600 font-mono mr-2">{ep.method}</span>
                  <span className="font-mono">{ep.path}</span>
                </div>
                <div className="flex flex-wrap gap-1">
                  {ep.categories.map((c) => (
                    <Badge key={c} size="sm" variant="default">{c}</Badge>
                  ))}
                </div>
              </div>
            ))}
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="secondary" onClick={() => handleApprovePlan(false)} disabled={approving}>
              <ThumbsDown className="w-4 h-4" /> Reject
            </Button>
            <Button onClick={() => handleApprovePlan(true)} loading={approving}>
              <ThumbsUp className="w-4 h-4" /> Approve Plan &amp; Generate
            </Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
