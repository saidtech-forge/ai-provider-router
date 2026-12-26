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
  await expect(page.getByTestId('price-in-glm-5.3')).toHaveText('$0.56')
  await expect(page.getByTestId('price-out-glm-5.3')).toHaveText('$1.76')
  await expect(page.getByTestId('price-in-claude-sonnet-4-6')).toHaveText('$3')
  await expect(page.getByTestId('price-out-claude-sonnet-4-6')).toHaveText('$15')
  await expect(page.getByTestId('price-in-gpt-5.2-mini')).toHaveText('free')
  await expect(page.getByTestId('price-in-gemini-3-flash')).toHaveText('unknown')
})

test('models show thinking, capabilities, context and what they are best for', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()
  await expect(page.getByTestId('thinking-claude-sonnet-4-6')).toHaveText('yes')
  await expect(page.getByTestId('thinking-gpt-5.2-mini')).toHaveText('—')
  await expect(page.getByTestId('caps-claude-sonnet-4-6')).toContainText('tools')
  await expect(page.getByTestId('caps-claude-sonnet-4-6')).toContainText('images')
  await expect(page.getByTestId('context-claude-sonnet-4-6')).toHaveText('1M')
  await expect(page.getByTestId('context-glm-5.3')).toHaveText('200K')
  await expect(page.getByTestId('best-claude-sonnet-4-6')).toContainText('everyday coding')
  await expect(page.getByTestId('best-glm-5.3')).toHaveText('hard reasoning, agents and tool use')

  await page.getByTestId('catalog-capability').selectOption('vision')
  await expect(page.getByTestId('catalog-row')).toHaveCount(2)
})

test('models can be sorted by price and context', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()
  const firstModel = () => page.getByTestId('catalog-row').first().locator('td').first()

  await page.getByTestId('sort-priceIn').click()
  await expect(firstModel()).toHaveText('gpt-5.2-mini')
  await page.getByTestId('sort-priceIn').click()
  await expect(firstModel()).toHaveText('claude-sonnet-4-6')
  await expect(page.getByTestId('catalog-row').last().locator('td').first()).toHaveText('gemini-3-flash') // unknown price stays last
  await page.getByTestId('sort-context').click()
  await page.getByTestId('sort-context').click()
  await expect(firstModel()).toHaveText('gemini-3-flash')
  await expect(page.getByTestId('sort-context')).toContainText('▼')
})

test('a model can be pinned from the models page', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-catalog').click()
  await page.getByTestId('pin-glm-5.3').click()

  await expect
    .poll(() => page.evaluate(() => window.__poolFromModel))
    .toEqual([{ model_id: 'glm-5.3' }])
})
