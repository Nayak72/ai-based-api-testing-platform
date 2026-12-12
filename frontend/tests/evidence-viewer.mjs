import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { chromium } from 'playwright-core'

test('inspect prepared and planned evidence, visit attempt history, and download a snapshot', async () => {
  const root = resolve('dist')
  const reconnects = []
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname
    if (path === '/api/v1/sessions/session/events') {
      reconnects.push(req.headers['last-event-id'] || null)
      const event = { event_id: 'one', ts: '2026-01-01T10:00:00Z', agent: 'generator', step: 'generate', message: 'Baseline stored', status: 'progress' }
      res.setHeader('Content-Type', 'text/event-stream')
      res.write('retry: 100\nid: one\ndata: ' + JSON.stringify(event) + '\n\n')
      if (reconnects.length > 1) {
        res.write('id: two\ndata: ' + JSON.stringify({ ...event, event_id: 'two', message: 'Validation recorded' }) + '\n\n')
        return
      }
      return res.end()
    }
    const asset = path.startsWith('/assets/') && /^\/assets\/[\w.-]+$/.test(path)
    try {
      const data = await readFile(asset ? root + path : resolve(root, 'index.html'))
      res.setHeader('Content-Type', asset ? path.endsWith('.js') ? 'text/javascript' : 'text/css' : 'text/html')
      res.end(data)
    } catch { res.writeHead(404).end() }
  })
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve))
  let browser
  try {
    browser = await chromium.launch({ executablePath: process.env.CHROME_PATH || '/usr/bin/google-chrome', headless: true })
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', err => errors.push(err.message))
    const base = 'http://127.0.0.1:' + server.address().port
    const body = { body_present: true, body_format: 'json', body_content: false, body_size_bytes: 5 }
    const request = { method: 'POST', url: '/fixture/42', headers: { 'content-type': 'application/json' },
      query_params: {}, body_evidence: body, identity_reference: 'anonymous' }
    const report = { id: 'v2', version: 'v2', format: 'html', generated_at: new Date().toISOString(),
      html_path: 'version.html', file_size_bytes: 500 }
    const snapshot = { summary: { total: 1, passed: 1, failed: 0, skipped: 0, blocked: 0, errors: 0,
      pass_rate: 100, assertion_pass_rate: 100 }, findings: [], finding_summary: { confirmed: 0, inconclusive: 0, suspected: 0 },
      retrieval_activity: [{ stage: 'triage', endpoint_id: 'fixture', status: 'disabled', method: 'section_lookup' }] }
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname
      let json = {}
      if (path.endsWith('/session/events')) return route.continue()
      if (path.endsWith('/sessions/session')) json = { id: 'session', name: 'Evidence fixture', status: 'waiting_approval',
        waiting_reason: 'suite_approval', mode: 'local', intensity: 'safe', created_at: '2026-01-01', stages: {}, categories: ['functional'] }
      if (path.endsWith('/session/ai-calls')) json = { calls: [] }
      if (path.endsWith('/session/suite')) json = { suite_version: 3, cases: [{ id: 'case', title: 'Rejected fixture',
        category: 'functional', endpoint_id: 'items', execution_eligible: false, request: {}, expected: {},
        metadata: {}, validation_errors: ['Required parameter missing'] }] }
      if (path.endsWith('/auth/me')) json = { id: 'owner', full_name: 'Fixture', email: 'fixture@example.test' }
      if (path.endsWith('/results/current')) json = { status: 'passed', endpoint_id: 'fixture', category: 'functional',
        duration_ms: 1, prepared_request: request, planned_request: { ...request, url: undefined, endpoint_template: '/fixture/{{id}}' },
        response: { status_code: 200, duration_ms: 1, body_evidence: body }, dispatch_state: 'response_received',
        dispatch_attempted: true, assertions: [], attempt_history: [{ id: 'earlier', status: 'blocked', created_at: '2026-01-01' }] }
      if (path.endsWith('/results/earlier')) json = { endpoint_id: 'fixture', status: 'blocked', category: 'functional',
        planned_request: { ...request, endpoint_template: '/fixture/{{id}}' }, response: null, assertions: [], error: 'Missing fixture' }
      if (path.endsWith('/reports/runs/run')) json = report
      if (path.endsWith('/v2/download') || path.endsWith('/run/json')) json = snapshot
      return route.fulfill({ json })
    })
    await page.goto(base + '/runs/run/results/current')
    await page.getByText('POST /fixture/42').waitFor()
    await page.getByLabel('Show planned request').check()
    await page.getByText('POST /fixture/{{id}}').waitFor()
    await page.getByRole('button', { name: 'Body', exact: true }).first().click()
    await page.getByText('false', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Attempt history' }).click()
    await page.getByRole('link', { name: /2026-01-01/ }).click()
    await page.getByRole('button', { name: 'Overview', exact: true }).last().click()
    await page.getByText('Missing fixture').waitFor()
    await page.goto(base + '/reports/run')
    // V2.2 labels the recorded method; a disabled activity is shown as no retrieval.
    await page.getByText('triage · fixture · No retrieval · disabled').waitFor()
    const download = page.waitForEvent('download')
    await page.getByRole('button', { name: 'Download JSON' }).click()
    assert.equal((await download).suggestedFilename(), 'report_v2.json')
    await page.goto(base + '/sessions/session')
    await page.getByText('Required parameter missing').waitFor()
    await page.getByText('Validation recorded', { exact: true }).waitFor()
    assert.equal(await page.getByText('Baseline stored', { exact: true }).count(), 1)
    assert.ok(reconnects.includes('one'))
    assert.deepEqual(errors, [])
  } finally {
    await browser?.close()
    server.closeAllConnections()
    await new Promise(resolve => server.close(resolve))
  }
})
