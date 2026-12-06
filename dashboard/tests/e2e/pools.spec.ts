import { expect, test } from '@playwright/test'

test('pool reorder issues PUT with the new order', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-pools').click()

  await expect(page.getByTestId('pool-entry')).toHaveCount(2)
  const first = page.locator('[data-testid="pool-entry"]').first()
  await expect(first).toContainText('openai-main')

  await page.getByTestId('down-acct-01').click()
  const afterMove = page.locator('[data-testid="pool-entry"]').first()
  await expect(afterMove).toContainText('gemini-spare')

  await page.getByTestId('save-order').click()
  await expect(page.getByTestId('save-ok')).toBeVisible()

  const puts = (await page.evaluate(() => window.__poolPuts)) as {
    group: string
    entries: { account_id: string; position: number; preferred: boolean }[]
  }[]
  expect(puts).toHaveLength(1)
  expect(puts[0].group).toBe('gpt-pool')
  expect(puts[0].entries).toEqual([
    { account_id: 'acct-03', position: 1, preferred: false },
    { account_id: 'acct-01', position: 2, preferred: true },
  ])
})
