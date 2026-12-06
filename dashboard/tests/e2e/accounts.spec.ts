import { expect, test } from '@playwright/test'

test('add-account happy path posts and shows the new account', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await expect(page.getByTestId('account-row')).toHaveCount(3)

  await page.getByTestId('add-account-btn').click()
  const dialog = page.getByTestId('add-account-dialog')
  await expect(dialog).toBeVisible()

  await page.getByTestId('add-provider').selectOption('anthropic')
  await page.getByTestId('add-label').fill('anthropic-2')
  await page.getByTestId('add-api-key').fill('sk-test-123')
  await page.getByTestId('add-submit').click()

  await expect(dialog).not.toBeVisible()
  await expect(page.getByTestId('account-row')).toHaveCount(4)
  await expect(page.getByText('anthropic-2')).toBeVisible()

  const created = (await page.evaluate(() => window.__createdAccounts)) as unknown[]
  expect(created).toHaveLength(1)
  expect(created[0]).toEqual(
    expect.objectContaining({ provider: 'anthropic', label: 'anthropic-2', kind: 'api_key' }),
  )
})

test('a custom endpoint asks for its base URL and a second account of one provider can be added', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('add-account-btn').click()

  await expect(page.getByTestId('add-base-url')).toHaveCount(0)
  await page.getByTestId('add-provider').selectOption('custom')
  await page.getByTestId('add-label').fill('zai')
  await page.getByTestId('add-base-url').fill('https://api.z.ai/api/paas/v4')
  await page.getByTestId('add-api-key').fill('sk-test-123')
  await page.getByTestId('add-submit').click()
  await expect(page.getByText('zai', { exact: true })).toBeVisible()

  await page.getByTestId('add-account-btn').click()
  await page.getByTestId('add-provider').selectOption('anthropic')
  await page.getByTestId('add-label').fill('anthropic-3')
  await page.getByTestId('add-api-key').fill('sk-test-456')
  await page.getByTestId('add-submit').click()
  await expect(page.getByTestId('account-row')).toHaveCount(5)

  const created = (await page.evaluate(() => window.__createdAccounts)) as unknown[]
  expect(created[0]).toEqual(
    expect.objectContaining({ provider: 'custom', label: 'zai', base_url_override: 'https://api.z.ai/api/paas/v4' }),
  )
})

test('oauth kind requires tos acknowledgement before submit', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('add-account-btn').click()

  await page.getByTestId('add-kind').selectOption('oauth')
  await expect(page.getByText('unsupported until the feasibility spike')).toBeVisible()
  await expect(page.getByTestId('add-submit')).toBeDisabled()

  await page.getByTestId('tos-checkbox').check()
  await expect(page.getByTestId('add-submit')).toBeEnabled()
})

test('a legacy cap kind is shown as not enforced and does not break the caps dialog', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await expect(page.getByTestId('account-row').nth(2)).toContainText('requests ≤ 100 (not enforced)')

  await page.getByTestId('caps-acct-03').click()
  await expect(page.getByTestId('cap-kind')).toHaveValue('rpm')
})

test('caps offer only kinds the gateway enforces and spend is sent as micro-dollars', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('caps-acct-03').click()
  const dialog = page.getByTestId('caps-dialog')
  await expect(dialog).toBeVisible()
  await expect(page.getByTestId('cap-kind').locator('option')).toHaveCount(5)

  await page.getByTestId('cap-kind').selectOption('monthly_usd')
  await page.locator('#cap-limit').fill('25')
  await dialog.getByRole('button', { name: 'save' }).click()
  await expect(dialog).not.toBeVisible()

  await page.getByTestId('caps-acct-03').click()
  await page.getByTestId('cap-kind').selectOption('daily_requests')
  await page.locator('#cap-limit').fill('200')
  await page.getByTestId('caps-dialog').getByRole('button', { name: 'save' }).click()
  await expect(page.getByTestId('caps-dialog')).not.toBeVisible()

  const puts = (await page.evaluate(() => window.__capsPuts)) as unknown[]
  expect(puts).toEqual([
    { id: 'acct-03', kind: 'monthly_usd', limit_value: 25_000_000, on_breach: 'demote' },
    { id: 'acct-03', kind: 'daily_requests', limit_value: 200, on_breach: 'demote' },
  ])
})

test('an account out of balance says so, shows the wait and offers retry now', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await expect(page.getByTestId('resting-acct-02')).toContainText('out of balance')
  await expect(page.getByTestId('resting-acct-02')).toContainText('25 min')
  await expect(page.getByTestId('retry-acct-02')).toBeVisible()
  await expect(page.getByTestId('retry-acct-01')).toHaveCount(0)
})
