import { expect, test } from '@playwright/test'

test('a suggested model group can be approved, reordered and removed', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  await page.goto('/')
  await page.getByTestId('nav-groups').click()

  await expect(page.getByTestId('suggestion-claude-opus-5-5')).toContainText('anthropic/claude-opus-5.5')
  await page.getByTestId('approve-claude-opus-5-5').click()

  await expect(page.getByTestId('group-claude-opus-5-5')).toContainText('claude-opus-5-5')
  await expect(page.getByTestId('group-entry-claude-opus-5-5-0')).toContainText('1.')
  await page.getByTestId('down-claude-opus-5-5-0').click()
  await expect
    .poll(async () => ((await page.evaluate(() => window.__groupsPuts)) as unknown[]).length)
    .toBeGreaterThanOrEqual(2)
  const puts = (await page.evaluate(() => window.__groupsPuts)) as { entries: { account_id: number }[] }[]
  expect(puts.at(-1)?.entries.length).toBe(2)

  await page.getByTestId('remove-group-claude-opus-5-5').click()
  await expect(page.getByTestId('group-claude-opus-5-5')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/groups.png', fullPage: true })
  expect(errors).toEqual([])
})
