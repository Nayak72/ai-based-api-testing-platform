import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { existsSync } from 'node:fs'
import { resolve } from 'node:path'
import { chromium } from 'playwright-core'

function launchOptions() {
  const path = ['/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium'].find((p) => existsSync(p))
  return path ? { executablePath: path, headless: true } : { channel: 'chrome', headless: true }
}

test('V2.3.2 frontend behavioral verification: structured analysis, polling, KB readiness, and report availability', async () => {
  const root = resolve('dist')
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname
    const asset = path.startsWith('/assets/') && /^\/assets\/[\w.-]+$/.test(path)
    try {
      const data = await readFile(asset ? root + path : resolve(root, 'index.html'))
      res.setHeader('Content-Type', asset ? (path.endsWith('.js') ? 'text/javascript' : 'text/css') : 'text/html')
      res.end(data)
    } catch {
      res.writeHead(404).end()
    }
  })
  await new Promise((r) => server.listen(0, '127.0.0.1', r))
  let browser
  try {
    browser = await chromium.launch(launchOptions())
    const context = await browser.newContext()
    await context.addInitScript(() => {
      localStorage.setItem('access_token', 'test-token')
      localStorage.setItem('refresh_token', 'test-refresh')
    })
    const page = await context.newPage()
    const errors = []
    page.on('pageerror', (err) => errors.push(err.message))

    let analysisPollCount = 0
    await page.route('**/api/v1/**', (route) => {
      const url = new URL(route.request().url())
      const path = url.pathname
      let json = {}
      if (path.endsWith('/auth/me')) {
        json = { id: 'u1', email: 'qa@example.test', full_name: 'QA User', is_active: true, is_superuser: false, created_at: '2026-01-01T00:00:00Z', last_login: null }
      } else if (path.endsWith('/runs/run1/analyze')) {
        analysisPollCount = 0
        return route.fulfill({ status: 202, contentType: 'application/json', body: JSON.stringify({ message: 'Analysis queued', run_id: 'run1', status: 'pending', analysis_revision: 'rev-2' }) })
      } else if (path.endsWith('/runs/run1/results/res1')) {
        analysisPollCount += 1
        const runSt = analysisPollCount === 1 ? 'pending' : analysisPollCount === 2 ? 'running' : 'budget_exhausted'
        json = {
          id: 'res1', run_id: 'run1', test_case_id: 'tc1', endpoint_id: 'GET:/orders', category: 'functional', status: 'failed',
          dispatch_state: 'response_received', dispatch_attempted: true, evidence_version: 2, attempt_id: 'att1', duration_ms: 42.5,
          planned_request: { method: 'GET', endpoint_template: '/orders', headers: {}, query_params: {}, body_evidence: { body_present: false, body_format: 'none', body_content: null, body_size_bytes: 0, body_truncated: false, body_redacted: false, body_unavailable_reason: null }, identity_reference: 'user' },
          prepared_request: { method: 'GET', url: 'http://localhost:9000/orders', headers: {}, query_params: {}, body_evidence: { body_present: false, body_format: 'none', body_content: null, body_size_bytes: 0, body_truncated: false, body_redacted: false, body_unavailable_reason: null }, identity_reference: 'user' },
          request_sent: null,
          response: { status_code: 500, headers: {}, body: { error: 'boom' }, body_truncated: false, body_hash: 'abc', duration_ms: 42.5 },
          assertions: [{ assertion: { type: 'status_code', path: '$.status', operator: 'equals', value: 200 }, result: false, outcome: 'failed', expected: 200, actual: 500, message: 'Expected 200' }],
          error: null, llm_analysis: null, retried: false, attempt: 1, created_at: '2026-01-01T00:00:00Z',
          analysis: {
            status: 'completed',
            deterministic_assessment_status: 'completed',
            result_ai_analysis_status: 'completed',
            related_finding_analysis_status: 'completed',
            run_analysis_status: runSt,
            analysis_revision: 'rev-2',
            deterministic_summary: '1 assertion(s) failed.',
            interpretation: 'confirmed_contract_violation',
            assertion_summary: { total: 1, passed: 0, failed: 1, not_evaluable: 0, invalid_definition: 0 },
            related_findings: [{
              finding_id: 'f1', title: 'Server error on GET /orders', finding_type: 'contract', confirmation_status: 'confirmed', severity: 'high',
              description: 'Returned 500 instead of 200.', ai_explanation_status: 'completed',
              ai_explanation: {
                plain_language: 'UNIQUE_PLAIN_EXPLANATION_TEXT',
                technical_interpretation: 'Handler threw unhandled exception.',
                root_cause_hypotheses: ['Null dereference'],
                remediation: ['Add null guard'],
                limitations: ['Does not verify auth'],
                manual_review: 'Check server logs',
                provider: 'openrouter', model: 'nemotron', generated_at: '2026-12-10T10:00:00Z',
              },
            }],
            ai_explanations: [{ plain_language: 'UNIQUE_PLAIN_EXPLANATION_TEXT' }],
            knowledge_references: [{ id: 'kb-1', collection: 'http_kb', text: 'HTTP 500 indicates server failure.' }],
            limitations: ['Test outcome does not establish complete security.'],
            generated_at: '2026-12-10T10:00:00Z',
          },
        }
      } else if (path.endsWith('/kb/status')) {
        json = {
          rag_enabled: true, embedding_provider: 'sentence_transformers', embedding_model: 'all-MiniLM-L6-v2',
          configured_retrieval_mode: 'hybrid', effective_retrieval_mode: 'lexical_only',
          overall_retrieval_readiness: 'model_not_initialized', embedding_model_lifecycle: 'not_initialized',
          vector_store_availability: 'available', vector_index_freshness: 'stale', lexical_index_availability: 'available',
          corpus_content_version: 'corpus-123', chunking_configuration_version: 'section-v1:size=450:overlap=60:min=40',
          embedding_configuration_version: 'SentenceTransformerEmbedder:all-MiniLM-L6-v2:l2norm:cosine:v1',
          vector_index_version: 'vidx-456', knowledge_version: 'kb-123', indexed_knowledge_version: 'kb-old', index_current: false,
          lexical_fallback_enabled: true, owasp_count: 20, http_kb_count: 19, spec_chunks_count: 0, total: 39,
          corpus: { documents: 13, chunks: 39, collections: { owasp_kb: 9, http_kb: 4 } },
          actionable_warnings: ['Embedding model is not initialized yet; run Reindex KB to initialize.'],
          collections: { owasp_kb: 20, http_kb: 19, spec_chunks: 0 },
        }
      } else if (path.endsWith('/reports/rep1/download')) {
        return route.fulfill({ status: 409, contentType: 'application/json', body: JSON.stringify({ detail: 'This report predates current fixture privacy checks.' }) })
      } else if (path.endsWith('/reports/runs/run1')) {
        json = {
          id: 'rep1', run_id: 'run1', user_id: 'u1', format: 'both', version: 'v1',
          fixture_privacy_version: 1, privacy_compatible: false, regeneration_eligible: true,
          regeneration_reason: null,
          format_availability: {
            html: { available: false, status: 'regeneration_required', reason: 'Regenerate to obtain a protected copy.' },
            pdf: { available: false, status: 'generation_failed', reason: 'WeasyPrintUnavailable' },
            json: { available: false, status: 'regeneration_required', reason: 'Regenerate to obtain a protected copy.' },
          },
          html_path: 'old.html', pdf_path: null, generated_at: '2026-01-01T00:00:00Z', file_size_bytes: 1024,
        }
      }
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(json) })
    })

    const base = 'http://127.0.0.1:' + server.address().port

    // 1. RunResultDetail structured UI, no duplicate explanation, optional JSON toggle, and reload persistence.
    await page.goto(`${base}/runs/run1/results/res1`)
    await page.waitForSelector('text=1. Deterministic assessment')
    const bodyText = await page.locator('body').innerText()
    assert.equal(bodyText.split('UNIQUE_PLAIN_EXPLANATION_TEXT').length - 1, 1, 'Explanation must render exactly once')
    assert.ok(/5\. plain-language ai explanation/i.test(bodyText))
    assert.ok(/11\. knowledge references/i.test(bodyText))
    assert.ok(!bodyText.includes('"result_ai_analysis_status"'), 'Raw JSON must be hidden by default')
    await page.click('text=Show technical JSON')
    await page.waitForSelector('text=Technical JSON')
    await page.reload()
    await page.waitForSelector('text=1. Deterministic assessment')

    // 2. KnowledgeBase multi-dimensional readiness display.
    await page.goto(`${base}/knowledge-base`)
    await page.waitForSelector('text=model not initialized')
    const kbText = await page.locator('body').innerText()
    assert.ok(kbText.includes('configured mode: hybrid'))
    assert.ok(kbText.includes('effective mode: lexical_only'))
    assert.ok(kbText.includes('corpus-123'))

    // 3. ReportView format-specific availability and legacy regeneration notice.
    await page.goto(`${base}/reports/run1`)
    await page.waitForSelector('text=Historical report requires regeneration')
    const repText = await page.locator('body').innerText()
    assert.ok(/html: regeneration required/i.test(repText))
    assert.ok(/pdf: generation failed/i.test(repText))

    assert.deepEqual(errors, [], `Unexpected page errors: ${errors.join('; ')}`)
  } finally {
    if (browser) await browser.close()
    server.close()
  }
})
