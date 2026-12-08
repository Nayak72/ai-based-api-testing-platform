import { useState } from 'react'
import { Link } from 'react-router-dom'
import toast from 'react-hot-toast'
import { runsApi, type Finding, type ReportData, type RetrievalActivity } from '../api/endpoints'

const filterFields = {
  interpretation: 'Interpretation', confirmation_status: 'Status', finding_type: 'Type', endpoint_id: 'Endpoint',
  category: 'Category',
}

// Labels are derived from recorded methods only; nothing here infers RAG use.
export const METHOD_LABELS: Record<string, string> = {
  hybrid: 'Vector retrieval (lexically re-ranked)', vector: 'Vector retrieval', vector_retrieval: 'Vector retrieval',
  lexical: 'Lexical (BM25) retrieval', lexical_retrieval: 'Lexical (BM25) retrieval',
  section_lookup: 'Static section lookup', contract_lookup: 'Contract lookup', reused: 'Reused retrieved context',
  not_used: 'No retrieval', none: 'No retrieval',
}

const INTERPRETATION_LABELS: Record<string, string> = {
  confirmed_contract_violation: 'Confirmed contract violation', suspected_defect: 'Suspected defect',
  test_definition_error: 'Test definition error', environment_error: 'Environment error',
  specification_drift: 'Specification drift', inconclusive_observation: 'Inconclusive', review_required: 'Review required',
}

const pct = (value?: number | null) => value == null ? 'N/A' : `${value.toFixed(1)}%`

function methodLabel(activity: RetrievalActivity) {
  if (activity.status === 'disabled' || activity.status === 'not_needed') return 'No retrieval'
  if (activity.reused_context) return METHOD_LABELS.reused
  return METHOD_LABELS[activity.method] || activity.method
}

function FindingRow({ finding, runId }: { finding: Finding; runId: string }) {
  const [current, setCurrent] = useState(finding)
  const review = async (decision: 'confirmed' | 'dismissed' | 'reopened') => {
    try {
      const { data } = await runsApi.reviewFinding(runId, current.finding_id, decision)
      setCurrent({ ...current, ...data })
      toast.success(decision === 'reopened' ? 'Review reopened' : `Marked ${decision}`)
    } catch {
      toast.error('Review decision could not be saved')
    }
  }
  return <details className="border-t py-2">
    <summary>{current.title || current.finding_type} · {current.endpoint_id} · {INTERPRETATION_LABELS[current.interpretation || ''] || current.confirmation_status}
      {current.review_state === 'reviewed' && ' · reviewed'}</summary>
    <p className="mt-2">{current.confidence_reason}</p>
    {current.contract_constraint_reference && <p className="break-all">Constraint <code>{current.contract_constraint_reference}</code> · observed {current.observed_mismatch}</p>}
    <p>{current.occurrences ?? 1} occurrence(s) across {(current.supporting_case_ids || []).length || 1} test case(s){current.identities?.length ? ` · identities ${current.identities.join(', ')}` : ''}</p>
    <p>{current.recommendation_detail?.technical_guidance || current.recommendation}</p>
    {current.recommendation_detail?.knowledge_method && <p className="text-xs">Guidance source: {METHOD_LABELS[current.recommendation_detail.knowledge_method] || current.recommendation_detail.knowledge_method}. Knowledge supports remediation; it is not evidence of a defect.</p>}
    {current.ai_explanation && <div className="mt-2 rounded border p-2">
      <p className="text-xs font-semibold">AI explanation ({current.ai_explanation.model || 'model unknown'}) — does not change the classification</p>
      <p>{current.ai_explanation.plain_language}</p>
      {!!current.ai_explanation.root_cause_hypotheses?.length && <ul className="list-disc pl-5">{current.ai_explanation.root_cause_hypotheses.map(item => <li key={item}>{item}</li>)}</ul>}
      {!!current.ai_explanation.limitations?.length && <p className="text-xs">Limitations: {current.ai_explanation.limitations.join('; ')}</p>}
    </div>}
    {(current.evidence_result_ids || []).map(id => <p key={id}><Link className="text-brand-600 underline" to={`/runs/${runId}/results/${id}`}>Execution evidence {id}</Link></p>)}
    {(current.rag_sources || []).map(ref => <details key={ref.id}><summary className="break-all">Reference {ref.id} · {METHOD_LABELS[ref.method || 'section_lookup'] || ref.method}</summary><p>{ref.text}</p></details>)}
    <div className="mt-2 flex gap-2 text-xs">
      {current.review_state !== 'reviewed' ? <>
        <button className="rounded border px-2 py-1" onClick={() => void review('confirmed')}>Confirm</button>
        <button className="rounded border px-2 py-1" onClick={() => void review('dismissed')}>Dismiss</button>
      </> : <button className="rounded border px-2 py-1" onClick={() => void review('reopened')}>Reopen review</button>}
    </div>
  </details>
}

export function AssessmentEvidence({ data, runId }: { data: ReportData; runId: string }) {
  const [filters, setFilters] = useState<Record<string, string>>({})
  const visible = data.findings.filter(finding =>
    Object.entries(filters).every(([key, value]) => !value || finding[key as keyof typeof filterFields] === value))
  const metrics = data.generation_metrics
  const coverage = data.check_coverage
  return <div className="space-y-5 text-sm">
    {data.summary.dispatched_cases != null && <p>{data.summary.prepared_cases} prepared · {data.summary.dispatched_cases} dispatched · {data.summary.responses_received} received a response</p>}
    <section>
      <h3 className="mb-2 font-semibold">Generation</h3>
      <p>Strategy {metrics?.strategy || data.assessment?.generation_strategy || 'not recorded (historical assessment)'} · {metrics?.validated_cases ?? 'N/A'} validated · {metrics?.rejected_cases ?? 'N/A'} rejected · {metrics?.ai_calls ?? 'N/A'} AI calls</p>
      {metrics?.provider_metrics_source === 'session_ledger' && <p>Provider attempts {metrics.provider_attempts} · completed {metrics.completed_provider_calls} · failed {metrics.failed_provider_calls} · unresolved {metrics.unresolved_provider_calls} · retries {metrics.provider_retries} · fallback attempts {metrics.fallback_calls} · reported tokens {metrics.actual_reported_tokens} · unresolved usage {metrics.unresolved_usage_attempts}</p>}
      {coverage?.complete && coverage.summary ? <p>
        {coverage.summary.applicable_checks} applicable checks ({coverage.summary.blocked_checks} blocked by prerequisites) · baseline coverage {pct(coverage.summary.baseline_check_coverage)} · overall {pct(coverage.summary.overall_generation_coverage)} · AI enhancement {pct(coverage.summary.ai_enhancement_coverage)}
      </p> : <p>Check-level coverage is unavailable for this assessment.</p>}
      {metrics && <p>Retrieval cache hit rate {metrics.retrieval_cache_hit_rate == null ? 'N/A' : `${(100 * metrics.retrieval_cache_hit_rate).toFixed(0)}%`} · generation cache hit rate {metrics.generation_cache_hit_rate == null ? 'N/A' : `${(100 * metrics.generation_cache_hit_rate).toFixed(0)}%`} · tokens {metrics.tokens_total ?? 'not reported'}</p>}
      {metrics?.timings_ms && <p className="text-xs">Timings (ms): {Object.entries(metrics.timings_ms).map(([key, value]) => `${key.replace(/_ms$/, '')} ${value.toFixed(0)}`).join(' · ')}</p>}
    </section>
    {data.knowledge_usage && <section>
      <h3 className="mb-2 font-semibold">Knowledge use by stage</h3>
      {Object.keys(data.knowledge_usage).length === 0 ? <p>No retrieval was recorded.</p> :
        Object.entries(data.knowledge_usage).map(([stage, methods]) => <p key={stage}>{stage}: {Object.entries(methods).map(([method, count]) => `${METHOD_LABELS[method] || method} ×${count}`).join(', ')}</p>)}
    </section>}
    <section>
      <h3 className="mb-2 font-semibold">Findings</h3>
      {data.correlation && <p className="mb-2">{data.correlation.findings} findings · {data.correlation.correlated_findings} correlate evidence from several test cases · {data.correlation.supporting_records} supporting records</p>}
      {!data.findings.length ? <p>No findings recorded in this assessment.</p> : <>
        <div className="mb-3 flex flex-wrap gap-2">
          {Object.entries(filterFields).map(([key, label]) => <label key={key} className="grid gap-1">
            <span className="text-xs">{label}</span>
            <select className="rounded border p-1" value={filters[key] || ''} onChange={event => setFilters({ ...filters, [key]: event.target.value })}>
              <option value="">All</option>
              {Array.from(new Set(data.findings.map(item => item[key as keyof typeof filterFields]).filter(Boolean))).map(value =>
                <option key={String(value)} value={String(value)}>{String(value)}</option>)}
            </select>
          </label>)}
        </div>
        {!visible.length && <p>No findings match these filters.</p>}
        {visible.map(finding => <FindingRow key={finding.finding_id} finding={finding} runId={runId} />)}
      </>}
    </section>
    <section>
      <h3 className="mb-2 font-semibold">Retrieval activity</h3>
      {(data.retrieval_activity || []).length === 0 && <p>No retrieval activity recorded.</p>}
      {data.retrieval_activity?.map((activity, index) => <details key={index} className="border-t py-2">
        <summary>{activity.stage} · {activity.endpoint_id || activity.check_id || activity.finding_id} · {methodLabel(activity)} · {activity.status.replace(/_/g, ' ')}</summary>
        <p>{activity.duration_ms == null ? 'Timing unavailable' : `${activity.duration_ms.toFixed(2)} ms`}{activity.purpose ? ` · purpose ${activity.purpose}` : ''}</p>
        <p>Sources queried · {activity.sources_queried?.join(', ') || 'None recorded'}</p>
        {activity.cache_hit != null && <p>{activity.cache_hit ? 'Served from cache or reused within this assessment' : 'Fresh lookup'}</p>}
        {activity.fallback_from && <p>Fell back from {METHOD_LABELS[activity.fallback_from] || activity.fallback_from} ({activity.fallback_reason})</p>}
        {activity.knowledge_version && <p className="break-all">Knowledge version · {activity.knowledge_version}</p>}
        {activity.warnings?.length ? <p>{activity.warnings.join(', ')}</p> : null}
        {activity.warning && <p>{activity.warning}</p>}
        {activity.passages?.map(passage => <p className="break-all" key={passage.id}>{passage.id} {passage.text || passage.excerpt}</p>)}
      </details>)}
    </section>
  </div>
}
