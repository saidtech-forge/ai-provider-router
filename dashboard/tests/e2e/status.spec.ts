import { expect, test } from '@playwright/test'
import path from 'node:path'

const shot = (name: string): string => path.resolve(import.meta.dirname, '__screenshots__', name)

test('status page loads with mocks and zero console errors', async ({ page }) => {
  const errors: string[] = []
  page.on('console', (m) => {
    if (m.type() === 'error') errors.push(m.text())
  })
  page.on('pageerror', (e) => errors.push(String(e)))

  await page.goto('/')
  await expect(page.getByTestId('proxy-state')).toHaveText('proxy up')
  await expect(page.getByTestId('status-account')).toHaveCount(3)
  await expect(page.getByTestId('cooldown-row')).toHaveCount(1)
  await expect(page.getByTestId('doctor-check')).toHaveCount(7)
  await expect(page.getByText('subscription logins: feasibility spike pending (v0.2)')).toBeVisible()

  await page.screenshot({ path: shot('status-en.png'), fullPage: true })
  expect(errors).toEqual([])
})
