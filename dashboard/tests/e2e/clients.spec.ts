import { expect, test } from '@playwright/test'

test('the clients page prints pastable snippets and the honest limitations', async ({ page }) => {
  await page.goto('/')
  await page.getByTestId('nav-clients').click()

  await expect(page.getByTestId('snippet-opencode')).toContainText('baseURL')
  await expect(page.getByTestId('snippet-claude-code')).toContainText('ANTHROPIC_BASE_URL')
  await expect(page.getByTestId('limitation')).toHaveCount(3)
  await expect(page.getByTestId('limitation').filter({ hasText: 'Multica' })).toContainText('partial')

  await page.getByTestId('copy-claude-code').click()
  await expect(page.getByTestId('copy-claude-code')).toHaveText('copied')
  await page.screenshot({ path: 'test-results/clients.png', fullPage: true })
})
