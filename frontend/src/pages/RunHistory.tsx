import { useState, useEffect } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { useRuns } from '../hooks/useRuns'
import { specsApi } from '../api/endpoints'
import { Card, CardHeader, CardContent } from '../components/ui/Card'
import { Button } from '../components/ui/Button'
import { Badge, StatusBadge } from '../components/ui/Badge'
import { Table, Pagination } from '../components/ui/Table'
import { ClockCounterClockwise, Funnel, Plus, FileText } from '@phosphor-icons/react'
import { formatDistanceToNow } from 'date-fns'

export function RunHistory() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const [page, setPage] = useState(1)
  const [pageSize] = useState(20)
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState(searchParams.get('status') || '')
  const [specFilter, setSpecFilter] = useState(searchParams.get('spec_id') || '')
  const [specs, setSpecs] = useState<Array<{id: string, name: string}>>([])

  const { data, isLoading } = useRuns(page, pageSize, specFilter || undefined, statusFilter || undefined)

  useEffect(() => {
    loadSpecs()
  }, [])

  const loadSpecs = async () => {
    try {
      const response = await specsApi.list({ page: 1, page_size: 100 })
      setSpecs(response.data.specs.map(s => ({ id: s.id, name: s.name })))
    } catch {
      // ignore
    }
  }

  const filteredRuns = (data?.data.runs || []).filter(run => {
    if (search && !run.name.toLowerCase().includes(search.toLowerCase())) return false
    return true
  })

  const columns = [
    { key: 'name', header: 'Name', sortable: true },
    { key: 'spec_id', header: 'Spec' },
    { key: 'status', header: 'Status', width: '120px' },
    { key: 'summary', header: 'Results', width: '200px' },
    { key: 'duration', header: 'Duration', width: '100px' },
    { key: 'created_at', header: 'Created', width: '140px', sortable: true },
    { key: 'actions', header: '', width: '100px' },
  ]

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-zinc-900 dark:text-zinc-50">Test Runs</h1>
          <p className="text-zinc-500 dark:text-zinc-400 mt-1">History of test executions and results</p>
        </div>
        <Button onClick={() => navigate('/sessions/new')}>
          <Plus className="h-4 w-4" />
          New assessment
        </Button>
      </div>

      <Card>
        <CardHeader>
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
            <div className="flex items-center gap-3 flex-wrap">
              <div className="relative">
                <Funnel className="absolute left-3 top-1/2 -translate-y-1/2 text-zinc-400 h-5 w-5" />
                <input
                  type="text"
                  placeholder="Filter by name..."
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  className="input pl-10 w-64"
                />
              </div>
              <select
                value={statusFilter}
                onChange={(e) => { setStatusFilter(e.target.value); setPage(1); }}
                className="input w-auto"
              >
                <option value="">All Status</option>
                <option value="pending">Pending</option>
                <option value="running">Running</option>
                <option value="completed">Completed</option>
                <option value="failed">Failed</option>
                <option value="cancelled">Cancelled</option>
              </select>
              <select
                value={specFilter}
                onChange={(e) => { setSpecFilter(e.target.value); setPage(1); }}
                className="input w-auto"
              >
                <option value="">All Specs</option>
                {specs.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </div>
          </div>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <div className="flex justify-center py-12">
              <div className="animate-spin rounded-full h-8 w-8 border-3 border-brand-500 border-t-transparent" />
            </div>
          ) : (
            <>
              <Table
                columns={columns}
                data={filteredRuns}
                keyExtractor={(run) => run.id}
                loading={isLoading}
                emptyMessage="No test runs found"
                onRowClick={(run) => navigate(`/runs/${run.id}`)}
              >
                {({ row }) => (
                  <>
                    <td className="font-medium text-zinc-900 dark:text-zinc-50 max-w-[200px] truncate">{row.name}</td>
                    <td className="text-zinc-600 dark:text-zinc-400 text-sm">{specs.find(s => s.id === row.spec_id)?.name || row.spec_id}</td>
                    <td><StatusBadge status={row.status} /></td>
                    <td>
                      <div className="flex items-center gap-2">
                        <Badge variant="success" size="sm">{row.summary.passed} passed</Badge>
                        {row.summary.failed > 0 && <Badge variant="error" size="sm">{row.summary.failed} failed</Badge>}
                        {row.summary.errors > 0 && <Badge variant="warning" size="sm">{row.summary.errors} errors</Badge>}
                        {row.summary.skipped > 0 && <Badge variant="gray" size="sm">{row.summary.skipped} skipped</Badge>}
                      </div>
                    </td>
                    <td className="text-zinc-500 dark:text-zinc-400 text-sm">{row.summary.duration_seconds?.toFixed(1)}s</td>
                    <td className="text-zinc-500 dark:text-zinc-400 text-sm">{formatDistanceToNow(new Date(row.created_at), { addSuffix: true })}</td>
                    <td>
                      <div className="flex items-center gap-2" onClick={(e) => e.stopPropagation()}>
                        <Link to={`/runs/${row.id}`} className="p-1.5 rounded-8 text-zinc-500 hover:text-brand-600 hover:bg-brand-50 dark:hover:bg-brand-900/20 transition-colors" title="View Run">
                          <ClockCounterClockwise className="h-4 w-4" />
                        </Link>
                        {row.status === 'completed' && (
                          <Link to={`/reports/${row.id}`} className="p-1.5 rounded-8 text-zinc-500 hover:text-brand-600 hover:bg-brand-50 dark:hover:bg-brand-900/20 transition-colors" title="View Report">
                            <FileText className="h-4 w-4" />
                          </Link>
                        )}
                      </div>
                    </td>
                  </>
                )}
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


    </div>
  )
}