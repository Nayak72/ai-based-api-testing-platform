import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { Card, Button, Input, ErrorState, Skeleton, Badge } from '../components/ui'
import {
  specsApi,
  catalogApi,
  sessionsApi,
  providersApi,
  kbApi,
} from '../api/endpoints'
import {
  ShieldCheck,
  Globe,
  Database,
  RocketLaunch,
  Cpu,
  ArrowRight,
  ArrowLeft,
  Storefront,
  Key,
  Sliders,
  CheckCircle,
  WarningCircle,
} from '@phosphor-icons/react'
import toast from 'react-hot-toast'

type SourceType = 'vulnshop' | 'catalog' | 'existing' | 'url'
type TestingStrategy = 'hybrid' | 'contract' | 'exploratory'

const WIZARD_STAGES = [
  { num: 1, label: 'Target' },
  { num: 2, label: 'API Config' },
  { num: 3, label: 'Auth & Fixtures' },
  { num: 4, label: 'Test Strategy' },
  { num: 5, label: 'AI Setup' },
  { num: 6, label: 'Review & Start' },
] as const

export function NewSession() {
  const navigate = useNavigate()
  const [step, setStep] = useState(1)

  // Stage 1 & 2: Target & API Config
  const [sourceType, setSourceType] = useState<SourceType>('vulnshop')
  const [mode, setMode] = useState<'local' | 'online'>('local')
  const [selectedSpecId, setSelectedSpecId] = useState<string>('')
  const [selectedCatalogId, setSelectedCatalogId] = useState<string>('jsonplaceholder')
  const [urlInput, setUrlInput] = useState<string>('')
  const [importingUrl, setImportingUrl] = useState(false)
  const [baseUrl, setBaseUrl] = useState<string>('http://127.0.0.1:8001')

  // Stage 3: Auth & Fixtures
  const [authType, setAuthType] = useState<'none' | 'bearer' | 'api_key'>('none')
  const [authToken, setAuthToken] = useState<string>('')
  const [secondaryAuthType, setSecondaryAuthType] = useState<'none' | 'bearer' | 'api_key'>('none')
  const [secondaryAuthToken, setSecondaryAuthToken] = useState<string>('')
  const [ownedAttestation, setOwnedAttestation] = useState(true)
  const [fixtureText, setFixtureText] = useState('')
  const [includeAuthDemo, setIncludeAuthDemo] = useState(false)

  // Stage 4: Test Strategy
  const [categories, setCategories] = useState<string[]>(['functional', 'edge', 'malformed', 'security'])
  const [testingStrategy, setTestingStrategy] = useState<TestingStrategy>('hybrid')
  const [intensity, setIntensity] = useState<'safe' | 'standard' | 'aggressive'>('standard')

  // Stage 5: AI Config
  const [forceDeterministic, setForceDeterministic] = useState(false)

  // Stage 6: Review & Start
  const [launching, setLaunching] = useState(false)
  const [sessionName, setSessionName] = useState('VulnShop V2 OWASP Assessment')
  const [stepErrors, setStepErrors] = useState<Record<number, string>>({})
  const firstInvalidRef = useRef<HTMLDivElement>(null)

  const specsQuery = useQuery({ queryKey: ['specs', 'session-picker'], queryFn: () => specsApi.list({ page_size: 100 }) })
  const catalogQuery = useQuery({ queryKey: ['catalog'], queryFn: () => catalogApi.list() })
  const activeProviderQuery = useQuery({ queryKey: ['providers', 'active'], queryFn: () => providersApi.active() })
  const kbStatusQuery = useQuery({ queryKey: ['kb', 'status', 'wizard'], queryFn: () => kbApi.status() })

  const specs = useMemo(() => specsQuery.data?.data.specs ?? [], [specsQuery.data])
  const catalogItems = useMemo(() => catalogQuery.data?.data.entries ?? [], [catalogQuery.data])
  const vulnshopEntry = useMemo(() => catalogItems.find((c) => c.id === 'vulnshop'), [catalogItems])
  const publicCatalogItems = useMemo(() => catalogItems.filter((c) => c.id !== 'vulnshop'), [catalogItems])
  const selectedSpec = useMemo(() => specs.find((s) => s.id === selectedSpecId), [specs, selectedSpecId])
  const selectedCatalog = useMemo(() => catalogItems.find((c) => c.id === selectedCatalogId), [catalogItems, selectedCatalogId])

  const optionLoading = specsQuery.isLoading || catalogQuery.isLoading
  const optionError = specsQuery.isError || catalogQuery.isError

  useEffect(() => {
    if (sourceType === 'vulnshop' && vulnshopEntry?.base_url) {
      setBaseUrl(vulnshopEntry.base_url)
    }
  }, [sourceType, vulnshopEntry?.base_url])

  useEffect(() => {
    if (Object.keys(stepErrors).length) firstInvalidRef.current?.focus()
  }, [stepErrors])

  const handleSourceSelect = (type: SourceType) => {
    setSourceType(type)
    setStepErrors((e) => ({ ...e, 1: '', 2: '' }))
    if (type === 'vulnshop') {
      setMode('local')
      setBaseUrl(vulnshopEntry?.base_url || 'http://127.0.0.1:8001')
      setOwnedAttestation(true)
      setSessionName('VulnShop V2 OWASP Assessment')
    } else if (type === 'catalog') {
      setMode('online')
      setOwnedAttestation(false)
      setCategories((prev) => prev.filter((c) => c !== 'security'))
      if (selectedCatalog) {
        setBaseUrl(selectedCatalog.base_url)
        setSessionName(`${selectedCatalog.name} Assessment`)
      }
    } else if (type === 'existing') {
      setMode('local')
      setSessionName('OpenAPI Specification Audit')
    } else if (type === 'url') {
      setMode('online')
      setOwnedAttestation(false)
      setCategories((prev) => prev.filter((c) => c !== 'security'))
      setSessionName('Remote OpenAPI Assessment')
    }
  }

  const handleUrlImport = async () => {
    if (!urlInput.trim()) {
      toast.error('Enter a valid specification URL')
      return
    }
    setImportingUrl(true)
    try {
      const res = await specsApi.importFromUrl({ url: urlInput.trim(), mode })
      toast.success('Specification imported')
      setSelectedSpecId(res.data.id)
      if (res.data.base_url) setBaseUrl(res.data.base_url)
      setSourceType('existing')
      await specsQuery.refetch()
    } catch (err: any) {
      toast.error(err.response?.data?.detail || 'Import failed')
    } finally {
      setImportingUrl(false)
    }
  }

  const toggleCategory = (cat: string) => {
    if (cat === 'security' && mode === 'online' && !ownedAttestation) return
    setCategories((prev) => (prev.includes(cat) ? prev.filter((c) => c !== cat) : [...prev, cat]))
  }

  const validateStage = (s: number): string | null => {
    if (s === 2) {
      if (sourceType === 'catalog' && !selectedCatalogId) return 'Select a public catalog entry.'
      if (sourceType === 'existing' && !selectedSpecId) return 'Select a parsed specification.'
      if (sourceType === 'url') return 'Import the OpenAPI URL before continuing.'
      if (!baseUrl.trim()) return 'Target base URL is required.'
    }
    if (s === 3 && mode === 'online' && categories.includes('security') && !ownedAttestation) {
      return 'Ownership attestation is required for online security testing.'
    }
    if (s === 4 && categories.length === 0) return 'Select at least one test category.'
    return null
  }

  const moveToStep = (next: number) => {
    if (next > step) {
      const err = validateStage(step)
      if (err) {
        setStepErrors((e) => ({ ...e, [step]: err }))
        return
      }
    }
    setStepErrors((e) => ({ ...e, [step]: '' }))
    setStep(next)
  }

  const handleStartSession = async () => {
    if (!sessionName.trim() || categories.length === 0) {
      setStepErrors((e) => ({ ...e, 6: 'Enter a session name and select at least one category.' }))
      return
    }
    if (mode === 'online' && categories.includes('security') && !ownedAttestation) {
      toast.error('Online security testing requires ownership attestation')
      return
    }

    const pathFixtures: Record<string, string> = {}
    for (const line of fixtureText.split('\n').map((l) => l.trim()).filter(Boolean)) {
      const [name, ...rest] = line.split('=')
      if (!name || !rest.length) {
        toast.error(`Fixture line must follow key=value: ${line}`)
        return
      }
      pathFixtures[name.trim()] = rest.join('=').trim()
    }

    setLaunching(true)
    try {
      let finalSpecId = selectedSpecId
      if (sourceType === 'vulnshop') {
        // Always call version/hash-verified catalog importer (never match by name!)
        const res = await catalogApi.import('vulnshop')
        finalSpecId = res.data.spec_id
      } else if (sourceType === 'catalog') {
        const res = await catalogApi.import(selectedCatalogId)
        finalSpecId = res.data.spec_id
      }
      if (!finalSpecId) {
        toast.error('Select or import a specification before launching')
        return
      }

      const res = await sessionsApi.create({
        spec_id: finalSpecId,
        name: sessionName.trim(),
        mode,
        base_url: baseUrl.trim() || undefined,
        auth_type: authType === 'none' ? undefined : authType,
        auth_token: authToken || undefined,
        secondary_auth_type: secondaryAuthType === 'none' ? undefined : secondaryAuthType,
        secondary_auth_token: secondaryAuthToken || undefined,
        categories,
        intensity,
        testing_strategy: testingStrategy,
        demo_preset: sourceType === 'vulnshop' ? 'vulnshop' : undefined,
        include_auth_demo: sourceType === 'vulnshop' ? includeAuthDemo : undefined,
        force_deterministic: forceDeterministic,
        owned_host_attestation: ownedAttestation,
        agentic: true,
        path_fixtures: Object.keys(pathFixtures).length ? pathFixtures : undefined,
      })

      toast.success('Assessment session created')
      navigate(`/sessions/${res.data.session_id || res.data.id}`)
    } catch (err: any) {
      const detail = err.response?.data?.detail
      toast.error(typeof detail === 'string' ? detail : err.message || 'Failed to launch session')
    } finally {
      setLaunching(false)
    }
  }

  const aiActive = activeProviderQuery.data?.data
  const kb = kbStatusQuery.data?.data

  return (
    <div className="mx-auto max-w-[1440px] space-y-6 page-enter">
      <div className="page-header">
        <div>
          <p className="page-kicker">Assessment configuration</p>
          <h1 className="flex items-center gap-2 text-2xl font-semibold text-[var(--app-text)]">
            <RocketLaunch className="w-7 h-7 text-brand-600" />
            New Test Session
          </h1>
          <p className="mt-1 text-sm text-[var(--app-text-muted)]">
            Configure target scope, identity prerequisites, hybrid generation strategy, and AI provider settings.
          </p>
        </div>
        <div className="hidden rounded-lg border bg-[var(--app-surface)] px-3 py-2 text-xs text-[var(--app-text-muted)] lg:block">
          <span className="font-mono text-brand-600 tabular-nums">STAGE {step}/6</span>
          <span className="mx-2 text-[#c0c6d0]">·</span>
          {WIZARD_STAGES[step - 1].label}
        </div>
      </div>

      {optionError && (
        <ErrorState
          title="Configuration options could not be loaded"
          description="Specifications or catalog entries are unavailable."
          onRetry={() => { void specsQuery.refetch(); void catalogQuery.refetch() }}
        />
      )}

      <ol className="grid grid-cols-3 sm:grid-cols-6 gap-2 rounded-xl border bg-[var(--app-surface)] p-3 shadow-[var(--app-shadow)]" aria-label="Setup stages">
        {WIZARD_STAGES.map((s) => (
          <li key={s.num} className="flex min-w-0 items-center gap-2">
            <button
              type="button"
              onClick={() => s.num < step && moveToStep(s.num)}
              disabled={s.num > step}
              aria-current={step === s.num ? 'step' : undefined}
              className={`w-7 h-7 shrink-0 rounded-full flex items-center justify-center text-xs font-bold transition-colors ${
                step === s.num
                  ? 'bg-brand-600 text-white'
                  : step > s.num
                  ? 'bg-brand-100 text-brand-700 dark:bg-brand-950/60 dark:text-brand-300'
                  : 'bg-[var(--app-surface-muted)] text-[var(--app-text-muted)]'
              }`}
            >
              {step > s.num ? '✓' : s.num}
            </button>
            <span className={`truncate text-xs font-medium hidden md:inline ${step === s.num ? 'text-[var(--app-text)]' : 'text-[var(--app-text-muted)]'}`}>
              {s.label}
            </span>
          </li>
        ))}
      </ol>

      {stepErrors[step] && (
        <div ref={firstInvalidRef} tabIndex={-1} role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-800 outline-none dark:border-red-900/60 dark:bg-red-950/30 dark:text-red-200">
          {stepErrors[step]}
        </div>
      )}

      {/* STAGE 1: TARGET CONFIGURATION */}
      {step === 1 && (
        <Card className="p-6 space-y-4">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <div>
              <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 1 · Select Assessment Target</h2>
              <p className="text-xs text-[var(--app-text-muted)]">Choose an isolated local demonstration lab, public API, or uploaded OpenAPI specification.</p>
            </div>
            <div className="inline-flex rounded-lg border bg-[var(--app-surface-muted)] p-1 text-xs">
              {(['local', 'online'] as const).map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => {
                    setMode(m)
                    if (m === 'online' && !ownedAttestation) {
                      setCategories((prev) => prev.filter((c) => c !== 'security'))
                    }
                  }}
                  className={`px-3 py-1.5 rounded-md font-medium capitalize transition-colors ${
                    mode === m ? 'bg-[var(--app-surface)] text-brand-600 shadow-sm' : 'text-[var(--app-text-muted)]'
                  }`}
                >
                  {m} Target Policy
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3" role="radiogroup" aria-label="Target source">
            {[
              { id: 'vulnshop' as SourceType, title: 'VulnShop V2 OWASP Lab', desc: 'Isolated local OWASP Top 10 lab with /v2 compliant comparisons & auto identities', icon: Storefront },
              { id: 'catalog' as SourceType, title: 'Public API Catalogue', desc: 'Bundled JSONPlaceholder, DummyJSON, httpbin, and PokeAPI contracts', icon: Globe },
              { id: 'existing' as SourceType, title: 'Existing Specification', desc: 'Reuse a parsed OpenAPI or Postman collection from your workspace', icon: Database },
              { id: 'url' as SourceType, title: 'OpenAPI URL Import', desc: 'Import and parse a live schema URL directly before configuration', icon: ShieldCheck },
            ].map((item) => {
              const Icon = item.icon
              const active = sourceType === item.id
              return (
                <button
                  key={item.id}
                  type="button"
                  role="radio"
                  aria-checked={active}
                  onClick={() => handleSourceSelect(item.id)}
                  className={`p-4 rounded-xl border-2 text-left transition-colors ${
                    active ? 'border-brand-600 bg-brand-50/50 dark:bg-brand-950/20' : 'border-zinc-200 dark:border-zinc-800 hover:border-zinc-300'
                  }`}
                >
                  <Icon className={`w-6 h-6 mb-2 ${active ? 'text-brand-600' : 'text-zinc-400'}`} />
                  <p className="text-sm font-semibold text-[var(--app-text)]">{item.title}</p>
                  <p className="text-xs text-[var(--app-text-muted)] mt-1">{item.desc}</p>
                </button>
              )
            })}
          </div>
        </Card>
      )}

      {/* STAGE 2: API CONFIGURATION */}
      {step === 2 && (
        <Card className="p-6 space-y-5">
          <div>
            <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 2 · API & Contract Configuration</h2>
            <p className="text-xs text-[var(--app-text-muted)]">Verify target URL, specification version, and execution policy.</p>
          </div>

          {optionLoading ? (
            <div className="space-y-3"><Skeleton className="h-10 w-full" /><Skeleton className="h-20 w-full" /></div>
          ) : (
            <>
              {sourceType === 'vulnshop' && (
                <div className="rounded-xl border border-brand-200 bg-brand-50/40 dark:border-brand-900 dark:bg-brand-950/20 p-4 text-xs space-y-1">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-[var(--app-text)]">VulnShop V2 · Hash-Verified Catalog Preset</span>
                    <Badge variant="info" size="sm">Version {vulnshopEntry?.version || '2.0.0'}</Badge>
                  </div>
                  <p className="text-[var(--app-text-muted)]">
                    Automatically imports/reuses the latest versioned VulnShop OpenAPI contract ({vulnshopEntry?.spec_hash?.slice(0, 18) || 'sha256 verified'}) without altering historical runs.
                  </p>
                </div>
              )}

              {sourceType === 'catalog' && (
                <div className="space-y-2">
                  <label className="text-xs font-medium text-[var(--app-text-muted)]">Public Catalogue Entry</label>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    {publicCatalogItems.map((c) => (
                      <button
                        key={c.id}
                        type="button"
                        onClick={() => {
                          setSelectedCatalogId(c.id)
                          setBaseUrl(c.base_url)
                          setSessionName(`${c.name} Assessment`)
                        }}
                        className={`p-3 rounded-lg border text-left text-xs ${
                          selectedCatalogId === c.id ? 'border-brand-600 bg-brand-50/50 dark:bg-brand-950/20' : 'border-zinc-200 dark:border-zinc-800'
                        }`}
                      >
                        <div className="flex justify-between items-center font-semibold">
                          <span>{c.name}</span>
                          {c.version && <span className="font-mono text-[10px] text-zinc-500">v{c.version}</span>}
                        </div>
                        <p className="font-mono text-[11px] text-brand-600 mt-0.5 truncate">{c.base_url}</p>
                        <p className="text-[var(--app-text-muted)] mt-1 line-clamp-2">{c.notes || c.description}</p>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {sourceType === 'existing' && (
                <div className="space-y-2">
                  <div className="flex items-center justify-between">
                    <label className="text-xs font-medium text-[var(--app-text-muted)]">Parsed Workspace Specifications</label>
                    <Button size="sm" variant="ghost" onClick={() => navigate('/specs/upload')}>Upload new file</Button>
                  </div>
                  <select
                    className="input"
                    value={selectedSpecId}
                    onChange={(e) => {
                      const s = specs.find((x) => x.id === e.target.value)
                      setSelectedSpecId(e.target.value)
                      if (s?.base_url) setBaseUrl(s.base_url)
                    }}
                  >
                    <option value="">Select a ready specification...</option>
                    {specs.filter((s) => s.status === 'ready').map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.name} ({s.endpoints_count} endpoints · v{s.spec_version || '1.0'})
                      </option>
                    ))}
                  </select>
                </div>
              )}

              {sourceType === 'url' && (
                <div className="flex gap-2">
                  <Input
                    label="OpenAPI / Swagger JSON URL"
                    value={urlInput}
                    onChange={(e) => setUrlInput(e.target.value)}
                    placeholder="https://example.com/openapi.json"
                  />
                  <Button className="self-end" onClick={handleUrlImport} loading={importingUrl}>Import</Button>
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2 border-t">
                <Input
                  label="Target Base URL"
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder="http://127.0.0.1:8001"
                />
                <div className="rounded-lg border bg-[var(--app-surface-muted)] p-3 text-xs space-y-1">
                  <p className="font-semibold text-[var(--app-text)]">Policy & Contract Summary</p>
                  <p>Execution Policy: <strong className="uppercase">{mode}</strong> {mode === 'online' ? '(SSRF/DNS guardrails + strict rate limit)' : '(loopback/authorized private target)'}</p>
                  <p>Spec Status: {selectedSpec ? `${selectedSpec.endpoints_count} endpoints (v${selectedSpec.spec_version || '1.0'})` : sourceType === 'vulnshop' ? '24 endpoints (10 OWASP modules + /v2)' : selectedCatalog ? `${selectedCatalog.name} ready` : 'Ready on import'}</p>
                </div>
              </div>
            </>
          )}
        </Card>
      )}

      {/* STAGE 3: AUTHENTICATION & FIXTURES */}
      {step === 3 && (
        <Card className="p-6 space-y-5">
          <div className="flex items-center gap-2">
            <Key className="w-5 h-5 text-brand-600" />
            <div>
              <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 3 · Authentication & Fixture Prerequisites</h2>
              <p className="text-xs text-[var(--app-text-muted)]">Credentials are encrypted at rest on the backend and never echoed into prompts, evidence, or reports.</p>
            </div>
          </div>

          {sourceType === 'vulnshop' && (
            <div className="rounded-xl border border-emerald-200 bg-emerald-50/50 dark:border-emerald-900 dark:bg-emerald-950/20 p-4 space-y-3 text-xs">
              <div className="flex items-center justify-between flex-wrap gap-2">
                <p className="font-semibold text-emerald-900 dark:text-emerald-200">Automatic VulnShop Synthetic Identity & Fixture Preset Active</p>
                <div className="flex flex-wrap gap-1.5">
                  {['Primary (Alice)', 'Secondary (Bob)', 'Admin', 'Anonymous'].map((idLabel) => (
                    <Badge key={idLabel} variant="success" size="sm">{idLabel}: Ready</Badge>
                  ))}
                </div>
              </div>
              <p className="text-[var(--app-text-muted)]">
                Synthetic tokens and resource fixtures (<code>user_id=1</code>, <code>order_id=101</code>, <code>product_id=1</code>) are supplied securely by the backend without requiring a login step.
              </p>
              <label className="flex items-center gap-2 text-xs font-medium text-[var(--app-text)] cursor-pointer pt-1">
                <input
                  type="checkbox"
                  checked={includeAuthDemo}
                  onChange={(e) => setIncludeAuthDemo(e.target.checked)}
                />
                <span>Include OWASP API2 authentication checks (<code>POST /login</code> &amp; <code>POST /v2/login</code> — excluded from default run)</span>
              </label>
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
            <div className="rounded-xl border p-4 space-y-3">
              <p className="text-xs font-semibold uppercase tracking-wider text-[var(--app-text-muted)]">Primary Identity override (optional)</p>
              <select className="input text-xs" value={authType} onChange={(e) => setAuthType(e.target.value as any)}>
                <option value="none">{sourceType === 'vulnshop' ? 'Use backend synthetic Primary identity' : 'No Primary authentication'}</option>
                <option value="bearer">Bearer Token</option>
                <option value="api_key">API Key Header</option>
              </select>
              {authType !== 'none' && (
                <Input type="password" label="Primary Token / Key" value={authToken} onChange={(e) => setAuthToken(e.target.value)} placeholder="Stored encrypted on server" />
              )}
            </div>

            <div className="rounded-xl border p-4 space-y-3">
              <p className="text-xs font-semibold uppercase tracking-wider text-[var(--app-text-muted)]">Secondary Identity for BOLA / Ownership checks</p>
              <select className="input text-xs" value={secondaryAuthType} onChange={(e) => setSecondaryAuthType(e.target.value as any)}>
                <option value="none">{sourceType === 'vulnshop' ? 'Use backend synthetic Secondary identity' : 'Not configured'}</option>
                <option value="bearer">Bearer Token</option>
                <option value="api_key">API Key Header</option>
              </select>
              {secondaryAuthType !== 'none' && (
                <Input type="password" label="Secondary Token / Key" value={secondaryAuthToken} onChange={(e) => setSecondaryAuthToken(e.target.value)} placeholder="Stored encrypted on server" />
              )}
            </div>
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-[var(--app-text-muted)]">Path / Resource Fixtures (<code>key=value</code> per line, overrides preset defaults)</label>
            <textarea
              className="input font-mono text-xs min-h-20 p-2.5"
              value={fixtureText}
              onChange={(e) => setFixtureText(e.target.value)}
              placeholder={sourceType === 'vulnshop' ? 'user_id=1\norder_id=101\nproduct_id=1' : 'id=1\nuser_id=1'}
            />
          </div>

          <label className="flex items-start gap-2.5 rounded-xl border p-3.5 text-xs cursor-pointer">
            <input type="checkbox" checked={ownedAttestation} onChange={(e) => setOwnedAttestation(e.target.checked)} className="mt-0.5" />
            <span>
              <strong>Target Authorization Attestation:</strong> I confirm I own or have explicit permission to test <code>{baseUrl}</code>, including active security checks.
            </span>
          </label>
        </Card>
      )}

      {/* STAGE 4: TEST STRATEGY */}
      {step === 4 && (
        <Card className="p-6 space-y-5">
          <div className="flex items-center gap-2">
            <Sliders className="w-5 h-5 text-brand-600" />
            <div>
              <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 4 · Test Categories & Generation Strategy</h2>
              <p className="text-xs text-[var(--app-text-muted)]">Category-aware budgeting guarantees later categories are never starved by functional checks.</p>
            </div>
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-[var(--app-text-muted)]">Selected Test Categories</label>
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
              {[
                { id: 'functional', title: 'Functional', desc: 'Happy paths & schemas' },
                { id: 'edge', title: 'Edge Cases', desc: 'Boundaries, unicode, pagination' },
                { id: 'malformed', title: 'Malformed Input', desc: 'Types, path mutations, raw JSON' },
                { id: 'security', title: 'OWASP Security', desc: 'API1–API10 checks (auth required)' },
              ].map((cat) => {
                const selected = categories.includes(cat.id)
                const blocked = cat.id === 'security' && mode === 'online' && !ownedAttestation
                return (
                  <button
                    key={cat.id}
                    type="button"
                    disabled={blocked}
                    onClick={() => toggleCategory(cat.id)}
                    aria-pressed={selected}
                    className={`p-3.5 rounded-xl border-2 text-left transition-colors ${
                      blocked
                        ? 'opacity-50 cursor-not-allowed border-zinc-200 dark:border-zinc-800'
                        : selected
                        ? 'border-brand-600 bg-brand-50/50 dark:bg-brand-950/20'
                        : 'border-zinc-200 dark:border-zinc-800'
                    }`}
                  >
                    <p className="text-sm font-semibold text-[var(--app-text)]">{cat.title}</p>
                    <p className="text-[11px] text-[var(--app-text-muted)] mt-0.5">{blocked ? 'Requires online attestation' : cat.desc}</p>
                  </button>
                )
              })}
            </div>
          </div>

          <div className="space-y-2">
            <label className="text-xs font-medium text-[var(--app-text-muted)]">Testing Approach</label>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
              {[
                { id: 'hybrid' as TestingStrategy, label: 'Hybrid (Recommended)', desc: 'Strict contract assertions where documented + bounded exploratory checks for incomplete schemas.' },
                { id: 'contract' as TestingStrategy, label: 'Contract-Based', desc: 'Generates scenarios exclusively from explicitly documented OpenAPI schemas & error codes.' },
                { id: 'exploratory' as TestingStrategy, label: 'Exploratory', desc: 'Focuses on bounded boundary/malformed probes recorded as Observed rather than pass/fail.' },
              ].map((st) => (
                <button
                  key={st.id}
                  type="button"
                  onClick={() => setTestingStrategy(st.id)}
                  className={`p-3.5 rounded-xl border text-left ${
                    testingStrategy === st.id ? 'border-brand-600 bg-brand-50/50 dark:bg-brand-950/20' : 'border-zinc-200 dark:border-zinc-800'
                  }`}
                >
                  <p className="text-xs font-semibold text-[var(--app-text)]">{st.label}</p>
                  <p className="text-[11px] text-[var(--app-text-muted)] mt-1">{st.desc}</p>
                </button>
              ))}
            </div>
          </div>

          <div className="space-y-2 pt-2 border-t">
            <label className="text-xs font-medium text-[var(--app-text-muted)]">Execution Intensity</label>
            <div className="grid grid-cols-3 gap-2">
              {(['safe', 'standard', 'aggressive'] as const).map((lvl) => (
                <button
                  key={lvl}
                  type="button"
                  onClick={() => setIntensity(lvl)}
                  className={`py-2 text-xs font-medium rounded-lg border capitalize ${
                    intensity === lvl ? 'border-brand-600 bg-brand-50/60 text-brand-700 dark:text-brand-300' : 'border-zinc-200 dark:border-zinc-700 text-[var(--app-text-muted)]'
                  }`}
                >
                  {lvl} ({lvl === 'safe' ? 'Read-only' : lvl === 'standard' ? 'Balanced' : 'Deep'})
                </button>
              ))}
            </div>
          </div>
        </Card>
      )}

      {/* STAGE 5: AI CONFIGURATION */}
      {step === 5 && (
        <Card className="p-6 space-y-5">
          <div className="flex items-center gap-2">
            <Cpu className="w-5 h-5 text-brand-600" />
            <div>
              <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 5 · AI Provider & Fallback Readiness</h2>
              <p className="text-xs text-[var(--app-text-muted)]">Deterministic baseline generation and post-run classification remain operational even if AI providers are offline.</p>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
            <div className="rounded-xl border p-4 space-y-1.5">
              <p className="font-semibold text-[var(--app-text-muted)] uppercase text-[11px]">Active AI Provider</p>
              <p className="text-sm font-semibold text-[var(--app-text)]">
                {aiActive?.enabled ? `${aiActive.provider} · ${aiActive.model || 'default'}` : 'Disabled (Deterministic Only)'}
              </p>
              <div className="flex items-center gap-1.5 pt-1">
                {aiActive?.enabled ? (
                  aiActive.health === 'ok' || aiActive.key_configured ? (
                    <Badge variant="success" size="sm">Configured ({aiActive.inference || 'ready'})</Badge>
                  ) : (
                    <Badge variant="warning" size="sm">Needs key / verify in Settings</Badge>
                  )
                ) : (
                  <Badge variant="gray" size="sm">Zero-cost deterministic mode</Badge>
                )}
              </div>
            </div>

            <div className="rounded-xl border p-4 space-y-1.5">
              <p className="font-semibold text-[var(--app-text-muted)] uppercase text-[11px]">Deterministic Fallback</p>
              <p className="text-sm font-semibold text-emerald-600 flex items-center gap-1.5">
                <CheckCircle className="w-4 h-4" /> Always Ready
              </p>
              <p className="text-[var(--app-text-muted)]">Policy: <code>{aiActive?.failure_policy || 'deterministic'}</code> (preserves all generated baseline cases on AI timeout).</p>
            </div>

            <div className="rounded-xl border p-4 space-y-1.5">
              <p className="font-semibold text-[var(--app-text-muted)] uppercase text-[11px]">RAG Knowledge Retrieval</p>
              <p className="text-sm font-semibold text-[var(--app-text)]">
                {kb?.rag_enabled ? `${kb.effective_retrieval_mode || 'Enabled'} (${kb.corpus?.chunks ?? 0} chunks)` : 'Lexical Fallback / Disabled'}
              </p>
              <p className="text-[var(--app-text-muted)]">Version: <code>{kb?.knowledge_version?.slice(0, 12) || 'bundled'}</code></p>
            </div>
          </div>

          {aiActive?.enabled && !aiActive.key_configured && (
            <div className="rounded-xl border border-amber-300 bg-amber-50 dark:border-amber-900 dark:bg-amber-950/30 p-3.5 text-xs text-amber-900 dark:text-amber-200 flex items-start gap-2.5">
              <WarningCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>AI provider key is not configured for <strong>{aiActive.provider}</strong>. You can continue using Deterministic Baseline + Fallback below or configure credentials in Settings.</span>
            </div>
          )}

          <label className="flex items-center gap-2.5 rounded-xl border p-3.5 text-xs cursor-pointer">
            <input type="checkbox" checked={forceDeterministic} onChange={(e) => setForceDeterministic(e.target.checked)} />
            <span><strong>Run Deterministic-Only Generation:</strong> Skip LLM scenario synthesis for this session and generate immediately from contract + exploratory rules.</span>
          </label>
        </Card>
      )}

      {/* STAGE 6: REVIEW & START */}
      {step === 6 && (
        <Card className="p-6 space-y-5">
          <div>
            <h2 className="text-base font-semibold text-[var(--app-text)]">Stage 6 · Review Configuration & Start</h2>
            <p className="text-xs text-[var(--app-text-muted)]">Human approval gates will pause before generation and again before HTTP execution.</p>
          </div>

          <Input label="Session Name" value={sessionName} onChange={(e) => setSessionName(e.target.value)} />

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 rounded-xl border bg-[var(--app-surface-muted)] p-4 text-xs">
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Target Source:</span><span className="font-semibold uppercase">{sourceType}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Execution Mode:</span><span className="font-semibold uppercase text-brand-600">{mode}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Target Base URL:</span><span className="font-mono truncate">{baseUrl}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Testing Strategy:</span><span className="font-semibold capitalize">{testingStrategy}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Categories:</span><span className="font-semibold">{categories.join(', ')}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">AI Mode:</span><span className="font-semibold">{forceDeterministic ? 'Deterministic Only' : aiActive?.enabled ? `${aiActive.provider} (with fallback)` : 'Deterministic Baseline'}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Identities:</span><span className="font-semibold">{sourceType === 'vulnshop' ? 'Synthetic Primary + Secondary + Admin' : `Primary: ${authType} · Secondary: ${secondaryAuthType}`}</span></div>
            <div className="flex justify-between gap-2"><span className="text-[var(--app-text-muted)]">Attestation:</span><span className="font-semibold">{ownedAttestation ? 'Attested' : 'Not attested'}</span></div>
          </div>

          <Button onClick={handleStartSession} loading={launching} className="w-full py-3 text-base">
            <RocketLaunch className="w-5 h-5" />
            <span>Start Assessment Session</span>
          </Button>
        </Card>
      )}

      <div className="flex items-center justify-between pt-1">
        {step > 1 ? (
          <Button variant="secondary" onClick={() => moveToStep(step - 1)}>
            <ArrowLeft className="w-4 h-4" />
            <span>Previous</span>
          </Button>
        ) : <div />}

        {step < 6 && (
          <Button onClick={() => moveToStep(step + 1)}>
            <span>Next</span>
            <ArrowRight className="w-4 h-4" />
          </Button>
        )}
      </div>
    </div>
  )
}
