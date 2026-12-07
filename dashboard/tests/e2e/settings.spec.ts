import { expect, test } from '@playwright/test'

test('the cost savers can be switched and chosen on the Settings page and are saved', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text())
  })
  page.on('pageerror', (e) => errors.push(String(e)))

  await page.goto('/')
  await page.getByTestId('nav-settings').click()
  await expect(page.getByTestId('s-cache-hour')).toBeChecked()
  await expect(page.getByTestId('s-reuse')).toHaveValue('10')

  await page.getByTestId('s-cache-hour').uncheck()
  await page.getByTestId('s-reuse').fill('0')
  await page.getByTestId('s-small-model').selectOption('glm-5.3')
  await page.getByTestId('settings-save').click()

  await expect(page.getByTestId('settings-saved')).toBeVisible()
  const patches = await page.evaluate(
    () => (window as unknown as { __settingsPatches: Record<string, unknown>[] }).__settingsPatches ?? [],
  )
  const saved = patches.at(-1)
  expect(saved?.cache_ttl_1h).toBe(false)
  expect(saved?.reuse_minutes).toBe(0)
  expect(saved?.small_model).toBe('glm-5.3')
  expect(saved?.plan_web_tools).toBe(true) // the earlier setting still travels with every save
  expect(errors).toEqual([])
})
