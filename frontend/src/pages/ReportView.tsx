import { AssessmentEvidence } from '../components/AssessmentEvidence'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams, Link } from 'react-router-dom'
import { useReportByRun, useGenerateReport, useDownloadReport } from '../hooks/useRuns'
import { reportsApi } from '../api/endpoints'
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from '../components/ui/Card'
import { Button } from '../components/ui/Button'
import { FileText, Download, Clock, ArrowsClockwise, CaretLeft, Eye } from '@phosphor-icons/react'
import { formatDistanceToNow } from 'date-fns'
import toast from 'react-hot-toast'

export function ReportView() {
  const { runId } = useParams<{ runId: string }>()
  const [reportFormat, setReportFormat] = useState<'html' | 'pdf' | 'both'>('html')
  const [reportGenerating, setReportGenerating] = useState(false)

  const { data: reportData, isLoading: reportLoading, refetch: refetchReport } = useReportByRun(runId!)
  const generateReportMutation = useGenerateReport()
  const downloadMutation = useDownloadReport()
  const report = reportData?.data
  const summaryQuery = useQuery({ queryKey: ['report-data', runId, report?.id],
    queryFn: () => report?.version ? reportsApi.snapshot(report.id) : reportsApi.exportJson(runId!),
    enabled: !!runId && !reportLoading })

  const handleGenerateReport = async () => {
    setReportGenerating(true)
    try {
      const response = await generateReportMutation.mutateAsync({ runId: runId!, format: reportFormat })
      await refetchReport()
      if (String(response.data.message).includes('unavailable')) toast.error(response.data.message)
      else toast.success(response.data.message || 'Report generated')
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to generate report')
    } finally {
      setReportGenerating(false)
    }
  }

  const handleDownload = async (format: 'html' | 'pdf') => {
    if (!report) return
    try {
      const response = await downloadMutation.mutateAsync({ reportId: report.id, format })
      const url = window.URL.createObjectURL(response.data)
      const a = document.createElement('a')
      a.href = url
      a.download = `report_${report?.id ?? runId}.${format}`
      document.body.appendChild(a)
      a.click()
      window.URL.revokeObjectURL(url)
      document.body.removeChild(a)
      toast.success(`Downloaded ${format.toUpperCase()} report`)
    } catch (err: any) {
      toast.error(err.response?.status === 409 ? 'This report predates fixture privacy checks. Regenerate it for a protected copy.' : 'Download failed')
    }
  }

  const handleViewHtml = async () => {
    if (!report) return
    try {
      const response = await downloadMutation.mutateAsync({ reportId: report.id, format: 'html' })
      const blob = new Blob([response.data], { type: 'text/html' })
      const url = window.URL.createObjectURL(blob)
      window.open(url, '_blank', 'noopener,noreferrer')
    } catch (err: any) {
      toast.error(err.response?.status === 409 ? 'This report predates fixture privacy checks. Regenerate it for a protected copy.' : 'Failed to open HTML report')
    }
  }

  const handleDownloadJson = async () => {
    if (!runId) return
    try {
      const response = await (report?.version ? reportsApi.snapshot(report.id) : reportsApi.exportJson(runId))
      const url = window.URL.createObjectURL(new Blob([JSON.stringify(response.data, null, 2)], { type: 'application/json' }))
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `report_${report?.id ?? runId}.json`
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      window.URL.revokeObjectURL(url)
    } catch (err: any) {
      toast.error(err.response?.status === 409 ? 'This report predates fixture privacy checks. Regenerate it for a protected copy.' : 'Could not export report data')
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-4">
        <Link to={`/runs/${runId}`} className="p-2 rounded-10 text-zinc-500 hover:text-zinc-700 dark:hover:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors">
          <CaretLeft className="h-6 w-6" />
        </Link>
        <div>
          <h1 className="text-2xl font-bold text-zinc-900 dark:text-zinc-50">Test Report</h1>
          <p className="text-zinc-500 dark:text-zinc-400 mt-1">View and download test execution reports</p>
        </div>
      </div>

      <Card>
        <CardHeader>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div>
              <CardTitle>Report Status</CardTitle>
              <CardDescription>Generate or download reports for this test run</CardDescription>
            </div>
            {!report && (
              <Button onClick={handleGenerateReport} loading={reportGenerating}>
                <FileText className="h-4 w-4" />
                Generate Report
              </Button>
            )}
            {report && (
              <div className="flex items-center gap-3">
                <div className="flex items-center gap-2">
                  <select
                    value={reportFormat}
                    onChange={(e) => setReportFormat(e.target.value as 'html' | 'pdf' | 'both')}
                    className="input w-auto"
                  >
                    <option value="html">HTML</option>
                    <option value="pdf">PDF</option>
                    <option value="both">Both</option>
                  </select>
                  <Button variant="secondary" onClick={handleGenerateReport} loading={reportGenerating}>
                    <ArrowsClockwise className="h-4 w-4" />
                    Regenerate
                  </Button>
                </div>
              </div>
            )}
          </div>
        </CardHeader>
        <CardContent>
          {reportLoading ? (
            <div className="flex justify-center py-12">
              <div className="animate-spin rounded-full h-8 w-8 border-3 border-brand-500 border-t-transparent" />
            </div>
          ) : !report ? (
            <div className="text-center py-12">
              <FileText className="h-12 w-12 text-zinc-300 dark:text-zinc-600 mx-auto mb-3" />
              <h3 className="text-lg font-medium text-zinc-900 dark:text-zinc-50 mb-2">No Report Generated</h3>
              <p className="text-zinc-500 dark:text-zinc-400 mb-6">Generate a report to view test results summary and detailed analysis</p>
              <Button onClick={handleGenerateReport} loading={reportGenerating}>
                <FileText className="h-4 w-4" />
                Generate Report
              </Button>
            </div>
          ) : (
            <div className="space-y-6">
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                <Card padding="md" variant="bordered">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-10 bg-blue-100 dark:bg-blue-900/30 flex items-center justify-center">
                      <FileText className="h-5 w-5 text-blue-600" />
                    </div>
                    <div>
                      <p className="text-sm text-zinc-500 dark:text-zinc-400">Format</p>
                      <p className="font-medium text-zinc-900 dark:text-zinc-50 capitalize">{report.format}</p>
                    </div>
                  </div>
                </Card>
                <Card padding="md" variant="bordered">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-10 bg-green-100 dark:bg-green-900/30 flex items-center justify-center">
                      <Clock className="h-5 w-5 text-green-600" />
                    </div>
                    <div>
                      <p className="text-sm text-zinc-500 dark:text-zinc-400">Generated</p>
                      <p className="font-medium text-zinc-900 dark:text-zinc-50">{formatDistanceToNow(new Date(report.generated_at), { addSuffix: true })}</p>
                    </div>
                  </div>
                </Card>
                <Card padding="md" variant="bordered">
                  <div className="flex items-center gap-3">
                    <div className="w-10 h-10 rounded-10 bg-purple-100 dark:bg-purple-900/30 flex items-center justify-center">
                      <Download className="h-5 w-5 text-purple-600" />
                    </div>
                    <div>
                      <p className="text-sm text-zinc-500 dark:text-zinc-400">Size</p>
                      <p className="font-medium text-zinc-900 dark:text-zinc-50">{(report.file_size_bytes / 1024).toFixed(1)} KB</p>
                    </div>
                  </div>
                </Card>
              </div>

              {summaryQuery.data?.data && (
                <div className="border-t border-zinc-200 dark:border-zinc-800 pt-5 space-y-2 text-sm text-[var(--app-text)]">
                  <h3 className="font-semibold">Persisted results and findings</h3>
                  <p>{summaryQuery.data.data.summary.passed} passed · {summaryQuery.data.data.summary.failed} failed · {summaryQuery.data.data.summary.errors} errors · {summaryQuery.data.data.summary.skipped} skipped · {summaryQuery.data.data.summary.blocked} blocked</p>
                  <p>Test pass rate: {summaryQuery.data.data.summary.pass_rate === null ? 'N/A' : `${summaryQuery.data.data.summary.pass_rate.toFixed(1)}%`} · Assertion pass rate: {summaryQuery.data.data.summary.assertion_pass_rate === null ? 'N/A' : `${summaryQuery.data.data.summary.assertion_pass_rate.toFixed(1)}%`}</p>
                  <p>Confirmed: {summaryQuery.data.data.finding_summary.confirmed} · Suspected: {summaryQuery.data.data.finding_summary.suspected} · Inconclusive: {summaryQuery.data.data.finding_summary.inconclusive}</p>
                  {summaryQuery.data.data.constraint_coverage ? <div className="rounded-lg border p-3 text-xs space-y-1">
                    <p>Approved representative input constraints: {summaryQuery.data.data.constraint_coverage.covered} / {summaryQuery.data.data.constraint_coverage.denominator} ({summaryQuery.data.data.constraint_coverage.percentage == null ? 'N/A' : `${summaryQuery.data.data.constraint_coverage.percentage}%`})</p>
                    <p>{summaryQuery.data.data.constraint_coverage.denominator_label}. {summaryQuery.data.data.constraint_coverage.limitations}</p>
                    <p>{summaryQuery.data.data.constraint_coverage.omitted_due_to_limit} omitted at the display limit · {summaryQuery.data.data.constraint_coverage.unsupported_targets_excluded} unsupported targets excluded. These counts describe approved cases, not dispatched requests or observed responses.</p>
                  </div> : <p className="text-xs text-zinc-500">Approval-time representative input-constraint coverage is unavailable for this historical assessment.</p>}
                  <AssessmentEvidence data={summaryQuery.data.data} runId={runId!} />
                  {summaryQuery.data.data.summary.persisted_summary_mismatch && <p className="text-amber-700 dark:text-amber-300">The stored run summary differs from persisted results; these totals use persisted evidence.</p>}
                </div>
              )}
              {summaryQuery.isError && <p className="text-sm text-red-600">{(summaryQuery.error as any)?.response?.status === 409 ? 'This report predates fixture privacy checks. Regenerate it to view a protected copy.' : 'Report data could not be loaded.'}</p>}
              {report.privacy_compatible === false && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200" role="alert">
                  <p className="font-semibold">Historical report requires regeneration</p>
                  <p className="mt-1">
                    {report.regeneration_eligible
                      ? 'This report predates current fixture privacy checks. Use Regenerate above to create a protected copy; the original artifact remains preserved.'
                      : (report.regeneration_reason || 'Safe regeneration is unavailable because required session context is missing.')}
                  </p>
                </div>
              )}
              {report.format_availability && (
                <div className="grid gap-2 sm:grid-cols-3 text-xs">
                  {(['html', 'pdf', 'json'] as const).map((fmt) => {
                    const info = report.format_availability?.[fmt]
                    if (!info) return null
                    return (
                      <div key={fmt} className="rounded border border-zinc-200 p-2 dark:border-zinc-800">
                        <p className="font-semibold uppercase">{fmt}: {info.status.replace(/_/g, ' ')}</p>
                        {info.reason && <p className="mt-0.5 text-zinc-500">{info.reason}</p>}
                      </div>
                    )
                  })}
                </div>
              )}
              <div className="flex flex-wrap gap-3">
                <Button variant="secondary" disabled={report.format_availability?.json?.available === false && report.privacy_compatible === false} onClick={handleDownloadJson}><Download className="h-4 w-4" />Download JSON</Button>
                {(report.html_path || report.format_availability?.html?.available) && (
                  <Button variant="secondary" disabled={report.format_availability?.html?.available === false} onClick={() => handleDownload('html')}>
                    <Download className="h-4 w-4" />
                    Download HTML
                  </Button>
                )}
                {(report.pdf_path || report.format_availability?.pdf?.available) && (
                  <Button variant="secondary" disabled={report.format_availability?.pdf?.available === false} onClick={() => handleDownload('pdf')}>
                    <Download className="h-4 w-4" />
                    Download PDF
                  </Button>
                )}
                {(report.html_path || report.format_availability?.html?.available) && (
                  <Button variant="ghost" disabled={report.format_availability?.html?.available === false} onClick={handleViewHtml}>
                    <Eye className="h-4 w-4" />
                    View HTML
                  </Button>
                )}
              </div>

              <div className="border-t border-zinc-200 dark:border-zinc-800 pt-6">
                <p className="text-sm text-zinc-500 dark:text-zinc-400">
                  <strong>Disclaimer:</strong> AI-assisted testing, not a certified security audit
                </p>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {report && (
        <Card>
          <CardHeader>
            <CardTitle>Quick Actions</CardTitle>
          </CardHeader>
          <CardContent className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <Link to={`/runs/${runId}`} className="card-hover p-4 rounded-12 border border-zinc-200 dark:border-zinc-800">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-10 bg-blue-100 dark:bg-blue-900/30 flex items-center justify-center">
                  <ArrowsClockwise className="h-5 w-5 text-blue-600" />
                </div>
                <div>
                  <p className="font-medium text-zinc-900 dark:text-zinc-50">View Run Details</p>
                  <p className="text-sm text-zinc-500 dark:text-zinc-400">See test results and analysis</p>
                </div>
              </div>
            </Link>
            <Link to="/runs" className="card-hover p-4 rounded-12 border border-zinc-200 dark:border-zinc-800">
              <div className="flex items-center gap-3">
                <div className="w-10 h-10 rounded-10 bg-green-100 dark:bg-green-900/30 flex items-center justify-center">
                  <FileText className="h-5 w-5 text-green-600" />
                </div>
                <div>
                  <p className="font-medium text-zinc-900 dark:text-zinc-50">All Test Runs</p>
                  <p className="text-sm text-zinc-500 dark:text-zinc-400">View run history</p>
                </div>
              </div>
            </Link>
          </CardContent>
        </Card>
      )}
    </div>
  )
}
