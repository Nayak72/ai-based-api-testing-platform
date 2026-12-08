// Opt-in only: point this at an application whose MongoDB is a disposable test database.
// It creates an account and imports the controlled ContractShop specification.
import { strict as assert } from 'node:assert'
import { randomUUID } from 'node:crypto'
import { resolve } from 'node:path'
import { test } from 'node:test'
import { chromium } from 'playwright-core'

test('standalone generation is displayed and remains visible after refresh', {
  skip: process.env.COE_BROWSER_ACCEPTANCE !== '1', timeout: 240000,
}, async () => {
  const base = process.env.COE_TEST_FRONTEND_URL
  const api = process.env.COE_TEST_API_URL
  assert.ok(base && api, 'Set COE_TEST_FRONTEND_URL and COE_TEST_API_URL for an isolated application')
  for (const value of [base, api]) {
    const url = new URL(value)
    assert.ok(url.protocol === 'http:' && ['127.0.0.1', 'localhost'].includes(url.hostname),
      'This test only permits loopback application URLs')
  }
  const browser = await chromium.launch({ channel: 'chrome', headless: true })
  try {
    const page = await browser.newPage()
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.goto(`${base}/register`)
    await page.getByLabel('Full Name').fill('Acceptance Fixture')
    await page.getByLabel('Email').fill(`test-${randomUUID()}@example.com`)
    await page.getByLabel('Password').fill(`A-${randomUUID()}-b1`)
    await page.getByRole('button', { name: 'Create account' }).click()
    await page.waitForURL(url => !url.pathname.startsWith('/register'), { timeout: 30000 })
    await page.goto(`${base}/specs/upload`)
    await page.locator('#file-upload').setInputFiles(resolve('../backend/eval/fixtures/contractshop.json'))
    await page.locator('select').nth(1).selectOption('json')
    await page.getByRole('button', { name: 'Upload & Parse' }).click()
    await page.waitForURL(/\/specs\/[a-f0-9]{24}$/, { timeout: 60000 })
    const specId = page.url().split('/').pop()
    await page.getByRole('link', { name: 'Test Cases & Generation' }).click()
    await page.getByRole('button', { name: 'Generate Tests' }).click()
    for (const name of ['Edge Cases', 'Malformed', 'Security']) {
      await page.getByLabel(name, { exact: true }).uncheck()
    }
    await page.getByRole('button', { name: 'Generate', exact: true }).click()
    let listing
    const deadline = Date.now() + 180000
    while (Date.now() < deadline) {
      const result = await page.evaluate(async url => {
        const response = await fetch(url, { credentials: 'include' })
        return { status: response.status, json: await response.json() }
      }, `${api}/specs/${specId}/test-cases?page=1&page_size=50`)
      assert.equal(result.status, 200)
      listing = result.json
      if (!['queued', 'pending', 'running'].includes(listing.generation_status)) break
      await page.waitForTimeout(1000)
    }
    assert.ok(['completed', 'completed_with_errors'].includes(listing.generation_status),
      `Generation ended as ${listing.generation_status}: ${listing.generation_error}`)
    assert.ok(listing.total > 0 && listing.test_cases.length > 0, 'Generation returned no persisted cases')
    const title = listing.test_cases[0].title
    await page.getByRole('button', { name: title, exact: true }).first().waitFor({ timeout: 30000 })
    await page.reload()
    await page.getByRole('button', { name: title, exact: true }).first().waitFor({ timeout: 30000 })
    const afterRefresh = await page.evaluate(async url => {
      const response = await fetch(url, { credentials: 'include' })
      return response.json()
    }, `${api}/specs/${specId}/test-cases?page=1&page_size=50`)
    assert.equal(afterRefresh.total, listing.total)
    assert.ok(afterRefresh.test_cases.some(item => item.id === listing.test_cases[0].id))
    assert.deepEqual(errors, [])
    console.log(`Standalone UI/API check passed: ${listing.total} cases, status ${listing.generation_status}`)
  } finally {
    await browser.close()
  }
})
