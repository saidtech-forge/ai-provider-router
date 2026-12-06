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
