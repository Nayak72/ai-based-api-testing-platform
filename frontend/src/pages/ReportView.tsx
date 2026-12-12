import { AssessmentEvidence } from '../components/AssessmentEvidence'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { useParams, Link } from 'react-router-dom'
import { useReportByRun, useGenerateReport, useDownloadReport } from '../hooks/useRuns'
import { reportsApi } from '../api/endpoints'
import { Card, CardHeader, CardTitle, CardContent, CardDescription } from '../components/ui/Card'
import { Button } from '../components/ui/Button'
import { Badge } from '../components/ui/Badge'
import { FileText, Download, Clock, ArrowsClockwise, CaretLeft, Eye, WarningCircle } from '@phosphor-icons/react'
import { formatDistanceToNow } from 'date-fns'
import toast from 'react-hot-toast'

export function ReportView() {
  const { runId } = useParams<{ runId: string }>()
  const [reportFormat, setReportFormat] = useState<'html' | 'pdf' | 'both'>('both')
  const [reportGenerating, setReportGenerating] = useState(false)

  const { data: reportData, isLoading: reportLoading, refetch: refetchReport } = useReportByRun(runId!)
  const generateReportMutation = useGenerateReport()
  const downloadMutation = useDownloadReport()
  const report = reportData?.data
  const summaryQuery = useQuery({
    queryKey: ['report-data', runId, report?.id],
    queryFn: () => (report?.version ? reportsApi.snapshot(report.id) : reportsApi.exportJson(runId!)),
    enabled: !!runId && !reportLoading,
  })

  const handleGenerateReport = async () => {
    setReportGenerating(true)
    try {
      const response = await generateReportMutation.mutateAsync({ runId: runId!, format: reportFormat })
      await refetchReport()
      await summaryQuery.refetch()
      if (String(response.data.message).includes('unavailable')) toast.error(response.data.message)
      else toast.success(response.data.message || 'Report generated')
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to generate report')
    } finally {
      setReportGenerating(false)
    }
  }

  const triggerBlobDownload = (blob: Blob, filename: string) => {
    const url = window.URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    window.setTimeout(() => window.URL.revokeObjectURL(url), 1000)
  }

  const handleDownload = async (format: 'html' | 'pdf' | 'csv') => {
    if (!report) return
    try {
      const response = await downloadMutation.mutateAsync({ reportId: report.id, format })
      triggerBlobDownload(response.data, `assessment_${runId}.${format}`)
      toast.success(`Downloaded ${format.toUpperCase()} report`)
    } catch (err: any) {
      toast.error(err.response?.status === 409 ? 'This report predates fixture privacy checks. Regenerate for a protected copy.' : 'Download failed')
    }
  }

  const handleViewHtml = async () => {
    if (!report) return
    try {
      const response = await downloadMutation.mutateAsync({ reportId: report.id, format: 'html' })
      const url = window.URL.createObjectURL(new Blob([response.data], { type: 'text/html' }))
      window.open(url, '_blank', 'noopener,noreferrer')
    } catch (err: any) {
      toast.error(err.response?.status === 409 ? 'Regenerate report for a protected copy.' : 'Failed to open HTML report')
    }
  }

  const handleDownloadJson = async () => {
    if (!runId) return
    try {
      const response = await (report?.version ? reportsApi.snapshot(report.id) : reportsApi.exportJson(runId))
      triggerBlobDownload(new Blob([JSON.stringify(response.data, null, 2)], { type: 'application/json' }), `report_${report?.id ?? runId}.json`)
    } catch {
      toast.error('Could not export JSON report data')
    }
  }

  const handleDownloadCsv = async () => {
    if (!runId) return
    try {
      const response = report?.id ? await reportsApi.download(report.id, 'csv') : await reportsApi.exportCsv(runId)
      triggerBlobDownload(new Blob([response.data], { type: 'text/csv' }), `assessment_${runId}.csv`)
    } catch {
      toast.error('Could not export CSV report')
    }
  }

  const snapshotAny = summaryQuery.data?.data as any
  const embeddedAnalysis = snapshotAny?.run_analysis

  return (
    <div className="space-y-6 page-enter">
      <div className="flex items-center gap-4">
        <Link to={`/runs/${runId}`} className="p-2 rounded-lg text-zinc-500 hover:text-zinc-700 dark:hover:text-zinc-300 hover:bg-zinc-100 dark:hover:bg-zinc-800 transition-colors">
          <CaretLeft className="h-6 w-6" />
        </Link>
        <div>
          <h1 className="text-2xl font-bold text-[var(--app-text)]">Assessment Report</h1>
          <p className="text-sm text-[var(--app-text-muted)] mt-1">View, export (PDF / HTML / JSON / CSV), and sync with latest AI analysis revisions</p>
        </div>
      </div>

      {report?.outdated && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/30 p-4 flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
          <div className="flex items-start gap-2.5 text-xs text-amber-950 dark:text-amber-200">
            <WarningCircle className="w-5 h-5 text-amber-600 shrink-0" />
            <div>
              <p className="font-semibold">Report Outdated Relative to Latest Analysis</p>
              <p className="mt-0.5">{report.outdated_reason || 'A newer run analysis completed after this report snapshot.'}</p>
            </div>
          </div>
          <Button size="sm" onClick={handleGenerateReport} loading={reportGenerating}>
            <ArrowsClockwise className="h-4 w-4" /> Regenerate Report
          </Button>
        </div>
      )}

      <Card>
        <CardHeader>
          <div className="flex items-center justify-between flex-wrap gap-4">
            <div>
              <CardTitle>Generate & Download Report</CardTitle>
              <CardDescription>Reports embed verified execution evidence, human reviews, and persisted run-level AI analysis</CardDescription>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <Button variant="secondary" size="sm" onClick={handleDownloadJson}>
                <Download className="h-4 w-4" /> Download JSON
              </Button>
              <Button variant="secondary" size="sm" onClick={handleDownloadCsv}>
                <Download className="h-4 w-4" /> Download CSV
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          {reportLoading ? (
            <div className="flex justify-center py-8">
              <div className="animate-spin rounded-full h-8 w-8 border-3 border-brand-500 border-t-transparent" />
            </div>
          ) : (
            <div className="space-y-6">
              {report ? (
                <div className="p-4 rounded-xl bg-[var(--app-surface-muted)] border space-y-4">
                  <div className="flex items-center justify-between flex-wrap gap-3">
                    <div className="flex items-center gap-3">
                      <div className="p-2.5 rounded-lg bg-brand-500/10 text-brand-600">
                        <FileText className="h-6 w-6" />
                      </div>
                      <div>
                        <div className="flex items-center gap-2">
                          <h3 className="font-medium text-[var(--app-text)]">Latest Report Snapshot</h3>
                          <Badge variant={report.outdated ? 'warning' : 'success'} size="sm">
                            {report.outdated ? 'Outdated' : 'Current'}
                          </Badge>
                        </div>
                        <p className="text-xs text-[var(--app-text-muted)] flex items-center gap-2 mt-1">
                          <Clock className="h-3.5 w-3.5" />
                          Generated {formatDistanceToNow(new Date(report.generated_at), { addSuffix: true })}
                          {report.analysis_revision && <span>· Analysis rev <code>{report.analysis_revision.slice(0, 8)}</code></span>}
                          <span>· {(report.file_size_bytes / 1024).toFixed(1)} KB</span>
                        </p>
                      </div>
                    </div>
                    <div className="flex items-center gap-2 flex-wrap">
                      {report.html_path && (
                        <>
                          <Button variant="secondary" size="sm" onClick={handleViewHtml}><Eye className="h-4 w-4" /> View HTML</Button>
                          <Button variant="secondary" size="sm" onClick={() => handleDownload('html')}><Download className="h-4 w-4" /> HTML</Button>
                        </>
                      )}
                      {report.pdf_path && (
                        <Button size="sm" onClick={() => handleDownload('pdf')}><Download className="h-4 w-4" /> PDF</Button>
                      )}
                    </div>
                  </div>
                </div>
              ) : (
                <p className="text-sm text-[var(--app-text-muted)]">No report generated yet for this run. Select formats and click Generate.</p>
              )}

              <div className="flex flex-wrap items-center gap-3 pt-2 border-t">
                {(['both', 'html', 'pdf'] as const).map((fmt) => (
                  <button
                    key={fmt}
                    type="button"
                    onClick={() => setReportFormat(fmt)}
                    className={`px-3.5 py-2 rounded-lg border text-xs font-semibold uppercase ${
                      reportFormat === fmt ? 'border-brand-600 bg-brand-50/50 text-brand-700 dark:text-brand-300' : 'border-zinc-200 dark:border-zinc-700 text-[var(--app-text-muted)]'
                    }`}
                  >
                    {fmt === 'both' ? 'HTML + PDF + JSON + CSV' : fmt}
                  </button>
                ))}
                <Button onClick={handleGenerateReport} loading={reportGenerating} size="sm" className="ml-auto">
                  <ArrowsClockwise className="h-4 w-4" /> {report ? 'Regenerate Report' : 'Generate Report'}
                </Button>
              </div>
            </div>
          )}
        </CardContent>
      </Card>

      {embeddedAnalysis?.structured_ai_analysis && (
        <Card className="p-5 space-y-2">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <h2 className="text-base font-semibold text-[var(--app-text)]">Included AI Assessment Summary</h2>
            <Badge variant={embeddedAnalysis.analysis_source === 'ai' ? 'info' : 'gray'} size="sm">
              {embeddedAnalysis.analysis_source === 'ai' ? `AI (${embeddedAnalysis.model || 'provider'})` : 'Deterministic Fallback'}
            </Badge>
          </div>
          <p className="text-sm text-[var(--app-text)]">{embeddedAnalysis.structured_ai_analysis.executive_summary}</p>
        </Card>
      )}

      {summaryQuery.data?.data && runId && (
        <Card className="p-5">
          <AssessmentEvidence data={summaryQuery.data.data} runId={runId} />
        </Card>
      )}
    </div>
  )
}
