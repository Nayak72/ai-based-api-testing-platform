import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { useTestCases, useGenerateTestCases, useDeleteTestCase } from '../hooks/useSpecs'
import { Card, CardHeader, CardContent } from '../components/ui/Card'
import { Button } from '../components/ui/Button'
import { Badge, SeverityBadge } from '../components/ui/Badge'
import { Table, Pagination } from '../components/ui/Table'
import { Modal, ConfirmDialog } from '../components/ui/Modal'
import { Input } from '../components/ui/Input'
import type { AIRejectionDiagnostics, TestCase } from '../api/endpoints'
import { CandidateDiagnostics } from '../components/CandidateDiagnostics'
import { PlayCircle, Trash, Funnel, CheckCircle, XCircle, Database, Lightning, Shield } from '@phosphor-icons/react'
import { clsx } from 'clsx'
import toast from 'react-hot-toast'

const CATEGORIES = [
  { value: 'functional', label: 'Functional', icon: CheckCircle },
  { value: 'edge', label: 'Edge Cases', icon: Lightning },
  { value: 'malformed', label: 'Malformed', icon: XCircle },
  { value: 'security', label: 'Security', icon: Shield },
]

export function TestCases() {
  const { specId } = useParams<{ specId: string }>()
  const [searchParams] = useSearchParams()
  const [page, setPage] = useState(1)
  const [pageSize] = useState(50)
  const [categoryFilter, setCategoryFilter] = useState(searchParams.get('category') || '')
  const [endpointFilter, setEndpointFilter] = useState(searchParams.get('endpoint') || '')
  const [sessionFilter, setSessionFilter] = useState('')
  const [scopeFilter, setScopeFilter] = useState('')
  const [sourceFilter, setSourceFilter] = useState('')
  const [validationFilter, setValidationFilter] = useState('')
  const [generateDialogOpen, setGenerateDialogOpen] = useState(false)
  const [selectedCategories, setSelectedCategories] = useState<string[]>(['functional', 'edge', 'malformed', 'security'])
  const [promptVersion, setPromptVersion] = useState('v1')
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [testCaseToDelete, setTestCaseToDelete] = useState<string | null>(null)

  const [selectedCase, setSelectedCase] = useState<TestCase | null>(null)
  const { data, isLoading, isFetching, isError, error, refetch } = useTestCases(specId!, page, pageSize, endpointFilter || undefined, categoryFilter || undefined, sessionFilter || undefined, scopeFilter || undefined, sourceFilter || undefined, validationFilter || undefined)
  const queryClient = useQueryClient()
  const previousStatus = useRef<string | null>(null)
  useEffect(() => {
    const current = data?.data.generation_status || null
    if (previousStatus.current && ['pending', 'queued', 'running'].includes(previousStatus.current) && current && !['pending', 'queued', 'running'].includes(current)) {
      void queryClient.invalidateQueries({ queryKey: ['spec', specId] })
      void queryClient.invalidateQueries({ queryKey: ['specs'] })
    }
    previousStatus.current = current
  }, [data?.data.generation_status, queryClient, specId])
  const generateMutation = useGenerateTestCases()
  const deleteMutation = useDeleteTestCase()

  const handleGenerate = async () => {
    try {
      await generateMutation.mutateAsync({
        specId: specId!,
        data: {
          categories: selectedCategories,
          prompt_version: promptVersion,
        },
      })
      toast.success('Test generation started')
      setGenerateDialogOpen(false)
      await refetch()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Generation failed')
    }
  }

  const handleDelete = async () => {
    if (!testCaseToDelete) return
    try {
      await deleteMutation.mutateAsync({ specId: specId!, testCaseId: testCaseToDelete })
      toast.success('Test case deleted')
      refetch()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Failed to delete')
    } finally {
      setDeleteDialogOpen(false)
      setTestCaseToDelete(null)
    }
  }

  const categoryIcons: Record<string, any> = {
    functional: CheckCircle,
    edge: Lightning,
    malformed: XCircle,
    security: Shield,
  }

  const columns = [
    { key: 'category', header: 'Category', width: '140px' },
    { key: 'subcategory', header: 'Subcategory', width: '160px' },
    { key: 'title', header: 'Title', sortable: true },
    { key: 'endpoint_id', header: 'Endpoint' },
    { key: 'metadata.severity', header: 'Severity', width: '100px' },
    { key: 'actions', header: '', width: '80px' },
  ]

  const handleCategoryChange = (cat: string) => {
    setSelectedCategories(prev => prev.includes(cat) ? prev.filter(c => c !== cat) : [...prev, cat])
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <Link to={`/specs/${specId}`} className="mb-2 inline-block text-sm text-zinc-500 hover:text-brand-600">← Back to specification</Link>
          <h1 className="text-2xl font-bold text-zinc-900 dark:text-zinc-50">Test Cases</h1>
          <p className="text-zinc-500 dark:text-zinc-400 mt-1">Generated test cases for this specification</p>
        </div>
        <Button onClick={() => setGenerateDialogOpen(true)}>
          <PlayCircle className="h-4 w-4" />
          Generate Tests
        </Button>
      </div>

      {['pending', 'queued', 'running'].includes(data?.data.generation_status || '') && <div className="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800 dark:border-blue-900 dark:bg-blue-950/30 dark:text-blue-200" role="status">Generating test cases… This page refreshes automatically when new cases are saved.</div>}
      {data?.data.generation_status === 'failed' && <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-200" role="alert">Generation failed: {data.data.generation_error || 'Check backend logs for details.'}</div>}
      {data?.data.generation_status === 'interrupted' && <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200" role="alert">Generation interrupted: {data.data.generation_error || 'Start generation again to continue.'}</div>}
      {data?.data.generation_status === 'completed_no_cases' && <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200" role="status">{data.data.generation_error || 'Generation finished without validated executable cases. Check prerequisites.'}</div>}
      {data?.data.generation_status === 'completed' && (data?.data.total || 0) > 0 && <div className="rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-200">Generation completed. {data.data.total} test cases match the current filters.</div>}
      {data?.data.generation_status === 'completed_with_errors' && <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">Generation finished with some failed units. {data.data.total} test cases match the current filters. {data.data.generation_error}</div>}

      {data?.data.generation_summary && <Card className="p-4 text-sm"><strong>Generation progress</strong><div className="mt-2 flex flex-wrap gap-x-5 gap-y-1">
        <span>{data.data.generation_summary.unit_kind === 'generation units' ? 'Generation units' : 'Endpoints'} processed: {String(data.data.generation_summary.processed_endpoints ?? 0)} / {String(data.data.generation_summary.total_endpoints ?? 'unknown')}</span>
        <span>Generated candidates: {String(data.data.generation_summary.generated_candidates ?? 'unknown')}</span>
        <span>Validated: {String(data.data.generation_summary.validated_cases ?? 'unknown')}</span>
        <span>Rejected: {String(data.data.generation_summary.rejected_cases ?? 'unknown')}</span>
        <span>Stored standalone templates: {String(data.data.generation_summary.persisted_cases ?? 'unknown')}</span>
        <span>Failed units: {String(data.data.generation_summary.failed_units ?? 0)}</span>
      </div><p className="mt-2 text-xs text-zinc-500">Stored template count includes existing templates from previous jobs; validation counts describe completed generation units.</p>
        {Array.isArray(data.data.generation_summary.error_codes) && data.data.generation_summary.error_codes.length > 0 && <p className="mt-2">Issues: {data.data.generation_summary.error_codes.map(String).join(', ').replace(/_/g, ' ')}</p>}
        {!!data.data.generation_summary.ai_rejection_diagnostics && <CandidateDiagnostics data={data.data.generation_summary.ai_rejection_diagnostics as AIRejectionDiagnostics} />}
      </Card>}
      {!!data?.data.unreadable_records_on_page && <div role="alert" className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">{data.data.unreadable_records_on_page} stored {data.data.unreadable_records_on_page === 1 ? 'record could' : 'records could'} not be displayed on this page. The total includes these records; check backend logs for diagnostics.</div>}
      <Card>
        <CardHeader>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div className="flex items-center gap-3 flex-wrap">
              <div className="relative">
                <Funnel className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-400 h-5 w-5" />
                <input
                  type="text"
                  placeholder="Filter by endpoint ID..."
                  value={endpointFilter}
                  onChange={(e) => { setEndpointFilter(e.target.value); setPage(1); }}
                  className="input pl-10 w-64"
                />
              </div>
              <select
                value={categoryFilter}
                onChange={(e) => { setCategoryFilter(e.target.value); setPage(1); }}
                className="input w-auto"
              >
                <option value="">All Categories</option>
                {CATEGORIES.map(c => <option key={c.value} value={c.value}>{c.label}</option>)}
              </select>
              <select aria-label="Filter by scope" value={scopeFilter} onChange={e => { setScopeFilter(e.target.value); setPage(1) }} className="input w-auto"><option value="">All scopes</option><option value="template">Templates</option><option value="session">Session cases</option></select>
              <select aria-label="Filter by source" value={sourceFilter} onChange={e => { setSourceFilter(e.target.value); setPage(1) }} className="input w-auto"><option value="">All sources</option><option value="deterministic">Deterministic</option><option value="ai">AI</option><option value="cache">Cache</option></select>
              <select aria-label="Filter by recorded validation" value={validationFilter} onChange={e => { setValidationFilter(e.target.value); setPage(1) }} className="input w-auto"><option value="">All validation states</option><option value="valid">Valid at last check</option><option value="invalid">Invalid at last check</option><option value="unknown">Not recorded</option></select>
              <input aria-label="Filter by session ID" placeholder="Session ID" value={sessionFilter} onChange={e => { setSessionFilter(e.target.value); setPage(1) }} className="input w-48" />
            </div>
          </div>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <div className="flex justify-center py-12">
              <div className="animate-spin rounded-full h-8 w-8 border-3 border-brand-500 border-t-transparent" />
            </div>
          ) : isError ? (
            <div role="alert" className="space-y-3 py-8 text-center text-sm text-red-700"><p>Could not load test cases: {typeof (error as any)?.response?.data?.detail === 'string' ? (error as any).response.data.detail : 'Please check the service and try again.'}</p><Button variant="secondary" onClick={() => void refetch()}>Retry</Button></div>
          ) : (
            <>
              {isFetching && <p role="status" className="mb-2 text-sm text-zinc-500">Refreshing test cases…</p>}
              <Table
                columns={columns}
                data={data?.data.test_cases || []}
                keyExtractor={(tc) => tc.id}
                loading={isLoading}
                emptyMessage={endpointFilter || categoryFilter || sessionFilter || scopeFilter || sourceFilter || validationFilter ? "No test cases match the selected filters." : ['pending', 'queued', 'running'].includes(data?.data.generation_status || '') ? "Generation is in progress; no cases have been saved yet." : !data?.data.generation_status ? "Test generation has not been started." : "No cases are available. Check generation status and prerequisites."}
              >
                {({ row }) => {
                  const Icon = categoryIcons[row.category] || Database
                  return (
                    <>
                      <td>
                        <Badge variant="default" className="flex items-center gap-1">
                          <Icon className="h-3 w-3" />
                          {row.category}
                        </Badge>
                      </td>
                      <td className="text-zinc-600 dark:text-zinc-400 text-sm">{row.subcategory}</td>
                      <td className="font-medium text-zinc-900 dark:text-zinc-50 max-w-[300px]"><button className="text-left text-brand-600 hover:underline" onClick={() => setSelectedCase(row)}>{row.title}</button><div className="text-xs font-normal text-zinc-500">{row.metadata?.scenario_intent || row.description}</div><div className="text-xs font-normal text-zinc-500">{row.metadata?.generated_by || 'Unknown source'} · {row.validation_status ? `${row.validation_status} at last check` : 'Validation not recorded'} · {row.session_id ? 'Session case' : row.generation_scope || 'Scope unavailable'}</div></td>
                      <td className="font-mono text-sm text-zinc-500 dark:text-zinc-400">{row.request?.method} {row.request?.path || row.endpoint_id}</td>
                      <td><SeverityBadge severity={row.metadata?.severity || 'unknown'} /></td>
                      <td>
                        {row.generation_scope === 'template' && !row.session_id && <button
                          onClick={(e) => { e.stopPropagation(); setTestCaseToDelete(row.id); setDeleteDialogOpen(true); }}
                          className="p-2 rounded-8 text-zinc-500 hover:text-red-600 hover:bg-red-50 dark:hover:bg-red-900/20 transition-colors"
                          title="Delete"
                        >
                          <Trash className="h-4 w-4" />
                        </button>}
                      </td>
                    </>
                  )
                }}
              </Table>
              {data && data.data.total > pageSize && (
                <Pagination
                  currentPage={page}
                  totalPages={Math.ceil(data.data.total / pageSize)}
                  onPageChange={setPage}
                  pageSize={pageSize}
                  totalItems={data.data.total}
                  showPageSize
                />
              )}
            </>
          )}
        </CardContent>
      </Card>

      <Modal
        isOpen={generateDialogOpen}
        onClose={() => setGenerateDialogOpen(false)}
        title="Generate Test Cases"
        size="md"
      >
        <div className="space-y-6">
          <p className="text-zinc-600 dark:text-zinc-400">Select categories to generate test cases for:</p>
          <div className="grid grid-cols-2 gap-3">
            {CATEGORIES.map(cat => {
              const Icon = cat.icon
              const isSelected = selectedCategories.includes(cat.value)
              return (
                <label
                  key={cat.value}
                  className={clsx(
                    'flex items-center gap-3 p-4 rounded-12 border-2 transition-colors cursor-pointer',
                    isSelected ? 'border-brand-500 bg-brand-50 dark:bg-brand-900/20' : 'border-zinc-200 dark:border-zinc-700 hover:border-zinc-300 dark:hover:border-zinc-600'
                  )}
                >
                  <input
                    type="checkbox"
                    checked={isSelected}
                    onChange={() => handleCategoryChange(cat.value)}
                    className="w-4 h-4 text-brand-600 rounded-6 border-zinc-300 focus:ring-brand-500"
                  />
                  <Icon className={clsx('h-5 w-5', isSelected ? 'text-brand-600' : 'text-zinc-400')} />
                  <span className="font-medium text-zinc-900 dark:text-zinc-50">{cat.label}</span>
                </label>
              )
            })}
          </div>
          <p className="rounded-12 bg-slate-50 p-3 text-sm text-slate-600 dark:bg-slate-900/70 dark:text-slate-300">
            Generation uses the server-configured provider and model. Credentials and model choices are never stored in this browser.
          </p>
          <div>
            <label className="block text-sm font-medium text-zinc-700 dark:text-zinc-300 mb-1.5">Prompt Version</label>
            <Input value={promptVersion} onChange={(e) => setPromptVersion(e.target.value)} placeholder="v1" />
          </div>
          <div className="flex justify-end gap-3 pt-4 border-t border-zinc-200 dark:border-zinc-800">
            <Button variant="secondary" onClick={() => setGenerateDialogOpen(false)}>Cancel</Button>
            <Button onClick={handleGenerate} loading={generateMutation.isPending}>
              <PlayCircle className="h-4 w-4" />
              Generate
            </Button>
          </div>
        </div>
      </Modal>

      <Modal isOpen={!!selectedCase} onClose={() => setSelectedCase(null)} title="Test case details" size="lg">
        {selectedCase && <div className="space-y-4 text-sm">
          <div><h3 className="font-semibold">{selectedCase.title}</h3><p>{selectedCase.description}</p></div>
          <p className="break-all font-mono">{selectedCase.request?.method} {selectedCase.request?.path}</p>
          <p>Source: {selectedCase.metadata?.generated_by || 'Unknown'} · Validation at last check: {selectedCase.validation_status || 'Not recorded'} · {selectedCase.session_id ? `Session ${selectedCase.session_id}` : selectedCase.generation_scope || 'Scope unavailable'}</p>
          <p className="text-xs text-zinc-500">The recorded validation reflects the context used at generation or edit time. Review and approval revalidate the current suite before execution.</p>
          <p>Request header names: {Object.keys(selectedCase.request?.headers || {}).join(', ') || 'None'}<br />Query parameter names: {Object.keys(selectedCase.request?.query_params || {}).join(', ') || 'None'}</p>
          <p className="text-xs text-zinc-500">Request values are hidden to protect credentials and fixtures.</p>
          <div><strong>Expected response and assertions</strong><pre className="mt-1 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-zinc-100 p-3 dark:bg-zinc-900">{JSON.stringify(selectedCase.expected, null, 2)}</pre></div>
          <p>Prerequisites: {selectedCase.required_fixtures?.join(', ') || 'None recorded'} · Identity: {selectedCase.metadata?.identity || 'Not recorded'}</p>
          <p>Dependencies: {selectedCase.metadata?.depends_on?.join(', ') || 'None recorded'}</p>
          {selectedCase.validation_errors?.length ? <p role="alert">Validation errors: {selectedCase.validation_errors.join('; ')}</p> : null}
          {selectedCase.metadata?.rag_sources?.length ? <div><strong>Knowledge references</strong><pre className="max-h-48 overflow-auto whitespace-pre-wrap">{JSON.stringify(selectedCase.metadata.rag_sources, null, 2)}</pre></div> : null}
          <p>Provider: {selectedCase.metadata?.provider || 'Not recorded'} · Model: {selectedCase.metadata?.model || 'Not recorded'}</p>
        </div>}
      </Modal>

      <ConfirmDialog
        isOpen={deleteDialogOpen}
        onClose={() => { setDeleteDialogOpen(false); setTestCaseToDelete(null); }}
        onConfirm={handleDelete}
        title="Delete Test Case"
        message="Are you sure you want to delete this test case? This action cannot be undone."
        confirmText="Delete"
        variant="danger"
        loading={deleteMutation.isPending}
      />
    </div>
  )
}
