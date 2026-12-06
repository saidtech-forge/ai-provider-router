import { expect, test } from '@playwright/test'

test('doctor failing check is visibly styled as an error', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByTestId('doctor-check')).toHaveCount(7)

  const failing = page.locator('[data-testid="doctor-check"][data-ok="false"]')
  await expect(failing).toHaveCount(1)
  await expect(failing).toContainText('gemini-spare')
  await expect(failing).toContainText('401 unauthorized')
  await expect(failing.getByTestId('badge-fail')).toHaveText('fail')

  const cls = (await failing.getAttribute('class')) ?? ''
  expect(cls).toContain('border-red')
  expect(cls).toContain('bg-red')
})
