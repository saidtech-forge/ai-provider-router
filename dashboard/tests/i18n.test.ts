import { describe, expect, it } from 'vitest'
import { ar, en, translate } from '../src/i18n'

describe('i18n completeness', () => {
  it('has every en key in ar with a non-empty translation', () => {
    for (const key of Object.keys(en) as (keyof typeof en)[]) {
      expect(ar, `missing ar key: ${key}`).toHaveProperty(key)
      expect(typeof ar[key], `non-string ar value: ${key}`).toBe('string')
      expect(ar[key].length, `empty ar translation: ${key}`).toBeGreaterThan(0)
    }
  })

  it('has no extra ar keys', () => {
    expect(Object.keys(ar).sort()).toEqual(Object.keys(en).sort())
  })

  it('translates nav.status per locale', () => {
    expect(translate('en', 'nav.status')).toBe('Status')
    expect(translate('ar', 'nav.status')).toBe('الحالة')
  })
})
