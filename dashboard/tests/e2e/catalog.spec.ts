import { expect, test } from '@playwright/test'

test('models page merges providers per model and filters by provider', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()

  await expect(page.getByTestId('catalog-row')).toHaveCount(4)
  await expect(page.getByTestId('catalog-row').filter({ hasText: 'glm-5.3' })).toContainText('zai, zai-coding-plan')

  await page.getByTestId('catalog-provider').selectOption('anthropic')
  await expect(page.getByTestId('catalog-row')).toHaveCount(1)
  await expect(page.getByTestId('catalog-row')).toContainText('claude-sonnet-4-6')

  await page.getByTestId('catalog-provider').selectOption('')
  await page.getByTestId('catalog-search').fill('gpt')
  await expect(page.getByTestId('catalog-row')).toHaveCount(1)
  await expect(page.getByTestId('catalog-count')).toContainText('1 models')
})

test('models show a price per million tokens, or say it is unknown', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()
  await expect(page.getByTestId('price-glm-5.3')).toHaveText('$0.56 / $1.76')
  await expect(page.getByTestId('price-claude-sonnet-4-6')).toHaveText('$3 / $15')
  await expect(page.getByTestId('price-gpt-5.2-mini')).toHaveText('free')
  await expect(page.getByTestId('price-gemini-3-flash')).toHaveText('unknown')
})

test('a model can be pinned from the models page', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()
  await page.getByTestId('pin-glm-5.3').click()

  const calls = (await page.evaluate(() => window.__poolFromModel)) as { model_id: string }[]
  expect(calls).toEqual([{ model_id: 'glm-5.3' }])
})
