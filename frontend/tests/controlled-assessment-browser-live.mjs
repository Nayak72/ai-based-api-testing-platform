// Opt-in only: use a disposable database and controlled loopback target.
import { strict as assert } from 'node:assert'
import { randomUUID } from 'node:crypto'
import { test } from 'node:test'
import { chromium } from 'playwright-core'

test('controlled assessment review, result and report', { skip: process.env.COE_BROWSER_ACCEPTANCE !== '1', timeout: 240000 }, async () => {
  const base = process.env.COE_TEST_FRONTEND_URL, api = process.env.COE_TEST_API_URL, target = process.env.COE_TEST_TARGET_URL
  for (const value of [base, api, target]) {
    assert.ok(value, 'Set frontend, API and controlled target URLs')
    const url = new URL(value)
    assert.ok(url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname) && !url.username && !url.password && !url.search && !url.hash, 'Only loopback URLs are allowed')
  }
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage(), errors = []
    page.on('pageerror', error => errors.push(error.message))
    const req = async (path, body) => {
      const res = await page.evaluate(async ({ url, body }) => { const response = await fetch(url, { credentials: 'include', ...(body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}) }); return { status: response.status, data: await response.json() } }, { url: `${api}${path}`, body })
      assert.ok(res.status >= 200 && res.status < 300, `${path}: HTTP ${res.status}`)
      return res.data
    }
    const calls = async () => (await (await fetch(`${target}/__acceptance/calls`)).json()).target_calls
    const before = await calls()
    await page.goto(`${base}/register`)
    await page.getByLabel('Full Name').fill('Acceptance Fixture')
    await page.getByLabel('Email').fill(`test-${randomUUID()}@example.com`)
    await page.getByLabel('Password').fill(`A-${randomUUID()}-b1`)
    await page.getByRole('button', { name: 'Create account' }).click()
    await page.waitForURL(url => !url.pathname.startsWith('/register'), { timeout: 30000 })
    await page.goto(`${base}/specs/upload`)
    await page.locator('#file-upload').setInputFiles(process.env.COE_TEST_SPEC_PATH)
    await page.locator('select').nth(1).selectOption('json')
    await page.getByRole('button', { name: 'Upload & Parse' }).click()
    await page.waitForURL(/\/specs\/[a-f0-9]{24}$/, { timeout: 60000 })
    const spec_id = page.url().split('/').pop()
    const created = await req('/sessions', { spec_id, name: 'Controlled assessment', mode: 'local', base_url: target, categories: ['functional'], intensity: 'safe', max_total_requests: 5 })
    const id = created.session_id
    const waitSession = async predicate => { for (let n = 0; n < 180; n++) { const s = await req(`/sessions/${id}`); if (predicate(s)) return s; await page.waitForTimeout(1000) } throw new Error('Session timed out') }
    await waitSession(s => s.waiting_reason === 'plan_approval')
    assert.equal(await calls(), before)
    await page.goto(`${base}/sessions/${id}`)
    const planButton = page.getByRole('button', { name: 'Approve plan & generate' })
    await planButton.waitFor({ timeout: 30000 })
    await planButton.click()
    let state = await waitSession(s => ['suite_approval', 'generation_partial'].includes(s.waiting_reason))
    if (state.waiting_reason === 'generation_partial') { await page.getByRole('button', { name: 'Continue with partial' }).click(); state = await waitSession(s => s.waiting_reason === 'suite_approval') }
    const suite = await req(`/sessions/${id}/suite`)
    const selected = suite.cases.find(c => c.execution_eligible && c.request.method === 'GET' && c.request.path === '/items' && c.metadata?.scenario_intent === 'positive.documented_success')
    assert.ok(selected)
    await page.getByText('Review generated tests').waitFor({ timeout: 30000 })
    for (const c of suite.cases.filter(c => c.execution_eligible)) {
      const checkbox = page.getByLabel(c.title, { exact: false }).first()
      if (c.id === selected.id) await checkbox.check(); else await checkbox.uncheck()
    }
    assert.equal(await calls(), before)
    await page.getByRole('button', { name: 'Approve 1 selected tests' }).click()
    state = await waitSession(s => ['completed', 'completed_with_errors', 'failed'].includes(s.status))
    assert.ok(['completed', 'completed_with_errors'].includes(state.status), `session ${state.status}`)
    const results = await req(`/runs/${state.run_id}/results`)
    assert.equal(results.total, 1)
    assert.equal(results.results[0].status, 'failed')
    assert.equal(results.results[0].dispatch_state, 'response_received')
    const detail = await req(`/runs/${state.run_id}/results/${results.results[0].id}`)
    assert.ok(detail.analysis.related_findings.length)
    await page.goto(`${base}/runs/${state.run_id}/results/${results.results[0].id}`)
    await page.getByText('Evidence assessment', { exact: true }).waitFor({ timeout: 30000 })
    await page.getByText(detail.analysis.related_findings[0].title, { exact: true }).first().waitFor()
    await page.goto(`${base}/reports/${state.run_id}`)
    await page.getByRole('heading', { name: 'Test Report' }).waitFor()
    const report = await req(`/reports/runs/${state.run_id}/json`)
    assert.ok(report.findings.length)
    await page.reload()
    await page.getByRole('heading', { name: 'Test Report' }).waitFor()
    assert.equal(await calls(), before + 1)
    assert.deepEqual(errors, [])
    console.log(`Controlled browser flow passed: ${suite.cases.length} cases reviewed, one target request, failed contract assertion with related finding, report rendered; session ${state.status}`)
  } finally { await browser.close() }
})
