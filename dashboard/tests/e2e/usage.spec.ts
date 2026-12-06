import { expect, test } from '@playwright/test'

test('usage warns when a model has no known price instead of showing a silent $0', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-usage').click()
  await expect(page.getByTestId('totals')).toBeVisible()
  await expect(page.getByTestId('unpriced-warning')).toContainText('gemini-3-flash')
})
