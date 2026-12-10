import { useState } from 'react'
import type { BodyEvidence } from '../api/endpoints'
import { Link, useParams } from 'react-router-dom'
import { useRunResult, useAnalyzeRun } from '../hooks/useRuns'
import { Button } from '../components/ui/Button'
import toast from 'react-hot-toast'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '../components/ui/Card'
import { Badge, SeverityBadge, StatusBadge } from '../components/ui/Badge'

function Json({ value }: { value: unknown }) {
  return <pre className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg bg-zinc-950 p-3 text-xs text-zinc-100">{JSON.stringify(value, null, 2)}</pre>
}

function Body({ info }: { info?: BodyEvidence }) {
  if (!info) return <p>Body evidence unavailable.</p>
  if (info.body_unavailable_reason) return <p>{info.body_unavailable_reason}{info.body_truncated && ' (truncated)'}</p>
  if (!info.body_present) return <p>No body.</p>
  return <><p>{info.body_size_bytes === 0 ? 'Intentionally empty body' : info.body_format}
    {info.body_redacted && ' · Sensitive values redacted'}
    {info.body_size_bytes != null && ` · ${info.body_size_bytes} bytes`}</p><Json value={info.body_content} /></>
}

function Tabs({ tabs, current, select }: { tabs: string[]; current: string; select: (name: string) => void }) {
  return <div className="flex flex-wrap gap-1">{tabs.map(name =>
    <button type="button" key={name} aria-pressed={current === name} onClick={() => select(name)}
      className={`rounded px-2 py-1 text-xs ${name === current ? 'bg-brand-600 text-white' : 'border'}`}>{name}</button>)}</div>
}

export function RunResultDetail() {
  const { runId = '', resultId = '' } = useParams<{ runId: string; resultId: string }>()
  const { data, isLoading, error, refetch } = useRunResult(runId, resultId)
  const analyze = useAnalyzeRun()
  const result = data?.data
  const [requestTab, setRequestTab] = useState('Overview')
  const [responseTab, setResponseTab] = useState('Overview')
  const [showPlan, setShowPlan] = useState(false)
  const [showTechnicalJson, setShowTechnicalJson] = useState(false)

  if (isLoading) return <div className="flex justify-center py-12"><div className="h-8 w-8 animate-spin rounded-full border-3 border-brand-500 border-t-transparent" /></div>
  if (error || !result) return <div className="space-y-4"><Link to={`/runs/${runId}`} className="text-sm text-brand-600 hover:underline">← Back to run</Link><p className="text-zinc-600 dark:text-zinc-300">Result not found or could not be loaded.</p></div>

  const analysis = result.llm_analysis
  const request = showPlan ? result.planned_request : result.prepared_request || result.planned_request
  const response = result.response
  return (
    <div className="mx-auto w-full max-w-6xl space-y-6">
      <div>
        <Link to={`/runs/${runId}`} className="text-sm text-zinc-500 hover:text-brand-600">← Back to run results</Link>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <h2 className="break-all text-2xl font-bold text-zinc-950 dark:text-white">{result.endpoint_id}</h2>
          <StatusBadge status={result.status} />
          <Badge variant="default" className="capitalize">{result.category}</Badge>
          {analysis && <SeverityBadge severity={analysis.risk_level} />}
        </div>
        <p className="mt-2 text-sm text-zinc-500">{response ? `HTTP ${response.status_code}` : 'No HTTP response recorded'} · {result.duration_ms == null ? 'Duration unavailable' : `${result.duration_ms.toFixed(2)} ms`}</p>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle>Request</CardTitle><CardDescription>{request === result.prepared_request && request ? 'Prepared by the HTTP client' : 'Approved plan or legacy record'}</CardDescription></CardHeader>
          <CardContent className="space-y-3">
            {result.prepared_request && result.planned_request && <label className="text-sm"><input type="checkbox" checked={showPlan} onChange={e => setShowPlan(e.target.checked)} /> Show planned request</label>}
            <Tabs tabs={['Overview', 'URL and parameters', 'Headers', 'Body', 'Dispatch information']} current={requestTab} select={setRequestTab} />
            {requestTab === 'Dispatch information' ? <Json value={{ state: result.dispatch_state ?? 'Unknown', attempted: result.dispatch_attempted, error: result.error }} />
              : !request ? <><p>Prepared evidence unavailable for this legacy result.</p><Json value={result.request_sent} /></>
              : requestTab === 'Body' ? <Body info={request.body_evidence} />
              : requestTab === 'Headers' ? <Json value={request.headers} />
              : requestTab === 'URL and parameters' ? <Json value={{ url: request.url ?? request.endpoint_template, parameters: request.query_params }} />
              : <><p className="break-all font-mono">{request.method} {request.url ?? request.endpoint_template}</p><p>Identity · {request.identity_reference}</p><p>{result.planned_request?.intent}</p></>}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>Response</CardTitle><CardDescription>{response ? `HTTP ${response.status_code}` : 'No HTTP response recorded'}</CardDescription></CardHeader>
          <CardContent className="space-y-3">
            <Tabs tabs={['Overview', 'Headers', 'Body', 'Assertions', 'Attempt history']} current={responseTab} select={setResponseTab} />
            {responseTab === 'Attempt history' ? (result.attempt_history || []).map(item => <p key={item.id}><Link to={`/runs/${runId}/results/${item.id}`} className="text-brand-600">{item.created_at} · {item.status}{item.dispatch_state ? ` · ${item.dispatch_state.replace(/_/g, ' ')}` : ''}{item.journaled ? ' · journaled before dispatch' : ''}{item.status === 'in_progress' ? ' · awaiting outcome' : ''}{item.dispatch_state === 'outcome_unknown' ? ' · target receipt unknown; not replayed' : ''}</Link></p>)
              : responseTab === 'Assertions' ? <Json value={result.assertions} />
              : !response ? <p>{result.error || 'Response evidence unavailable.'} {result.dispatch_attempted && 'Server receipt is unknown.'}</p>
              : responseTab === 'Body' ? response.body_evidence ? <Body info={response.body_evidence} /> : <Json value={response.body} />
              : responseTab === 'Headers' ? <Json value={response.headers} />
              : <p>HTTP {response.status_code} · {response.duration_ms} ms</p>}
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader><CardTitle>Assertions</CardTitle><CardDescription>{result.assertions.length} checks</CardDescription></CardHeader>
        <CardContent className="space-y-2">
          {result.assertions.length === 0 ? <p className="text-sm text-zinc-500">No assertions were recorded.</p> : result.assertions.map((item, index) => (
            <div key={`${index}-${item.assertion?.type ?? 'assertion'}`} className="rounded-lg border border-zinc-200 p-3 dark:border-zinc-800">
              <div className="flex flex-wrap items-center justify-between gap-3"><p className="font-medium text-[var(--app-text)]">{item.name || item.assertion?.type || 'Assertion'}</p><StatusBadge status={item.outcome || (item.result ? 'passed' : 'failed')} /></div>
              <div className="mt-2 grid gap-2 text-xs text-[var(--app-text-muted)] sm:grid-cols-2"><p><span className="font-medium">Path:</span> <code>{item.path || item.assertion?.path || '—'}</code></p><p><span className="font-medium">Operator:</span> {item.operator || item.assertion?.operator || '—'}</p><p><span className="font-medium">Expected:</span> <code>{JSON.stringify(item.expected ?? item.assertion?.value)}</code></p><p><span className="font-medium">Actual:</span> <code>{JSON.stringify(item.actual)}</code></p></div>
              {item.message && <p className="mt-2 text-sm text-[#c65c65]">{item.message}</p>}
            </div>
          ))}
        </CardContent>
      </Card>

      {result.analysis && <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <CardTitle>Analysis</CardTitle>
              <CardDescription>Structured deterministic assessment, findings, and AI explanations</CardDescription>
            </div>
            <div className="flex items-center gap-2">
              {['failed', 'partially_completed', 'mixed_failures', 'provider_unavailable', 'budget_exhausted', 'pending'].includes(result.analysis.result_ai_analysis_status || result.analysis.status || '') && (
                <Button variant="secondary" size="sm" loading={analyze.isPending} onClick={async () => {
                  try {
                    await analyze.mutateAsync(runId)
                    await refetch()
                    toast.success('Analysis queued')
                  } catch {
                    toast.error('Could not start analysis; check the run status and try again.')
                  }
                }}>Retry analysis</Button>
              )}
              <Button variant="ghost" size="sm" onClick={() => setShowTechnicalJson(prev => !prev)}>
                {showTechnicalJson ? 'Hide technical JSON' : 'Show technical JSON'}
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="space-y-5 text-sm">
          {/* Individual vs Run-wide Statuses */}
          <div className="grid gap-3 rounded-lg border border-zinc-200 p-3 dark:border-zinc-800 sm:grid-cols-2 lg:grid-cols-4">
            <div><p className="text-xs text-zinc-500">Deterministic assessment</p><p className="font-medium capitalize">{(result.analysis.deterministic_assessment_status || 'completed').replace(/_/g, ' ')}</p></div>
            <div><p className="text-xs text-zinc-500">Result AI analysis</p><p className="font-medium capitalize">{(result.analysis.result_ai_analysis_status || result.analysis.status || 'not_required').replace(/_/g, ' ')}</p></div>
            <div><p className="text-xs text-zinc-500">Related findings</p><p className="font-medium capitalize">{(result.analysis.related_finding_analysis_status || 'none').replace(/_/g, ' ')}</p></div>
            <div><p className="text-xs text-zinc-500">Run-wide analysis</p><p className="font-medium capitalize">{(result.analysis.run_analysis_status || 'not_started').replace(/_/g, ' ')}</p></div>
          </div>
          {result.analysis.analysis_error && <p className="text-xs text-amber-700 dark:text-amber-300">Run analysis note: {result.analysis.analysis_error}</p>}

          {/* 1. Deterministic assessment */}
          <section className="space-y-1">
            <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">1. Deterministic assessment</h3>
            <p>{result.analysis.deterministic_summary || 'No deterministic interpretation recorded.'}</p>
            {result.analysis.interpretation && <p className="text-xs text-zinc-500">Interpretation: {result.analysis.interpretation.replace(/_/g, ' ')}</p>}
          </section>

          {/* 2. Expected versus observed behaviour */}
          <section className="space-y-1">
            <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">2. Expected versus observed behaviour</h3>
            <p className="text-zinc-700 dark:text-zinc-300">
              {request ? `${request.method} ${request.url ?? request.endpoint_template}` : 'Request unavailable'} → {response ? `Observed HTTP ${response.status_code}` : `No response (${result.error || result.dispatch_state || 'unrecorded'})`}
            </p>
            {result.assertions.length > 0 && (
              <ul className="list-disc space-y-1 pl-5 text-xs text-zinc-600 dark:text-zinc-400">
                {result.assertions.slice(0, 6).map((item, idx) => (
                  <li key={idx}>
                    {item.name || item.assertion?.type || 'Check'}: expected <code>{JSON.stringify(item.expected ?? item.assertion?.value)}</code>, observed <code>{JSON.stringify(item.actual)}</code>
                  </li>
                ))}
              </ul>
            )}
          </section>

          {/* 3. Assertion outcomes */}
          {result.analysis.assertion_summary && (
            <section className="space-y-1">
              <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">3. Assertion outcomes</h3>
              <p className="text-xs text-zinc-600 dark:text-zinc-300">
                Total: {result.analysis.assertion_summary.total} · Passed: {result.analysis.assertion_summary.passed} · Failed: {result.analysis.assertion_summary.failed} · Not evaluable: {result.analysis.assertion_summary.not_evaluable} · Invalid definition: {result.analysis.assertion_summary.invalid_definition}
              </p>
            </section>
          )}

          {/* 4-9 & 12. Related findings + structured AI explanation rendered once */}
          <section className="space-y-3">
            <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">4. Related findings &amp; structured explanations</h3>
            {!(result.analysis.related_findings || []).length ? (
              <p className="text-xs text-zinc-500">No findings are associated with this test result.</p>
            ) : (result.analysis.related_findings || []).map((finding, i) => {
              const exp = finding.ai_explanation
              return (
                <div key={finding.finding_id || i} className="space-y-3 rounded-lg border border-zinc-200 p-4 dark:border-zinc-800">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h4 className="font-semibold">{finding.title || finding.finding_type || 'Finding'}</h4>
                      <p className="text-xs text-zinc-500">{finding.severity || 'Severity unknown'} · {finding.confirmation_status || 'Review status unknown'}</p>
                    </div>
                    <Badge variant="default" className="capitalize">{(finding.ai_explanation_status || (exp ? 'completed' : 'pending')).replace(/_/g, ' ')}</Badge>
                  </div>
                  <p>{finding.description}</p>
                  {finding.confidence_reason && <p className="text-xs text-zinc-500">{finding.confidence_reason}</p>}
                  {finding.ai_explanation_error && <p className="text-xs text-amber-700 dark:text-amber-300">Explanation status note: {finding.ai_explanation_error}</p>}

                  {exp ? (
                    <div className="space-y-2 border-t border-zinc-200 pt-3 dark:border-zinc-800">
                      {exp.plain_language && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">5. Plain-language AI explanation</p><p>{exp.plain_language}</p></div>}
                      {exp.technical_interpretation && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">6. Technical interpretation</p><p>{exp.technical_interpretation}</p></div>}
                      {!!exp.root_cause_hypotheses?.length && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">7. Potential root-cause hypotheses</p><ul className="list-disc pl-5">{exp.root_cause_hypotheses.map((h: string, idx: number) => <li key={idx}>{h}</li>)}</ul></div>}
                      {!!(exp.remediation?.length || finding.remediation) && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">8. Recommended remediation</p>{exp.remediation?.length ? <ul className="list-disc pl-5">{exp.remediation.map((r: string, idx: number) => <li key={idx}>{r}</li>)}</ul> : <p>{finding.remediation}</p>}</div>}
                      {exp.manual_review && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">9. Manual review guidance</p><p>{exp.manual_review}</p></div>}
                      {!!exp.limitations?.length && <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">10. Explanation limitations</p><ul className="list-disc pl-5 text-xs text-zinc-600 dark:text-zinc-400">{exp.limitations.map((l: string, idx: number) => <li key={idx}>{l}</li>)}</ul></div>}
                      <p className="text-xs text-zinc-500">12. Provider: {exp.provider || 'unknown'} · Model: {exp.model || 'unknown'} · Generated: {exp.generated_at || result.analysis?.generated_at || 'unknown'}</p>
                    </div>
                  ) : finding.remediation ? (
                    <div><p className="text-xs font-semibold uppercase tracking-wide text-zinc-500">8. Recommended remediation</p><p>{finding.remediation}</p></div>
                  ) : null}
                </div>
              )
            })}
          </section>

          {/* 10. Limitations */}
          {!!result.analysis.limitations?.length && (
            <section className="space-y-1">
              <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">10. Limitations</h3>
              <ul className="list-disc pl-5 text-xs text-zinc-600 dark:text-zinc-400">
                {result.analysis.limitations.map((lim, idx) => <li key={idx}>{lim}</li>)}
              </ul>
            </section>
          )}

          {/* 11. Knowledge references */}
          {!!result.analysis.knowledge_references?.length && (
            <section className="space-y-2">
              <h3 className="font-semibold text-zinc-900 dark:text-zinc-100">11. Knowledge references</h3>
              <div className="space-y-2">
                {result.analysis.knowledge_references.map((ref: any, idx: number) => (
                  <div key={ref.id || idx} className="rounded border border-zinc-200 p-2 text-xs dark:border-zinc-800">
                    <p className="font-medium">{ref.id || ref.title || `Reference ${idx + 1}`}{ref.collection ? ` · ${ref.collection}` : ''}</p>
                    {(ref.text || ref.excerpt) && <p className="mt-1 text-zinc-600 dark:text-zinc-400">{String(ref.text || ref.excerpt).slice(0, 280)}</p>}
                  </div>
                ))}
              </div>
            </section>
          )}

          {/* 12. Analysis timestamp */}
          <p className="text-xs text-zinc-500">
            12. Analysis timestamp: {result.analysis.generated_at || 'Not completed'}{result.analysis.analysis_revision ? ` · Revision ${result.analysis.analysis_revision}` : ''}
          </p>

          {/* Optional technical JSON view */}
          {showTechnicalJson && (
            <div className="space-y-1 border-t border-zinc-200 pt-3 dark:border-zinc-800">
              <p className="text-xs font-semibold text-zinc-500">Technical JSON</p>
              <Json value={result.analysis} />
            </div>
          )}
        </CardContent>
      </Card>}

      {analysis && <Card>
        <CardHeader><CardTitle>Historical AI analysis</CardTitle><CardDescription>Earlier unverified analysis saved for this test result</CardDescription></CardHeader>
        <CardContent>
            <div className="space-y-4">
              <p className="text-zinc-800 dark:text-zinc-200">{analysis.summary}</p>
              {analysis.findings?.length > 0 && <div><h3 className="mb-2 font-semibold">Unverified AI suggestions</h3><ul className="list-disc space-y-2 pl-5">{analysis.findings.map((finding: any, index: number) => <li key={index} className="text-sm"><span className="font-medium">{finding.type}: </span>{finding.description}{finding.evidence && <p className="mt-1 text-zinc-500">Evidence: {finding.evidence}</p>}</li>)}</ul></div>}
              {analysis.recommendations?.length > 0 && <div><h3 className="mb-2 font-semibold">Recommendations</h3><ul className="list-disc space-y-1 pl-5 text-sm">{analysis.recommendations.map((item: string, index: number) => <li key={index}>{item}</li>)}</ul></div>}
              <p className="text-xs text-zinc-500">AI analysis is a suggestion and requires evidence review.</p>
            </div>
        </CardContent>
      </Card>}
    </div>
  )
}
