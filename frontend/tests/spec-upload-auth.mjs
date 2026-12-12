import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { createServer } from 'node:http'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { chromium } from 'playwright-core'

test('spec uploads omit optional authentication and preserve selected credentials', async () => {
  const root = resolve('dist')
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, 'http://localhost').pathname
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
    let uploadBody = ''
    await page.route('**/api/v1/**', route => {
      const path = new URL(route.request().url()).pathname
      if (path.endsWith('/auth/me')) return route.fulfill({ json: { id: 'owner', full_name: 'Fixture', email: 'fixture@example.test' } })
      if (path.endsWith('/specs') && route.request().method() === 'POST') uploadBody = route.request().postData() || ''
      return route.fulfill({ json: { id: 'spec' } })
    })
    for (const mode of ['default', 'bearer', 'api_key', 'basic', 'cleared']) {
      await page.goto(`http://127.0.0.1:${server.address().port}/specs/upload`)
      const type = page.getByLabel('Auth Type')
      await type.waitFor()
      assert.equal(await type.inputValue(), '')
      if (mode !== 'default') {
        await type.selectOption(mode === 'cleared' ? 'bearer' : mode)
        await page.getByLabel('Environment Variable Name').fill('FIXTURE_TOKEN')
      }
      if (mode === 'cleared') await type.selectOption('')
      await page.locator('#file-upload').setInputFiles({ name: 'spec.yaml', mimeType: 'application/yaml', buffer: Buffer.from('openapi: 3.0.0') })
      uploadBody = ''
      await page.getByRole('button', { name: /Upload & Parse/ }).click()
      await page.getByText('Specification Ready!').waitFor()
      assert.ok(uploadBody.includes('name="file"'))
      if (mode === 'default' || mode === 'cleared') {
        assert.ok(!uploadBody.includes('name="auth_type"'))
        assert.ok(!uploadBody.includes('name="auth_token_env_var"'))
      } else {
        assert.match(uploadBody, new RegExp(`name="auth_type"\\r\\n\\r\\n${mode}`))
        assert.match(uploadBody, /name="auth_token_env_var"\r\n\r\nFIXTURE_TOKEN/)
      }
    }
  } finally {
    await browser?.close()
    await new Promise(resolve => server.close(resolve))
  }
})
