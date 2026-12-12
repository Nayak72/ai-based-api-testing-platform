import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { chromium } from 'playwright-core'

test('V3.0 complete E2E workflow, theme/responsive checks, and measured browser stability', async () => {
  const root = resolve('dist')
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname
    if (path.startsWith('/api/v1/sessions/') && path.endsWith('/events')) {
      res.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
      res.write('id: ev1\ndata: ' + JSON.stringify({ event_id: 'ev1', ts: new Date().toISOString(), agent: 'generator', step: 'generate', status: 'progress', message: 'Hybrid baseline stored' }) + '\n\n')
      return res.end()
    }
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
  const base = `http://127.0.0.1:${server.address().port}`

  let browser
  try {
    browser = await chromium.launch({
      executablePath: process.env.CHROME_PATH || '/usr/bin/google-chrome',
      headless: true,
    })
    const context = await browser.newContext({ viewport: { width: 1280, height: 800 } })
    const page = await context.newPage()
    const consoleErrors = []
    const pageErrors = []
    page.on('console', (msg) => {
      if (msg.type() === 'error') consoleErrors.push(msg.text())
    })
    page.on('pageerror', (err) => pageErrors.push(err.message))

    let createdSessionPayload = null
    let sessionWaitingReason = 'generation_partial'
    let analysisPolls = 0
    let runPolls = 0
    let analysisTriggered = false
    let findingStatus = 'inconclusive'

    await page.route('**/api/v1/**', (route) => {
      const url = new URL(route.request().url())
      const path = url.pathname
      const method = route.request().method()
      if (path.endsWith('/events')) return route.continue()

      if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: 'u1', email: 'mentor@demo.test', full_name: 'Mentor Demo' } })
      if (path.endsWith('/specs') && method === 'GET') return route.fulfill({ json: { specs: [], total: 0, page: 1, page_size: 100 } })
      if (path.endsWith('/catalog')) {
        return route.fulfill({
          json: {
            entries: [
              { id: 'vulnshop', version: '2.0.0', spec_hash: 'sha256:v2demo', demo_preset: 'vulnshop', name: 'VulnShop V2 (OWASP Lab)', base_url: 'http://127.0.0.1:8001' },
              { id: 'jsonplaceholder', version: '1.1.0', name: 'JSONPlaceholder', base_url: 'https://jsonplaceholder.typicode.com' },
            ],
          },
        })
      }
      if (path.endsWith('/providers/active')) {
        return route.fulfill({ json: { enabled: true, provider: 'nim', model: 'meta/llama-3.1', inference: 'cloud', key_configured: true, fallback_enabled: false, fallback_provider: null, timeout: 60, failure_policy: 'deterministic', health: 'ok', last_success: null } })
      }
      if (path.endsWith('/kb/status')) {
        return route.fulfill({ json: { rag_enabled: true, effective_retrieval_mode: 'hybrid', knowledge_version: 'kv3', corpus: { documents: 10, chunks: 120 }, owasp_count: 10, http_kb_count: 5, spec_chunks_count: 0, total: 15 } })
      }
      if (path.endsWith('/catalog/vulnshop/import') && method === 'POST') {
        return route.fulfill({ status: 200, json: { spec_id: 'spec-v2', name: 'VulnShop V2', base_url: 'http://127.0.0.1:8001', catalog_version: '2.0.0', reused: false } })
      }
      if (path.endsWith('/sessions') && method === 'POST') {
        createdSessionPayload = JSON.parse(route.request().postData() || '{}')
        return route.fulfill({ status: 201, json: { session_id: 'sess-v3', id: 'sess-v3', status: 'running' } })
      }
      if (path.endsWith('/sessions/sess-v3')) {
        return route.fulfill({
          json: {
            id: 'sess-v3',
            spec_id: 'spec-v2',
            user_id: 'u1',
            name: 'VulnShop V2 OWASP Assessment',
            status: 'waiting_approval',
            waiting_human: true,
            waiting_reason: sessionWaitingReason,
            mode: 'local',
            testing_strategy: 'hybrid',
            base_url: 'http://127.0.0.1:8001',
            plan_version: 1,
            suite_version: 2,
            identity_readiness: { primary: true, secondary: true, admin: true, anonymous: true },
            fixture_readiness: { configured_names: ['user_id', 'order_id'], count: 2 },
            stages: { ingest: { status: 'completed' }, plan: { status: 'completed' }, generate: { status: 'waiting' }, execute: { status: 'pending' }, triage: { status: 'pending' }, report: { status: 'pending' } },
            categories: ['functional', 'edge', 'malformed', 'security'],
            intensity: 'standard',
            agentic: true,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
        })
      }
      if (path.endsWith('/sessions/sess-v3/ai-calls')) return route.fulfill({ json: { calls: [], total: 0, usage: {} } })
      if (path.endsWith('/sessions/sess-v3/suite')) {
        return route.fulfill({
          json: {
            suite_version: 2,
            cases: [
              { id: 'c1', title: 'GET users valid', category: 'functional', endpoint_id: 'get_users', execution_eligible: true, validation_errors: [], request: { method: 'GET', path: '/users/1' }, expected: { status_code: 200 }, metadata: { generated_by: 'deterministic', testing_approach: 'contract', coverage_check_ids: ['functional.documented_success'], required_fixtures: [] } },
              { id: 'c2', title: 'Malformed JSON body', category: 'malformed', endpoint_id: 'patch_users', execution_eligible: true, validation_errors: [], request: { method: 'PATCH', path: '/users/1', raw_body: '{bad' }, expected: { status_code: 400 }, metadata: { generated_by: 'deterministic', testing_approach: 'exploratory', coverage_check_ids: ['malformed.malformed_json'] } },
              { id: 'c3', title: 'BOLA cross-identity check', category: 'security', endpoint_id: 'get_users', execution_eligible: true, validation_errors: [], request: { method: 'GET', path: '/users/1' }, expected: { status_code: 403 }, metadata: { generated_by: 'nim', testing_approach: 'contract', coverage_check_ids: ['security.object_level_authorization'] } },
            ],
            coverage: {
              complete: true,
              summary: { evaluated_checks: 3, applicable_checks: 3, executable_checks: 3, blocked_checks: 0 },
              entries: [
                { check_id: 'functional.documented_success', endpoint_id: 'get_users', category: 'functional', applicability_status: 'applicable', prerequisite_status: 'satisfied', validated_case_ids: ['c1'] },
                { check_id: 'malformed.malformed_json', endpoint_id: 'patch_users', category: 'malformed', applicability_status: 'applicable', prerequisite_status: 'satisfied', validated_case_ids: ['c2'] },
                { check_id: 'security.object_level_authorization', endpoint_id: 'get_users', category: 'security', applicability_status: 'applicable', prerequisite_status: 'satisfied', validated_case_ids: ['c3'] },
              ],
            },
          },
        })
      }
      if (path.endsWith('/sessions/sess-v3/retry-generation') && method === 'POST') {
        sessionWaitingReason = 'suite_approval'
        return route.fulfill({ json: { status: 'retrying', mode: 'failed_categories' } })
      }
      if (path.endsWith('/sessions/sess-v3/approve-suite') && method === 'POST') {
        return route.fulfill({ json: { status: 'approved', count: 3 } })
      }
      if (path === '/api/v1/runs/run-v3') {
        runPolls++
        const st = analysisTriggered ? (runPolls >= 2 ? 'completed' : 'running') : null
        return route.fulfill({
          json: {
            id: 'run-v3', spec_id: 'spec-v2', user_id: 'u1', name: 'VulnShop V2 Run', trigger: 'agentic',
            status: 'completed',
            config: { concurrency: 2, timeout_seconds: 30, retry_failed: 0, categories: ['functional', 'edge', 'malformed', 'security'], base_url_override: 'http://127.0.0.1:8001', auth_override: null },
            summary: { total: 3, passed: 1, failed: 1, observed: 1, errors: 0, skipped: 0, blocked: 0, duration_seconds: 1.2 },
            result_integrity: { status: 'valid', selected_count: 3, executed_count: 3, persisted_count: 3, summary_count: 3 },
            owasp_coverage: [],
            started_at: new Date().toISOString(), completed_at: new Date().toISOString(), created_at: new Date().toISOString(),
            analysis_status: st, evidence_review_status: analysisTriggered ? 'completed' : null, ai_analysis_status: st, analysis_revision: 'rev-v3',
          },
        })
      }
      if (path.endsWith('/runs/run-v3/analyze') && method === 'POST') {
        analysisTriggered = true
        return route.fulfill({ status: 202, json: { status: 'pending', run_id: 'run-v3', analysis_revision: 'rev-v3' } })
      }
      if (path.endsWith('/runs/run-v3/results')) {
        return route.fulfill({ json: { results: [{ id: 'res-1', run_id: 'run-v3', test_case_id: 'c3', endpoint_id: 'get_users', category: 'security', status: 'failed', duration_ms: 14.2, assertions: [], created_at: new Date().toISOString() }], total: 1, page: 1, page_size: 50 } })
      }
      if (path.endsWith('/runs/run-v3/findings')) {
        return route.fulfill({
          json: {
            run_id: 'run-v3',
            total: 1,
            findings: [{ finding_id: 'f-bola-1', endpoint_id: 'get_users', category: 'security', classification: 'security', interpretation: 'review_required', confirmation_status: findingStatus, title: 'BOLA cross-identity access candidate', observed_mismatch: 'status:200', evidence_result_ids: ['res-1'], ai_explanation: { plain_language: 'Secondary identity accessed primary resource without 403.', model: 'meta/llama-3.1' } }],
          },
        })
      }
      if (path.endsWith('/runs/run-v3/findings/f-bola-1/review') && method === 'POST') {
        findingStatus = 'confirmed'
        return route.fulfill({ json: { finding_id: 'f-bola-1', confirmation_status: 'confirmed' } })
      }
      if (path.endsWith('/runs/run-v3/analysis')) {
        analysisPolls++
        return route.fulfill({
          json: {
            run_id: 'run-v3', user_id: 'u1', analysis_revision: 'rev-v3',
            analysis_status: runPolls >= 2 ? 'completed' : 'running',
            evidence_review_status: 'completed',
            ai_analysis_status: runPolls >= 2 ? 'completed' : 'running',
            analysis_source: 'ai',
            provider: 'nim',
            model: 'meta/llama-3.1',
            generated_at: new Date().toISOString(),
            evidence_references: ['f-bola-1'],
            knowledge_references: [],
            limitations: ['Evaluated against local isolated VulnShop preset.'],
            deterministic_summary: {
              metrics: { total_generated: 3, total_validated: 3, total_executed: 3, passed: 1, failed: 1, observed: 1, security_observations: 1, reviewed_findings: findingStatus === 'confirmed' ? 1 : 0 },
              by_category: {
                functional: { generated: 1, executed: 1, passed: 1, failed: 0, observed: 0 },
                edge: { generated: 0, executed: 0, passed: 0, failed: 0, observed: 0 },
                malformed: { generated: 1, executed: 1, passed: 0, failed: 0, observed: 1 },
                security: { generated: 1, executed: 1, passed: 0, failed: 1, observed: 0 },
              },
              owasp_matrix: [
                { owasp_category: 'API1:2023', name: 'Broken Object Level Authorization', applicable: true, generated: 1, executed: 1, blocked: 0, candidate_findings: findingStatus === 'confirmed' ? 0 : 1, confirmed_findings: findingStatus === 'confirmed' ? 1 : 0, dismissed_findings: 0, no_issue_observed: false, simulated: false, status: findingStatus === 'confirmed' ? 'confirmed' : 'candidate_finding' },
                { owasp_category: 'API7:2023', name: 'Server Side Request Forgery', applicable: true, generated: 1, executed: 1, blocked: 0, candidate_findings: 1, confirmed_findings: 0, dismissed_findings: 0, no_issue_observed: false, simulated: true, status: 'candidate_finding' },
              ],
              performance: { measured_responses: 3, avg_ms: 14.2, p95_ms: 14.2, max_ms: 14.2 },
              limitations: ['API7 tested via isolated simulation.'],
            },
            structured_ai_analysis: {
              executive_summary: 'Cross-identity BOLA observation detected on /users/{user_id}; exploratory malformed JSON probe observed safely.',
              overall_interpretation: 'Primary functional flows pass; API1 requires owner enforcement.',
              key_observations: ['Secondary identity received HTTP 200 on primary user resource.'],
              functional_analysis: { outcome_interpretation: 'Baseline GET passed.', important_observations: [], missing_coverage: [], recommended_additional_tests: [] },
              edge_analysis: { outcome_interpretation: 'Not executed in compact fixture.', important_observations: [], missing_coverage: ['Edge checks pending'], recommended_additional_tests: [] },
              malformed_analysis: { outcome_interpretation: 'Exploratory malformed JSON payload observed without 500 error.', important_observations: [], missing_coverage: [], recommended_additional_tests: [] },
              security_analysis: { outcome_interpretation: 'API1 candidate detected with HTTP 200.', important_observations: [], missing_coverage: [], recommended_additional_tests: [] },
              authentication_authorization_analysis: 'Owner check absent on /users.',
              security_findings_summary: '1 candidate on API1.',
              performance_observations: 'Average 14.2ms.',
              root_cause_hypotheses: [{ title: 'Missing ownership predicate', hypothesis: 'Handler does not compare auth_user_id with path parameter user_id.', is_hypothesis: true, affected_endpoints: ['get_users'], supporting_evidence_ids: ['f-bola-1'] }],
              remediation_recommendations: [{ priority: 'critical', action: 'Enforce object ownership verification before serialization', affected_endpoints: ['get_users'], rationale: 'Prevents API1 BOLA', implementation_guidance: 'Compare caller identity or admin role.', expected_improvement: '403 on unauthorized read', verification_suggestion: 'Re-run secondary identity probe', supporting_evidence_ids: ['f-bola-1'] }],
              coverage_limitations: [],
              recommended_followup_tests: [],
              supporting_evidence_references: ['f-bola-1'],
              supporting_knowledge_references: [],
              rejected_reference_ids: [],
            },
          },
        })
      }
      if (path.endsWith('/reports/runs/run-v3')) {
        return route.fulfill({
          json: {
            id: 'rep-1', run_id: 'run-v3', user_id: 'u1', format: 'both', version: 'v3',
            analysis_revision: 'rev-0', outdated: true, outdated_reason: 'Newer analysis rev-v3 available.',
            html_path: 'r.html', pdf_path: 'r.pdf', generated_at: new Date().toISOString(), file_size_bytes: 2048,
            formats_available: ['html', 'pdf', 'json', 'csv'],
          },
        })
      }
      if (path.endsWith('/reports/rep-1/download')) {
        if (url.searchParams.get('format') === 'json') {
          return route.fulfill({ json: { summary: { total: 3, passed: 1, failed: 1, errors: 0, skipped: 0, blocked: 0 }, findings: [], finding_summary: { confirmed: 1, suspected: 0, inconclusive: 0, dismissed: 0 }, retrieval_activity: [] } })
        }
        return route.fulfill({ status: 200, contentType: 'text/csv', body: 'record_type,id,endpoint_id\ntest_result,res-1,get_users\n' })
      }
      if (path.endsWith('/reports/runs/run-v3/json')) {
        return route.fulfill({ json: { summary: { total: 3, passed: 1, failed: 1, errors: 0, skipped: 0, blocked: 0 }, findings: [], finding_summary: { confirmed: 1, suspected: 0, inconclusive: 0, dismissed: 0 }, retrieval_activity: [] } })
      }
      return route.fulfill({ json: {} })
    })

    // 1. 6-Stage New Session Wizard -> VulnShop Preset
    const t0 = Date.now()
    await page.goto(`${base}/sessions/new`)
    await page.getByText('VulnShop V2 OWASP Lab').waitFor()
    const loadMs = Date.now() - t0
    for (let s = 1; s <= 5; s++) {
      await page.getByRole('button', { name: 'Next' }).click()
    }
    await page.getByRole('button', { name: 'Start Assessment Session' }).click()
    await page.waitForURL('**/sessions/sess-v3')
    assert.equal(createdSessionPayload.demo_preset, 'vulnshop')
    assert.equal(createdSessionPayload.testing_strategy, 'hybrid')

    // 2. SessionDetail Category Matrix + Partial Recovery + Suite Review + Refresh
    await page.getByText('Category-Level Generation Matrix').waitFor()
    await page.getByRole('button', { name: /Retry Failed Categories/ }).click()
    await page.getByText('Review & Approve Generated Suite').waitFor()
    await page.reload()
    await page.getByText('BOLA cross-identity check').waitFor()
    await page.getByRole('button', { name: /Approve & Execute/ }).click()

    // 3. RunDetail 6-tab Workspace + Analyze + Polling Stability + Confirm Finding
    await page.goto(`${base}/runs/run-v3`)
    await page.getByRole('tab', { name: 'Overview' }).waitFor()
    await page.getByRole('button', { name: 'Analyze' }).click()
    await page.getByRole('tab', { name: /AI Analysis/, selected: true }).waitFor()
    await page.getByText(/Cross-identity BOLA observation detected/).waitFor()

    // Confirm no tab reset / scroll jump over 2.5s polling transition
    await page.evaluate(() => window.scrollTo(0, 180))
    const scrollBefore = await page.evaluate(() => window.scrollY)
    await page.waitForTimeout(2400)
    const scrollAfter = await page.evaluate(() => window.scrollY)
    assert.ok(Math.abs(scrollAfter - scrollBefore) <= 2, 'Scroll position jumped during polling')
    assert.equal(await page.getByRole('tab', { name: /AI Analysis/ }).getAttribute('aria-selected'), 'true')
    assert.ok(analysisPolls <= 4, `Excessive duplicate polling detected: ${analysisPolls}`)

    await page.getByRole('button', { name: 'Confirm' }).first().click()
    await page.getByText('Finding marked as confirmed').waitFor()

    // Check OWASP tab & simulated marker
    await page.getByRole('tab', { name: 'OWASP Coverage' }).click()
    await page.getByText('API7:2023').waitFor()

    // 4. ReportView Outdated Detection + CSV Download
    await page.goto(`${base}/reports/run-v3`)
    await page.getByText('Report Outdated Relative to Latest Analysis').waitFor()
    const csvDownload = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Download CSV' }).click()
    assert.equal((await csvDownload).suggestedFilename(), 'assessment_run-v3.csv')

    // 5. Dark Mode + Mobile Responsive check (zero horizontal overflow)
    await page.evaluate(() => document.documentElement.classList.add('dark'))
    await page.setViewportSize({ width: 390, height: 844 })
    await page.goto(`${base}/runs/run-v3`)
    await page.getByRole('tab', { name: 'AI Analysis' }).waitFor()
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 4)
    assert.equal(overflow, false, 'Horizontal page overflow detected on mobile viewport')

    console.log(JSON.stringify({ loadMs, runPolls, analysisPolls, consoleErrors: consoleErrors.length, pageErrors: pageErrors.length }))
    assert.deepEqual(consoleErrors, [])
    assert.deepEqual(pageErrors, [])
  } finally {
    await browser?.close()
    server.closeAllConnections()
    await new Promise((r) => server.close(r))
  }
})
