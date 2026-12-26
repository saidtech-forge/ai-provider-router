import { expect, test } from '@playwright/test'

test('the clients page prints pastable snippets and the honest limitations', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-clients').click()

  await expect(page.getByTestId('snippet-opencode')).toContainText('baseURL')
  await expect(page.getByTestId('snippet-claude-code')).toContainText('ANTHROPIC_BASE_URL')
  await expect(page.getByTestId('limitation')).toHaveCount(3)
  await expect(page.getByTestId('limitation').filter({ hasText: 'Multica' })).toContainText('partial')

  await page.getByTestId('copy-claude-code').click()
  await expect(page.getByTestId('copy-claude-code')).toHaveText('copied')
  await page.screenshot({ path: 'test-results/clients.png', fullPage: true })
})

test('a tool can be configured and restored from the page', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  await page.goto('/')
  await page.getByTestId('nav-clients').click()

  await page.getByTestId('apply-opencode').click()
  await expect(page.getByTestId('configure-result')).toContainText('configured')
  await page.getByTestId('restore-opencode').click()
  await expect(page.getByTestId('configure-result')).toContainText('restored')

  await page.getByTestId('project-claude-code').fill('D:\\work\\proj')
  await page.getByTestId('apply-claude-code').click()
  await expect(page.getByTestId('configure-result')).toContainText('D:\\\\work\\\\proj')

  const calls = (await page.evaluate(() => window.__configureCalls)) as { method: string; tool: string }[]
  expect(calls.map((call) => `${call.method} ${call.tool}`)).toEqual([
    'POST opencode',
    'DELETE opencode',
    'POST claude-code',
  ])
  expect(errors).toEqual([])
})
