import { expect, test } from '@playwright/test'
import path from 'node:path'

const shot = (name: string): string => path.resolve(import.meta.dirname, '__screenshots__', name)

test('switching to Arabic flips the document to RTL and translates the UI', async ({ page }) => {
  await page.goto('/')
  await expect(page.locator('html')).toHaveAttribute('dir', 'ltr')

  await page.getByTestId('lang-ar').click()

  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.locator('html')).toHaveAttribute('lang', 'ar')
  await expect(page.getByRole('heading', { name: 'الحالة' })).toBeVisible()
  await expect(page.getByTestId('nav-pools')).toHaveText('المجموعات')
  await expect(page.getByTestId('proxy-state')).toHaveText('الوكيل يعمل')

  await page.screenshot({ path: shot('rtl-ar.png'), fullPage: true })
})
