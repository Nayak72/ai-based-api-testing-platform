import { useState } from 'react'
import { Link } from 'react-router-dom'
import type { ReportData } from '../api/endpoints'

const filterFields = {
  finding_type: 'Type', confirmation_status: 'Status', endpoint_id: 'Endpoint',
  severity: 'Severity', category: 'Category',
}

export function AssessmentEvidence({ data, runId }: { data: ReportData; runId: string }) {
  const [filters, setFilters] = useState<Record<string, string>>({})
  const visible = data.findings.filter(finding =>
    Object.entries(filters).every(([key, value]) => !value || finding[key as keyof typeof filterFields] === value))
  return <div className="space-y-5 text-sm">
    {data.summary.dispatched_cases != null && <p>{data.summary.prepared_cases} prepared · {data.summary.dispatched_cases} dispatched · {data.summary.responses_received} received a response</p>}
    {data.generation_metrics && <p>{data.generation_metrics.validated_cases ?? 'N/A'} validated · {data.generation_metrics.rejected_cases ?? 'N/A'} rejected · Baseline unit coverage {data.generation_metrics.baseline_unit_coverage == null ? 'N/A' : data.generation_metrics.baseline_unit_coverage.toFixed(1) + '%'}</p>}
    <section>
      <h3 className="mb-2 font-semibold">Findings</h3>
      {!data.findings.length ? <p>No findings recorded in this assessment.</p> : <>
        <div className="mb-3 flex flex-wrap gap-2">
          {Object.entries(filterFields).map(([key, label]) => <label key={key} className="grid gap-1">
            <span className="text-xs">{label}</span>
            <select className="rounded border p-1" value={filters[key] || ''} onChange={event => setFilters({ ...filters, [key]: event.target.value })}>
              <option value="">All</option>
              {Array.from(new Set(data.findings.map(item => item[key as keyof typeof filterFields]).filter(Boolean))).map(value =>
                <option key={value} value={value}>{value}</option>)}
            </select>
          </label>)}
        </div>
        {!visible.length && <p>No findings match these filters.</p>}
        {visible.map(finding => <details key={finding.finding_id} className="border-t py-2">
          <summary>{finding.title || finding.finding_type} · {finding.endpoint_id} · {finding.confirmation_status}</summary>
          <p className="mt-2">{finding.confidence_reason}</p>
          <p>{finding.recommendation_detail?.technical_guidance || finding.recommendation}</p>
          {(finding.evidence_result_ids || []).map(id => <p key={id}><Link className="text-brand-600 underline" to={`/runs/${runId}/results/${id}`}>Execution evidence {id}</Link></p>)}
          {(finding.rag_sources || []).map(ref => <details key={ref.id}><summary className="break-all">Reference {ref.id}</summary><p>{ref.text}</p></details>)}
        </details>)}
      </>}
    </section>
    <section>
      <h3 className="mb-2 font-semibold">Retrieval activity</h3>
      {(data.retrieval_activity || []).length === 0 && <p>No retrieval activity recorded.</p>}
      {data.retrieval_activity?.map((activity, index) => <details key={index} className="border-t py-2">
        <summary>{activity.stage} · {activity.endpoint_id} · {activity.status.replace(/_/g, ' ')}</summary>
        <p>{activity.method} · {activity.duration_ms == null ? 'Timing unavailable' : `${activity.duration_ms.toFixed(2)} ms`}</p>
        <p>Sources queried · {activity.sources_queried?.join(', ') || 'None recorded'}</p>
        {activity.cache_hit != null && <p>{activity.cache_hit ? 'Reused review guidance from this assessment' : 'Fresh lookup'}</p>}
        {activity.knowledge_version && <p className="break-all">Knowledge version · {activity.knowledge_version}</p>}
        {activity.warnings?.length ? <p>{activity.warnings.join(', ')}</p> : null}
        {activity.warning && <p>{activity.warning}</p>}
        {activity.passages?.map(passage => <p className="break-all" key={passage.id}>{passage.id} {passage.text}</p>)}
      </details>)}
    </section>
  </div>
}
