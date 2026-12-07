import { expect, test } from '@playwright/test'

test('usage warns when a model has no known price instead of showing a silent $0', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-usage').click()
  await expect(page.getByTestId('totals')).toBeVisible()
  await expect(page.getByTestId('unpriced-warning')).toContainText('gemini-3-flash')
})

test('a reused answer is shown as reused, not as a failure', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-usage').click()

  await expect(page.getByTestId('event-status-reused')).toBeVisible()
  await expect(page.getByTestId('event-status-reused')).toHaveClass(/text-cyan/)
  await expect(page.getByTestId('event-status-ok').first()).toHaveClass(/text-green/)
  await expect(page.getByTestId('reused-line')).toContainText('3')
})
