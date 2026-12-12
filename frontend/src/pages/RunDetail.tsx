import { useMemo, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import {
  useRun,
  useRunAnalysis,
  useRunFindings,
  useRunResults,
  useCancelRun,
  useAnalyzeRun,
  useRetryRunAnalysis,
  useGenerateReport,
  useReportByRun,
} from '../hooks/useRuns'
import { runsApi, Finding } from '../api/endpoints'
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from '../components/ui/Card'
import { Button } from '../components/ui/Button'
import { Badge, StatusBadge } from '../components/ui/Badge'
import { Table, Pagination } from '../components/ui/Table'
import { Modal, ConfirmDialog } from '../components/ui/Modal'
import { AssessmentEvidence } from '../components/AssessmentEvidence'
import { useQuery } from '@tanstack/react-query'
import { reportsApi } from '../api/endpoints'
import {
  PlayCircle,
  FileText,
  Brain,
  ArrowsClockwise,
  Download,
  ShieldCheck,
  CheckCircle,
  XCircle,
  WarningCircle,
} from '@phosphor-icons/react'
import { clsx } from 'clsx'
import { formatDistanceToNow } from 'date-fns'
import toast from 'react-hot-toast'

type RunTab = 'overview' | 'results' | 'analysis' | 'owasp' | 'evidence' | 'config'

const TABS: Array<{ id: RunTab; label: string }> = [
  { id: 'overview', label: 'Overview' },
  { id: 'results', label: 'Test Results' },
  { id: 'analysis', label: 'AI Analysis' },
  { id: 'owasp', label: 'OWASP Coverage' },
  { id: 'evidence', label: 'Evidence' },
  { id: 'config', label: 'Configuration' },
]

export function RunDetail() {
  const { runId } = useParams<{ runId: string }>()
  const [activeTab, setActiveTab] = useState<RunTab>('overview')
  const [resultPage, setResultPage] = useState(1)
  const [resultPageSize] = useState(50)
  const [statusFilter, setStatusFilter] = useState<string>('')
  const [categoryFilter, setCategoryFilter] = useState<string>('')
  const [reportDialogOpen, setReportDialogOpen] = useState(false)
  const [reportFormat, setReportFormat] = useState<'html' | 'pdf' | 'both'>('both')
  const [confirmCancelOpen, setConfirmCancelOpen] = useState(false)
  const [reviewingId, setReviewingId] = useState<string | null>(null)

  const { data: runData, isLoading: runLoading, refetch: refetchRun } = useRun(runId!)
  const run = runData?.data
  const analysisRunning = run?.analysis_status === 'pending' || run?.analysis_status === 'running'

  const { data: resultsData, isFetching: resultsFetching } = useRunResults(
    runId!,
    resultPage,
    resultPageSize,
    statusFilter || undefined,
    categoryFilter || undefined
  )
  const { data: analysisData, refetch: refetchAnalysis } = useRunAnalysis(runId!, analysisRunning)
  const { data: findingsData, refetch: refetchFindings } = useRunFindings(runId!, analysisRunning)
  const { data: existingReportData } = useReportByRun(runId!)
  const reportSnapshot = useQuery({
    queryKey: ['run-evidence-json', runId, run?.analysis_revision],
    queryFn: () => reportsApi.exportJson(runId!),
    enabled: !!runId && activeTab === 'evidence',
  })

  const cancelMutation = useCancelRun()
  const analyzeMutation = useAnalyzeRun()
  const retryAnalysisMutation = useRetryRunAnalysis()
  const generateReportMutation = useGenerateReport()

  const runAnalysis = analysisData?.data
  const findings = findingsData?.data.findings || []
  const results = resultsData?.data.results || []
  const existingReport = existingReportData?.data
  const isPolling = run?.status === 'running' || run?.status === 'pending' || analysisRunning

  const handleAnalyze = async () => {
    try {
      await analyzeMutation.mutateAsync(runId!)
      setActiveTab('analysis')
      toast.success('AI analysis & evidence review started')
      await refetchRun()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to start analysis')
    }
  }

  const handleRetryAnalysis = async () => {
    try {
      await retryAnalysisMutation.mutateAsync(runId!)
      setActiveTab('analysis')
      toast.success('Retrying AI analysis while preserving existing evidence & reviews')
      await refetchRun()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Retry failed')
    }
  }

  const handleFindingDecision = async (finding: Finding, decision: 'confirmed' | 'dismissed' | 'reopened') => {
    setReviewingId(finding.finding_id)
    try {
      await runsApi.reviewFinding(runId!, finding.finding_id, decision)
      toast.success(`Finding marked as ${decision}`)
      await Promise.all([refetchFindings(), refetchAnalysis()])
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Review update failed')
    } finally {
      setReviewingId(null)
    }
  }

  const handleExportAnalysisJson = () => {
    if (!runAnalysis) return
    const blob = new Blob([JSON.stringify(runAnalysis, null, 2)], { type: 'application/json' })
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `run_analysis_${runId}.json`
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.URL.revokeObjectURL(url)
  }

  const handleCancel = async () => {
    try {
      await cancelMutation.mutateAsync(runId!)
      toast.success('Run cancelled')
      await refetchRun()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to cancel')
    } finally {
      setConfirmCancelOpen(false)
    }
  }

  const handleGenerateReport = async () => {
    try {
      await generateReportMutation.mutateAsync({ runId: runId!, format: reportFormat })
      toast.success('Report generated')
      setReportDialogOpen(false)
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to generate report')
    }
  }

  const categoryBreakdown = useMemo(() => {
    const ai = runAnalysis?.structured_ai_analysis
    const det = runAnalysis?.deterministic_summary?.by_category || {}
    return [
      { key: 'functional', title: 'Functional Testing', ai: ai?.functional_analysis, det: det.functional },
      { key: 'edge', title: 'Edge-Case Testing', ai: ai?.edge_analysis, det: det.edge },
      { key: 'malformed', title: 'Malformed-Input Testing', ai: ai?.malformed_analysis, det: det.malformed },
      { key: 'security', title: 'Security Testing', ai: ai?.security_analysis, det: det.security },
    ]
  }, [runAnalysis])

  if (runLoading && !run) {
    return (
      <div className="space-y-4 py-6">
        <div className="h-8 w-64 rounded bg-zinc-200 dark:bg-zinc-800" />
        <div className="h-32 w-full rounded-xl bg-zinc-200/70 dark:bg-zinc-800/70" />
      </div>
    )
  }

  if (!run) {
    return (
      <div className="text-center py-12">
        <PlayCircle className="h-12 w-12 text-zinc-400 mx-auto mb-3" />
        <p className="text-[var(--app-text-muted)]">Run not found</p>
      </div>
    )
  }

  const canCancel = run.status === 'running' || run.status === 'pending'
  const canAnalyze = run.status === 'completed' || run.status === 'completed_with_errors'
  const metrics = runAnalysis?.deterministic_summary?.metrics
  const aiSummary = runAnalysis?.structured_ai_analysis
  const owaspRows = runAnalysis?.deterministic_summary?.owasp_matrix || []

  return (
    <div className="space-y-5 page-enter">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <Link to="/runs" className="text-xs text-[var(--app-text-muted)] hover:underline mb-1 inline-block">
            ← Back to Runs
          </Link>
          <h1 className="text-2xl font-semibold text-[var(--app-text)]">{run.name}</h1>
          <p className="text-xs text-[var(--app-text-muted)] mt-1">
            Categories: {run.config.categories.join(', ')} · Concurrency: {run.config.concurrency} · Timeout: {run.config.timeout_seconds}s
          </p>
        </div>
        <div className="flex items-center gap-2.5 flex-wrap">
          <StatusBadge status={run.status} />
          {isPolling && <Badge variant="info" size="sm">Syncing…</Badge>}
          {canCancel && <Button variant="secondary" size="sm" onClick={() => setConfirmCancelOpen(true)}>Cancel</Button>}
          {canAnalyze && (
            <Button variant="primary" size="sm" onClick={handleAnalyze} loading={analyzeMutation.isPending || analysisRunning} disabled={analysisRunning}>
              <Brain className="h-4 w-4" />
              {analysisRunning ? 'Analyzing…' : runAnalysis?.structured_ai_analysis ? 'Reanalyze' : 'Analyze'}
            </Button>
          )}
          {canAnalyze && (
            <Button variant="secondary" size="sm" onClick={() => setReportDialogOpen(true)}>
              <FileText className="h-4 w-4" /> Report
            </Button>
          )}
        </div>
      </div>

      {/* Accessible Tab Bar */}
      <div role="tablist" aria-label="Run workspace sections" className="flex items-center gap-1 overflow-x-auto border-b">
        {TABS.map((t) => {
          const selected = activeTab === t.id
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => setActiveTab(t.id)}
              className={clsx(
                'relative shrink-0 px-4 py-2.5 text-xs font-semibold transition-colors whitespace-nowrap focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500',
                selected
                  ? 'text-brand-600 border-b-2 border-brand-600'
                  : 'text-[var(--app-text-muted)] hover:text-[var(--app-text)]'
              )}
            >
              {t.label}
              {t.id === 'analysis' && runAnalysis?.analysis_status && (
                <span className="ml-1.5 font-mono text-[10px] opacity-80">
                  ({runAnalysis.analysis_source === 'ai' ? 'AI' : 'Det'})
                </span>
              )}
            </button>
          )
        })}
      </div>

      {/* TAB 1: OVERVIEW */}
      {activeTab === 'overview' && (
        <div className="space-y-5">
          <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3 tabular-nums">
            {[
              { label: 'Executed / Total', val: `${run.summary.total}`, cls: 'text-[var(--app-text)]' },
              { label: 'Passed', val: `${run.summary.passed}`, cls: 'text-emerald-600' },
              { label: 'Failed', val: `${run.summary.failed}`, cls: 'text-rose-600' },
              { label: 'Observed (Exploratory)', val: `${run.summary.observed ?? metrics?.observed ?? 0}`, cls: 'text-amber-600' },
              { label: 'Blocked', val: `${run.summary.blocked}`, cls: 'text-zinc-500' },
              { label: 'Duration', val: `${run.summary.duration_seconds?.toFixed(1)}s`, cls: 'text-[var(--app-text)]' },
            ].map((stat) => (
              <Card key={stat.label} padding="md">
                <p className="text-[11px] text-[var(--app-text-muted)]">{stat.label}</p>
                <p className={`text-2xl font-bold mt-1 ${stat.cls}`}>{stat.val}</p>
              </Card>
            ))}
          </div>

          {aiSummary && (
            <Card className="p-5 space-y-2">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <h2 className="text-sm font-semibold text-[var(--app-text)]">Latest Assessment Interpretation</h2>
                <div className="flex items-center gap-2">
                  <Badge variant={runAnalysis?.analysis_source === 'ai' ? 'info' : 'gray'} size="sm">
                    {runAnalysis?.analysis_source === 'ai' ? `AI (${runAnalysis?.model || 'provider'})` : 'Deterministic Fallback'}
                  </Badge>
                  <Button size="sm" variant="ghost" onClick={() => setActiveTab('analysis')}>Open Full AI Analysis →</Button>
                </div>
              </div>
              <p className="text-sm text-[var(--app-text)]">{aiSummary.executive_summary}</p>
            </Card>
          )}
        </div>
      )}

      {/* TAB 2: TEST RESULTS */}
      {activeTab === 'results' && (
        <Card>
          <CardHeader>
            <div className="flex items-center justify-between flex-wrap gap-3">
              <div>
                <CardTitle>Persisted Test Results</CardTitle>
                <CardDescription>{resultsData?.data.total ?? 0} persisted records {resultsFetching ? '(updating…)' : ''}</CardDescription>
              </div>
              <div className="flex items-center gap-2">
                <select className="input w-auto text-xs" value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setResultPage(1) }}>
                  <option value="">All Status</option>
                  <option value="passed">Passed</option>
                  <option value="failed">Failed</option>
                  <option value="observed">Observed (Exploratory)</option>
                  <option value="blocked">Blocked</option>
                  <option value="error">Error</option>
                  <option value="skipped">Skipped</option>
                </select>
                <select className="input w-auto text-xs" value={categoryFilter} onChange={(e) => { setCategoryFilter(e.target.value); setResultPage(1) }}>
                  <option value="">All Categories</option>
                  <option value="functional">Functional</option>
                  <option value="edge">Edge</option>
                  <option value="malformed">Malformed</option>
                  <option value="security">Security</option>
                </select>
              </div>
            </div>
          </CardHeader>
          <CardContent>
            <Table
              columns={[
                { key: 'category', header: 'Category', width: '110px' },
                { key: 'endpoint_id', header: 'Endpoint' },
                { key: 'status', header: 'Status', width: '110px' },
                { key: 'duration_ms', header: 'Latency', width: '100px' },
                { key: 'actions', header: '', width: '70px' },
              ]}
              data={results}
              keyExtractor={(r) => r.id}
              loading={false}
              emptyMessage="No test results match the current filter"
            >
              {({ row }) => (
                <>
                  <td><Badge variant="default" className="capitalize">{row.category}</Badge></td>
                  <td className="font-mono text-xs max-w-[300px] truncate">{row.endpoint_id}</td>
                  <td><StatusBadge status={row.status} /></td>
                  <td className="text-xs font-mono tabular-nums text-[var(--app-text-muted)]">{row.duration_ms == null ? '—' : `${row.duration_ms.toFixed(1)} ms`}</td>
                  <td>
                    <Link to={`/runs/${runId}/results/${row.id}`} className="text-xs font-semibold text-brand-600 hover:underline">
                      Inspect
                    </Link>
                  </td>
                </>
              )}
            </Table>
            {resultsData && resultsData.data.total > resultPageSize && (
              <Pagination
                currentPage={resultPage}
                totalPages={Math.ceil(resultsData.data.total / resultPageSize)}
                onPageChange={setResultPage}
                pageSize={resultPageSize}
                totalItems={resultsData.data.total}
              />
            )}
          </CardContent>
        </Card>
      )}

      {/* TAB 3: AI ANALYSIS WORKSPACE */}
      {activeTab === 'analysis' && (
        <div className="space-y-5">
          {/* AI Analysis Header */}
          <Card className="p-5">
            <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4">
              <div>
                <div className="flex items-center gap-2 flex-wrap">
                  <Brain className="w-5 h-5 text-brand-600" />
                  <h2 className="text-base font-semibold text-[var(--app-text)]">Post-Execution AI Analysis Workspace</h2>
                  <Badge variant={runAnalysis?.analysis_source === 'ai' ? 'success' : 'warning'} size="sm">
                    {runAnalysis?.analysis_source === 'ai' ? 'AI Completed' : 'Deterministic Evidence Fallback'}
                  </Badge>
                </div>
                <p className="text-xs text-[var(--app-text-muted)] mt-1">
                  Evidence review: <strong>{runAnalysis?.evidence_review_status || run.evidence_review_status || 'pending'}</strong> · AI analysis: <strong>{runAnalysis?.ai_analysis_status || run.analysis_status || 'not_started'}</strong>
                  {runAnalysis?.provider && ` · Provider: ${runAnalysis.provider} (${runAnalysis.model || 'model'})`}
                  {runAnalysis?.generated_at && ` · Updated ${formatDistanceToNow(new Date(runAnalysis.generated_at), { addSuffix: true })}`}
                </p>
              </div>
              <div className="flex items-center gap-2 flex-wrap">
                {canAnalyze && (
                  <>
                    <Button size="sm" variant="secondary" onClick={handleAnalyze} loading={analyzeMutation.isPending || analysisRunning}>
                      <ArrowsClockwise className="w-4 h-4" /> Reanalyze
                    </Button>
                    <Button size="sm" variant="secondary" onClick={handleRetryAnalysis} loading={retryAnalysisMutation.isPending}>
                      Retry Incomplete
                    </Button>
                  </>
                )}
                <Button size="sm" variant="secondary" onClick={handleExportAnalysisJson} disabled={!runAnalysis}>
                  <Download className="w-4 h-4" /> Export Analysis
                </Button>
              </div>
            </div>
            {runAnalysis?.error_code && (
              <p className="mt-3 text-xs rounded-lg border border-amber-300 bg-amber-50/50 dark:bg-amber-950/20 px-3 py-2 text-amber-900 dark:text-amber-200">
                Provider note: <code>{runAnalysis.error_code}</code> — Deterministic findings, reviews, and fallback summary are preserved cleanly.
              </p>
            )}
          </Card>

          {/* Executive Summary & Measured Metrics */}
          <div className="grid grid-cols-1 lg:grid-cols-3 gap-5">
            <Card className="lg:col-span-2 p-5 space-y-3">
              <h3 className="text-sm font-semibold text-[var(--app-text)]">Executive Summary &amp; Interpretation</h3>
              <p className="text-sm leading-relaxed text-[var(--app-text)]">
                {aiSummary?.executive_summary || 'Click Analyze to run deterministic classification and AI post-execution interpretation.'}
              </p>
              {aiSummary?.overall_interpretation && (
                <p className="text-xs text-[var(--app-text-muted)]">{aiSummary.overall_interpretation}</p>
              )}
              {(aiSummary?.key_observations?.length || 0) > 0 && (
                <ul className="list-disc pl-5 text-xs space-y-1 text-[var(--app-text)]">
                  {aiSummary!.key_observations.map((obs, idx) => <li key={idx}>{obs}</li>)}
                </ul>
              )}
            </Card>
            <Card className="p-5 space-y-2 text-xs tabular-nums">
              <h3 className="text-sm font-semibold text-[var(--app-text)]">Measured Metrics</h3>
              <div className="grid grid-cols-2 gap-2 pt-1">
                <div>Generated: <strong>{metrics?.total_generated ?? '—'}</strong></div>
                <div>Validated: <strong>{metrics?.total_validated ?? '—'}</strong></div>
                <div>Executed: <strong>{metrics?.total_executed ?? run.summary.total}</strong></div>
                <div>Passed: <strong className="text-emerald-600">{metrics?.passed ?? run.summary.passed}</strong></div>
                <div>Failed: <strong className="text-rose-600">{metrics?.failed ?? run.summary.failed}</strong></div>
                <div>Observed: <strong className="text-amber-600">{metrics?.observed ?? run.summary.observed ?? 0}</strong></div>
                <div>Security Candidates: <strong>{metrics?.security_observations ?? findings.filter((f) => f.classification === 'security').length}</strong></div>
                <div>Reviewed Findings: <strong>{metrics?.reviewed_findings ?? 0}</strong></div>
              </div>
              {runAnalysis?.deterministic_summary?.performance && (
                <p className="pt-2 border-t text-[var(--app-text-muted)]">
                  Latency avg {runAnalysis.deterministic_summary.performance.avg_ms ?? '—'}ms · p95 {runAnalysis.deterministic_summary.performance.p95_ms ?? '—'}ms
                </p>
              )}
            </Card>
          </div>

          {/* Expandable Test Category Analysis */}
          <Card className="p-5 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--app-text)]">Analysis by Test Category</h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {categoryBreakdown.map((item) => (
                <details key={item.key} open className="rounded-xl border p-3.5 text-xs space-y-1.5">
                  <summary className="cursor-pointer font-semibold text-[var(--app-text)] flex items-center justify-between">
                    <span>{item.title}</span>
                    {item.det && (
                      <span className="font-mono text-[11px] tabular-nums text-[var(--app-text-muted)]">
                        {item.det.executed}/{item.det.generated} exec · {item.det.passed}P / {item.det.failed}F / {item.det.observed}O
                      </span>
                    )}
                  </summary>
                  <p className="text-[var(--app-text)] pt-1">{item.ai?.outcome_interpretation || 'No interpretation recorded.'}</p>
                  {(item.ai?.missing_coverage?.length || 0) > 0 && (
                    <p className="text-amber-700 dark:text-amber-300">Gaps: {item.ai!.missing_coverage.join('; ')}</p>
                  )}
                </details>
              ))}
            </div>
          </Card>

          {/* Evidence-Backed Findings + Human Review */}
          <Card className="p-5 space-y-4">
            <div className="flex items-center justify-between flex-wrap gap-2">
              <div>
                <h3 className="text-sm font-semibold text-[var(--app-text)]">Findings &amp; Observations ({findings.length})</h3>
                <p className="text-xs text-[var(--app-text-muted)]">Human reviewer confirmations and dismissals are never overwritten by AI reanalysis.</p>
              </div>
            </div>
            {findings.length === 0 ? (
              <div className="rounded-xl border bg-[var(--app-surface-muted)] p-4 text-xs text-[var(--app-text-muted)]">
                Zero findings or security candidates were recorded for this run. This establishes compliant behavior only within the tested scope — not exhaustive security.
              </div>
            ) : (
              <div className="space-y-3">
                {findings.map((f) => (
                  <div key={f.finding_id} className="rounded-xl border p-4 text-xs space-y-2">
                    <div className="flex items-start justify-between gap-2 flex-wrap">
                      <div>
                        <p className="text-sm font-semibold text-[var(--app-text)]">{f.title || 'Observation'} · <code className="text-xs">{f.endpoint_id}</code></p>
                        <p className="text-[var(--app-text-muted)] mt-0.5">
                          Category: {f.category} · Classification: {f.classification} · Interpretation: {f.interpretation} · Review: <strong className="uppercase">{f.confirmation_status || 'inconclusive'}</strong>
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5">
                        <Button size="sm" variant={f.confirmation_status === 'confirmed' ? 'primary' : 'secondary'} disabled={reviewingId === f.finding_id} onClick={() => handleFindingDecision(f, 'confirmed')}>
                          <CheckCircle className="w-3.5 h-3.5" /> Confirm
                        </Button>
                        <Button size="sm" variant={f.confirmation_status === 'dismissed' ? 'danger' : 'secondary'} disabled={reviewingId === f.finding_id} onClick={() => handleFindingDecision(f, 'dismissed')}>
                          <XCircle className="w-3.5 h-3.5" /> Dismiss
                        </Button>
                      </div>
                    </div>
                    {f.confidence_reason && <p className="text-[var(--app-text)]">{f.confidence_reason}</p>}
                    {f.ai_explanation && (
                      <div className="rounded-lg border bg-[var(--app-surface-muted)] p-3 space-y-1">
                        <p className="font-semibold">AI Explanation ({f.ai_explanation.model || 'provider'}):</p>
                        <p>{f.ai_explanation.plain_language}</p>
                        {f.ai_explanation.technical_interpretation && <p className="text-[var(--app-text-muted)]">{f.ai_explanation.technical_interpretation}</p>}
                      </div>
                    )}
                    <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--app-text-muted)]">
                      <span>Mismatch: <code>{f.observed_mismatch || '—'}</code></span>
                      <span>Evidence IDs: {(f.evidence_result_ids || []).slice(0, 4).map((rid) => (
                        <Link key={rid} to={`/runs/${runId}/results/${rid}`} className="text-brand-600 hover:underline mr-1.5">{rid.slice(-6)}</Link>
                      ))}</span>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>

          {/* Remediation Roadmap & Root-Cause Hypotheses */}
          <Card className="p-5 space-y-3">
            <h3 className="text-sm font-semibold text-[var(--app-text)]">Prioritized Remediation Roadmap &amp; Hypotheses</h3>
            {(aiSummary?.root_cause_hypotheses?.length || 0) > 0 && (
              <div className="space-y-1.5">
                <p className="text-xs font-semibold text-[var(--app-text-muted)]">Root-Cause Hypotheses (require verification):</p>
                {aiSummary!.root_cause_hypotheses.map((h, idx) => (
                  <div key={idx} className="rounded-lg border p-2.5 text-xs">
                    <span className="font-semibold">{h.title} (Hypothesis):</span> {h.hypothesis}
                  </div>
                ))}
              </div>
            )}
            {(aiSummary?.remediation_recommendations?.length || 0) > 0 ? (
              <div className="space-y-2">
                {aiSummary!.remediation_recommendations.map((rec, idx) => (
                  <div key={idx} className="rounded-lg border p-3 text-xs space-y-1">
                    <div className="flex items-center gap-2">
                      <Badge variant={rec.priority === 'critical' || rec.priority === 'high' ? 'error' : 'warning'} size="sm">{rec.priority}</Badge>
                      <span className="font-semibold text-[var(--app-text)]">{rec.action}</span>
                    </div>
                    {rec.rationale && <p className="text-[var(--app-text-muted)]">{rec.rationale}</p>}
                    {rec.implementation_guidance && <p>{rec.implementation_guidance}</p>}
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-[var(--app-text-muted)]">No remediation items generated for this run.</p>
            )}
            {(runAnalysis?.limitations?.length || 0) > 0 && (
              <div className="pt-2 border-t text-xs text-[var(--app-text-muted)]">
                <p className="font-semibold mb-1">Coverage Limitations:</p>
                <ul className="list-disc pl-5 space-y-0.5">{runAnalysis!.limitations.map((l, i) => <li key={i}>{l}</li>)}</ul>
              </div>
            )}
          </Card>
        </div>
      )}

      {/* TAB 4: 10-CATEGORY OWASP MATRIX */}
      {activeTab === 'owasp' && (
        <Card className="p-5 space-y-4">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-brand-600" />
            <div>
              <h2 className="text-sm font-semibold text-[var(--app-text)]">OWASP API Security Top 10 (2023) Matrix</h2>
              <p className="text-xs text-[var(--app-text-muted)]">Distinguishes candidate findings, reviewer confirmations, simulated checks, and untested categories.</p>
            </div>
          </div>
          <div tabIndex={0} role="region" aria-label="OWASP API Top 10 coverage matrix" className="table-container">
            <table className="table">
              <thead>
                <tr>
                  <th scope="col">OWASP ID</th>
                  <th scope="col">Category</th>
                  <th scope="col">Gen / Exec</th>
                  <th scope="col">Candidate</th>
                  <th scope="col">Confirmed / Dismissed</th>
                  <th scope="col">Simulated</th>
                  <th scope="col">Status</th>
                </tr>
              </thead>
              <tbody className="tabular-nums text-xs">
                {owaspRows.length > 0 ? owaspRows.map((row) => (
                  <tr key={row.owasp_category}>
                    <td className="font-mono font-semibold">{row.owasp_category}</td>
                    <td>{row.name}</td>
                    <td>{row.generated} / {row.executed}</td>
                    <td>{row.candidate_findings}</td>
                    <td>{row.confirmed_findings} / {row.dismissed_findings}</td>
                    <td>{row.simulated ? 'Yes' : 'No'}</td>
                    <td>
                      <Badge variant={row.status === 'confirmed' ? 'error' : row.status === 'candidate_finding' ? 'warning' : row.status === 'no_issue_observed' ? 'success' : 'gray'} size="sm">
                        {row.status.replace(/_/g, ' ')}
                      </Badge>
                    </td>
                  </tr>
                )) : (
                  <tr>
                    <td colSpan={7} className="text-center py-6 text-[var(--app-text-muted)]">
                      Click Analyze or wait for run completion to compute the 10-category OWASP matrix.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </Card>
      )}

      {/* TAB 5: EVIDENCE */}
      {activeTab === 'evidence' && (
        <Card className="p-5">
          {reportSnapshot.data?.data ? (
            <AssessmentEvidence data={reportSnapshot.data.data} runId={runId!} />
          ) : (
            <p className="text-sm text-[var(--app-text-muted)]">Loading persisted run evidence…</p>
          )}
        </Card>
      )}

      {/* TAB 6: CONFIGURATION */}
      {activeTab === 'config' && (
        <Card className="p-5 space-y-3 text-xs">
          <h2 className="text-sm font-semibold text-[var(--app-text)]">Run Execution Configuration</h2>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div>Mode: <strong className="uppercase">{(run.config as any).mode || 'local'}</strong></div>
            <div>Trigger: <strong className="capitalize">{run.trigger}</strong></div>
            <div>Concurrency: <strong>{run.config.concurrency}</strong></div>
            <div>Timeout: <strong>{run.config.timeout_seconds}s</strong></div>
            <div>Target Override: <code>{run.config.base_url_override || 'Specification default'}</code></div>
            <div>Categories: <strong>{run.config.categories.join(', ')}</strong></div>
          </div>
          {existingReport?.outdated && (
            <div className="rounded-lg border border-amber-300 bg-amber-50/40 p-3 text-amber-900 dark:text-amber-200 flex items-center gap-2">
              <WarningCircle className="w-4 h-4 shrink-0" />
              <span>Saved report is outdated relative to analysis revision <code>{run.analysis_revision?.slice(0, 8)}</code>.</span>
            </div>
          )}
        </Card>
      )}

      <ConfirmDialog
        isOpen={confirmCancelOpen}
        onClose={() => setConfirmCancelOpen(false)}
        onConfirm={handleCancel}
        title="Cancel Test Run"
        message="Are you sure you want to cancel this running test run?"
        confirmText="Cancel Run"
        variant="danger"
        loading={cancelMutation.isPending}
      />

      <Modal isOpen={reportDialogOpen} onClose={() => setReportDialogOpen(false)} title="Generate Assessment Report">
        <div className="space-y-5">
          <div className="grid grid-cols-3 gap-3">
            {(['both', 'html', 'pdf'] as const).map((fmt) => (
              <button
                key={fmt}
                type="button"
                onClick={() => setReportFormat(fmt)}
                className={clsx(
                  'p-3.5 rounded-xl border-2 text-xs font-semibold uppercase',
                  reportFormat === fmt ? 'border-brand-500 bg-brand-50 dark:bg-brand-900/20' : 'border-zinc-200 dark:border-zinc-700'
                )}
              >
                {fmt === 'both' ? 'HTML + PDF + JSON + CSV' : fmt}
              </button>
            ))}
          </div>
          <div className="flex justify-end gap-2 border-t pt-3">
            <Button variant="secondary" onClick={() => setReportDialogOpen(false)}>Cancel</Button>
            <Button onClick={handleGenerateReport} loading={generateReportMutation.isPending}>Generate</Button>
          </div>
        </div>
      </Modal>
    </div>
  )
}
