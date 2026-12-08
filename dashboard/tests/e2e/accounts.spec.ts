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
  // an account is routed only once verified, so adding one verifies it at once
  expect(await page.evaluate(() => window.__verifyCalls)).toHaveLength(1)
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

test('Ollama is offered as a local preset with its URL filled in and no key needed', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('add-account-btn').click()
  await expect(page.getByTestId('add-provider').locator('option', { hasText: 'ollama' })).toHaveText('ollama (local, free)')

  await page.getByTestId('add-provider').selectOption('ollama')
  await expect(page.getByTestId('add-base-url')).toHaveValue('http://localhost:11434/v1')
  await expect(page.getByTestId('add-account-dialog')).toContainText('needs no key')
  await page.getByTestId('add-label').fill('my-ollama')
  await page.getByTestId('add-submit').click()

  await expect.poll(() => page.evaluate(() => window.__createdAccounts?.length ?? 0)).toBe(1)
  const created = (await page.evaluate(() => window.__createdAccounts)) as unknown[]
  expect(created[0]).toEqual(
    expect.objectContaining({ provider: 'ollama', label: 'my-ollama', base_url_override: 'http://localhost:11434/v1' }),
  )
  expect(created[0]).not.toHaveProperty('api_key')
})

test('the add dialog is for API keys and points subscriptions to their own panel', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('add-account-btn').click()

  await expect(page.getByTestId('add-kind')).toHaveCount(0)
  await expect(page.getByText('connected from the Subscriptions panel')).toBeVisible()
})

test.describe('plan usage', () => {
  test.use({ timezoneId: 'Asia/Riyadh' })

  test('a Claude plan account shows how full its 5-hour and weekly windows are', async ({ page }) => {
    await page.goto('/')
    await page.getByTestId('nav-accounts').click()
    await expect(page.getByTestId('plan-usage-acct-02')).toHaveText(
      '5-hour 13% (resets Dec 7, 10:00 PM) · week 44% (resets Dec 9, 3:00 AM)',
    )
  })
})

test('after connecting Claude the card can run the plan self-check', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('connect-claude').click()
  await page.getByTestId('claude-ack').check()
  await page.getByTestId('claude-submit').click()
  await expect(page.getByTestId('claude-check')).toContainText('not checked yet')

  await page.getByTestId('claude-check-now').click()

  await expect(page.getByTestId('claude-check')).toContainText('plan sessions checked: working · CLI 2.1.337')
})

test('Claude plan connects only after the risk is acknowledged', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await expect(page.getByTestId('sub-status-claude')).toHaveText('ready to connect')

  await page.getByTestId('connect-claude').click()
  const dialog = page.getByTestId('claude-consent')
  await expect(dialog).toContainText('at your own risk')
  await expect(dialog).toContainText('tool calls are handed back')
  await expect(page.getByTestId('claude-submit')).toBeDisabled()

  await page.getByTestId('claude-ack').check()
  await page.getByTestId('claude-submit').click()
  await expect(dialog).not.toBeVisible()
  await expect(page.getByTestId('account-row').filter({ hasText: 'claude-max' })).toBeVisible()
  await expect(page.getByTestId('sub-status-claude')).toHaveText('connected')
  const sent = (await page.evaluate(() => window.__claudeConnects)) as unknown[]
  expect(sent).toEqual([{ acknowledge_terms: true }])
})

test('subscriptions panel connects ChatGPT and explains Gemini', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()

  await expect(page.getByTestId('sub-chatgpt')).toContainText('codex-cli 0.163.0')
  await expect(page.getByTestId('sub-chatgpt')).toContainText('plan: plus')
  await expect(page.getByTestId('connect-gemini')).toHaveCount(0)
  await expect(page.getByTestId('sub-gemini')).toContainText('npm i -g @google/gemini-cli')

  const popup = page.waitForEvent('popup')
  await page.getByTestId('connect-chatgpt').click()
  await popup
  await expect(page.getByTestId('login-status')).toContainText('connected: chatgpt-owner')
  const logins = (await page.evaluate(() => window.__logins)) as unknown[]
  expect(logins).toEqual([{}])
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

test.describe('rest periods', () => {
  test.use({ timezoneId: 'Asia/Riyadh' })

  test('a resting account shows the countdown and the date and time it returns', async ({ page }) => {
    await page.goto('/')
    await page.getByTestId('nav-status').click()
    await expect(page.getByTestId('cooldown-remaining')).toContainText('2d 9h')
    await expect(page.getByTestId('cooldown-until')).toHaveText('until Dec 9, 3:01 AM')
    await page.getByTestId('nav-accounts').click()
    await expect(page.getByTestId('resting-acct-02')).toContainText('2d 9h 38m')
    await expect(page.getByTestId('resting-until-acct-02')).toContainText('until Dec 9, 3:01 AM')
  })
})

test('an account that used up its limit says so, shows the wait and offers retry now', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await expect(page.getByTestId('resting-acct-02')).toContainText('plan limit used up')
  await expect(page.getByTestId('retry-acct-02')).toBeVisible()
  await expect(page.getByTestId('retry-acct-01')).toHaveCount(0)
})

test('an account that cannot be checked is shown as unverified and not used', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (m) => m.type() === 'error' && errors.push(m.text()))
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('add-account-btn').click()
  await page.getByTestId('add-provider').selectOption('anthropic')
  await page.getByTestId('add-label').fill('uncheckable')
  await page.getByTestId('add-api-key').fill('sk-test-789')
  await page.getByTestId('add-submit').click()

  await expect(page.getByTestId('state-unverified')).toContainText('not used')
  await page.screenshot({ path: 'test-results/unverified.png', fullPage: true })
  expect(errors).toEqual([])
})

test('a failed check says why', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-accounts').click()
  await page.getByTestId('verify-acct-03').click()
  await expect(page.getByTestId('verify-result-acct-03')).toContainText('check failed: 401 unauthorized')
})
