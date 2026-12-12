import { useCallback, useState, useEffect } from 'react'
import { Card, Button, Input, ErrorState, Skeleton } from '../components/ui'
import { kbApi, KBStatus, KBSearchResponse } from '../api/endpoints'
import {
  Books,
  MagnifyingGlass,
  ArrowClockwise,
  ShieldCheck,
  Sparkle,
  CheckCircle,
} from '@phosphor-icons/react'
import toast from 'react-hot-toast'

const OWASP_TOP10 = [
  { id: 'api1_bola', code: 'API1:2023', name: 'Broken Object Level Authorization (BOLA)', desc: 'Attackers manipulate IDs to access unauthorized objects.' },
  { id: 'api2_broken_auth', code: 'API2:2023', name: 'Broken Authentication', desc: 'Flawed token validation, weak hashing, or missing expiration.' },
  { id: 'api3_bopla', code: 'API3:2023', name: 'Broken Object Property Level Authorization', desc: 'Excessive data exposure and mass assignment vulnerabilities.' },
  { id: 'api4_resource_consumption', code: 'API4:2023', name: 'Unrestricted Resource Consumption', desc: 'Lack of rate limits, unbounded page sizes, high payload sizes.' },
  { id: 'api5_bfla', code: 'API5:2023', name: 'Broken Function Level Authorization (BFLA)', desc: 'Regular users accessing administrative or privileged actions.' },
  { id: 'api6_business_flow', code: 'API6:2023', name: 'Unrestricted Access to Sensitive Business Flows', desc: 'Automated purchasing, brute forcing, or workflow gaming.' },
  { id: 'api7_ssrf', code: 'API7:2023', name: 'Server Side Request Forgery (SSRF)', desc: 'APIs fetching untrusted remote resources without URI validation.' },
  { id: 'api8_misconfiguration', code: 'API8:2023', name: 'Security Misconfiguration', desc: 'Debug endpoints exposed, unhandled stack traces, open CORS.' },
  { id: 'api9_inventory', code: 'API9:2023', name: 'Improper Inventory Management', desc: 'Outdated API versions (v1 alongside v2), unpatched shadow APIs.' },
  { id: 'api10_unsafe_consumption', code: 'API10:2023', name: 'Unsafe Consumption of APIs', desc: 'Blindly trusting 3rd-party webhook and upstream responses.' },
]

export function KnowledgeBase() {
  const [status, setStatus] = useState<KBStatus | null>(null)
  const [loading, setLoading] = useState(true)
  const [statusError, setStatusError] = useState<string | null>(null)
  const [reindexing, setReindexing] = useState(false)
  const [searchQuery, setSearchQuery] = useState('')
  const [searching, setSearching] = useState(false)
  const [hasSearched, setHasSearched] = useState(false)
  const [searchResults, setSearchResults] = useState<KBSearchResponse['results']>([])
  const [searchMeta, setSearchMeta] = useState<Omit<KBSearchResponse, 'results'> | null>(null)
  const [searchError, setSearchError] = useState<string | null>(null)

  const fetchStatus = useCallback(async () => {
    try {
      const res = await kbApi.status()
      setStatus(res.data)
      setStatusError(null)
    } catch {
      setStatusError('The knowledge-base service did not return its index status. Counts are unavailable until it can be reached.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchStatus()
  }, [fetchStatus])

  useEffect(() => {
    if (!status?.indexing || !['pending', 'running'].includes(status.indexing.status)) return
    const timer = window.setInterval(() => void fetchStatus(), 2000)
    return () => window.clearInterval(timer)
  }, [status?.indexing, fetchStatus])

  const handleReindex = async () => {
    setReindexing(true)
    try {
      const response = await kbApi.reindex()
      toast.success(response.data.status === 'already_running' ? 'Knowledge Base indexing is already running' : 'Knowledge Base re-indexing started')
      await fetchStatus()
      setReindexing(false)
    } catch {
      toast.error('Failed to trigger re-index')
      setReindexing(false)
    }
  }

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!searchQuery.trim()) return

    setSearching(true)
    setHasSearched(true)
    setSearchError(null)
    try {
      const res = await kbApi.search(searchQuery.trim(), undefined, 6)
      const { results, ...meta } = res.data
      setSearchResults(results || [])
      setSearchMeta(meta)
      if (meta.status === 'failed' || meta.status === 'unavailable') {
        setSearchError(`Retrieval ${meta.status}: ${(meta.warnings || []).join(', ') || 'no diagnostic recorded'}`)
      } else if (!results || results.length === 0) {
        toast(meta.status === 'disabled' ? 'Retrieval is disabled (RAG_ENABLED=false)' : 'No relevant knowledge passages found', { icon: 'ℹ️' })
      }
    } catch {
      setSearchResults([])
      setSearchError('Search could not be completed. Check the knowledge-base service and try again.')
    } finally {
      setSearching(false)
    }
  }

  return (
    <div className="mx-auto max-w-6xl space-y-6 page-enter">
      {/* Header */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold text-zinc-900 dark:text-zinc-50 flex items-center gap-2">
            <Books className="w-7 h-7 text-brand-600" />
            Security Knowledge Base
          </h1>
          <p className="text-sm text-zinc-500 dark:text-zinc-400 mt-1">
            Section-chunked OWASP API Top 10 (2023) and HTTP testing guidance, searched with local embeddings re-ranked by BM25, or BM25 alone when embeddings are unavailable. Private specification retrieval is opt-in and owner-scoped.
          </p>
        </div>

        <Button
          onClick={handleReindex}
          loading={reindexing || ['pending', 'running'].includes(status?.indexing?.status || '')}
          variant="secondary"
          size="sm"
          className="self-start"
        >
          <ArrowClockwise className="w-4 h-4" />
          <span>Re-index KB</span>
        </Button>
      </div>

      {statusError && <ErrorState title="Knowledge-base status is unavailable" description={statusError} onRetry={() => void fetchStatus()} />}

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <Card className="p-4">
          <p className="text-xs text-zinc-500 dark:text-zinc-400">Corpus Chunks</p>
          <div className="mt-1 text-2xl font-bold text-zinc-900 dark:text-zinc-50">
            {loading ? <Skeleton className="h-7 w-10" /> : status?.corpus?.chunks ?? '—'}
          </div>
        </Card>
        <Card className="p-4">
          <p className="text-xs text-zinc-500 dark:text-zinc-400">OWASP Vector Chunks</p>
          <div className="mt-1 text-2xl font-bold text-brand-600">
            {loading ? <Skeleton className="h-7 w-10" /> : status?.owasp_count ?? '—'}
          </div>
        </Card>
        <Card className="p-4">
          <p className="text-xs text-zinc-500 dark:text-zinc-400">HTTP Vector Chunks</p>
          <div className="mt-1 text-2xl font-bold text-zinc-900 dark:text-zinc-50">
            {loading ? <Skeleton className="h-7 w-10" /> : status?.http_kb_count ?? '—'}
          </div>
        </Card>
        <Card className="p-4">
          <p className="text-xs text-zinc-500 dark:text-zinc-400">Private Spec Vector Chunks</p>
          <div className="mt-1 text-2xl font-bold text-zinc-900 dark:text-zinc-50">
            {loading ? <Skeleton className="h-7 w-10" /> : status?.spec_chunks_count ?? '—'}
          </div>
        </Card>
      </div>

      {status && (
        <Card className="p-4 text-sm space-y-1.5">
          <p>Retrieval {status.rag_enabled ? 'enabled' : 'disabled'} · configured mode: {status.configured_retrieval_mode || 'unknown'} · effective mode: {status.effective_retrieval_mode || 'unknown'} · embeddings {status.embedding_provider === 'none' ? 'off (lexical only)' : status.embedding_model || 'unknown'} · lexical fallback {status.lexical_fallback_enabled ? 'on' : 'off'}</p>
          <p>Readiness: <span className="font-medium">{(status.overall_retrieval_readiness || status.vector_state || 'unknown').replace(/_/g, ' ')}</span> · model lifecycle: {(status.embedding_model_lifecycle || 'unknown').replace(/_/g, ' ')} · vector store: {status.vector_store_availability || 'unknown'} · index freshness: {status.vector_index_freshness || 'unknown'} · lexical index: {status.lexical_index_availability || 'unknown'}</p>
          <p>Corpus: {status.corpus?.documents ?? 'unknown'} documents · {status.corpus?.chunks ?? 'unknown'} chunks</p>
          <p className="break-all text-xs text-zinc-500">Corpus version: {status.corpus_content_version || 'unknown'} · Chunking: {status.chunking_configuration_version || 'unknown'} · Embedding config: {status.embedding_configuration_version || 'unknown'} · Vector index: {status.vector_index_version || 'unknown'}</p>
          <p className="break-all">Knowledge version {status.knowledge_version || 'unknown'} · {status.vector_state === 'disabled' ? 'vector indexing disabled' : status.index_current ? 'vector index current' : `vector index not current (indexed ${status.indexed_knowledge_version || 'never'})`}</p>
          {status.indexing && <p role="status">Indexing: {status.indexing.status.replace(/_/g, ' ')}{status.indexing.total_documents != null ? ` · ${status.indexing.processed_documents || 0}/${status.indexing.total_documents} documents processed · ${status.indexing.failed_documents || 0} failed` : ''}{status.indexing.current_document ? ` · processing ${status.indexing.current_document}` : ''}{status.indexing.error ? ` · ${status.indexing.error}` : ''}</p>}
          {status.embedding_error && <p role="alert" className="text-red-700">Embedding: {status.embedding_error}</p>}
          {status.manifest && <p>Manifest: {status.manifest.documents} documents · {status.manifest.chunks} chunks{status.manifest.updated_at ? ` · updated ${status.manifest.updated_at}` : ''}</p>}
          {status.cache && <p>Retrieval cache: {status.cache.entries} entries · {status.cache.hits} hits / {status.cache.misses} misses</p>}
          {!!status.actionable_warnings?.length && <ul className="list-disc pl-5 text-xs text-amber-700" role="alert">{status.actionable_warnings.map((w, idx) => <li key={idx}>{w}</li>)}</ul>}
          {!!status.dependency_preflight?.missing.length && <p className="text-amber-700" role="alert">Vector dependencies unavailable: {status.dependency_preflight.missing.join(', ')}. {status.dependency_preflight.message} Lexical retrieval {status.lexical_fallback_enabled ? 'remains available when enabled' : 'is disabled'}.</p>}
          {status.collection_errors && Object.keys(status.collection_errors).length > 0 && <p className="text-red-700">Collection errors: {Object.entries(status.collection_errors).map(([name, error]) => `${name}: ${error}`).join(', ')}</p>}
        </Card>
      )}

      {/* Vector Search Box */}
      <Card className="p-6">
        <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100 flex items-center gap-2 mb-3">
          <Sparkle className="w-5 h-5 text-brand-600" />
          Knowledge Search
        </h2>
        <form onSubmit={handleSearch} className="flex gap-2">
          <div className="flex-1">
            <Input
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="e.g. Broken object level authorization on order ID or status 403 handling"
              className="text-sm"
            />
          </div>
          <Button type="submit" loading={searching} className="px-6">
            <MagnifyingGlass className="w-4 h-4" />
            <span>Search</span>
          </Button>
        </form>

        {searchResults.length > 0 && (
          <div className="mt-6 space-y-3">
            <p className="text-xs font-semibold text-zinc-500 uppercase tracking-wider">
              Search Results ({searchResults.length})
            </p>
            {searchMeta && <p className="text-xs text-zinc-500">Method: {searchMeta.method === 'hybrid' ? 'vector retrieval re-ranked lexically' : searchMeta.method === 'lexical' ? 'lexical (BM25) retrieval' : searchMeta.method} · {searchMeta.cache_hit ? 'served from retrieval cache' : 'fresh retrieval'}{searchMeta.duration_ms != null ? ` · ${searchMeta.duration_ms.toFixed(1)} ms` : ''}{searchMeta.warnings?.length ? ` · ${searchMeta.warnings.join(', ')}` : ''}</p>}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
              {searchResults.map((res, i) => (
                <div
                  key={i}
                  className="p-3.5 rounded-12 border border-zinc-200 dark:border-zinc-800 bg-zinc-50 dark:bg-zinc-900/60 space-y-1.5"
                >
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-brand-600">
                      {res.metadata?.document_title || res.metadata?.category || res.metadata?.kind || 'KB Document'}{res.metadata?.section ? ` › ${res.metadata.section}` : ''}
                    </span>
                    {res.score !== undefined && (
                      <span className="text-[11px] font-mono text-zinc-400" title="Ranking score, not a probability">
                        rank score {Number(res.score).toFixed(3)}{res.vector_similarity != null ? ` · cos ${Number(res.vector_similarity).toFixed(2)}` : ''}
                      </span>
                    )}
                  </div>
                  <p className="text-xs text-zinc-700 dark:text-zinc-300 line-clamp-3 font-mono">
                    {res.text}
                  </p>
                </div>
              ))}
            </div>
          </div>
        )}
        {searchError && <p className="mt-4 rounded-12 bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950/30 dark:text-red-300" role="alert">{searchError}</p>}
        {!searching && !searchError && hasSearched && searchResults.length === 0 && (
          <p className="mt-4 rounded-12 bg-slate-50 p-3 text-sm text-slate-600 dark:bg-slate-900/60 dark:text-slate-300">No matching knowledge-base chunks were found. Try a broader question or different terminology.</p>
        )}
      </Card>

      {/* OWASP Top 10 Reference */}
      <div className="space-y-3">
        <h2 className="text-base font-semibold text-zinc-900 dark:text-zinc-100 flex items-center gap-2">
          <ShieldCheck className="w-5 h-5 text-brand-600" />
          OWASP API Security Top 10 (2023) Reference Documents
        </h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {OWASP_TOP10.map((item) => (
            <Card key={item.id} className="p-4 hover:border-brand-500/50 transition-colors">
              <div className="flex items-start justify-between gap-2">
                <span className="px-2 py-0.5 rounded-8 text-xs font-bold font-mono bg-brand-50 text-brand-700 border border-brand-200 dark:bg-brand-950/40 dark:text-brand-300 dark:border-brand-800">
                  {item.code}
                </span>
                <span className="inline-flex items-center gap-1 text-[11px] text-zinc-500 font-medium">
                  <CheckCircle className="w-3.5 h-3.5 text-brand-600" />
                  Reference topic
                </span>
              </div>
              <h3 className="text-sm font-semibold text-zinc-900 dark:text-zinc-100 mt-2">
                {item.name}
              </h3>
              <p className="text-xs text-zinc-500 dark:text-zinc-400 mt-1">
                {item.desc}
              </p>
            </Card>
          ))}
        </div>
      </div>
    </div>
  )
}
