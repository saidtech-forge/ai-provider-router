import { describe, expect, it } from 'vitest'
import { formatCostMicros, formatDuration, formatUntil } from '../src/lib/format'

describe('formatCostMicros', () => {
  it('formats dollar-scale costs with two decimals', () => {
    expect(formatCostMicros(1_500_000, 'en')).toBe('$1.50')
    expect(formatCostMicros(1_000_000, 'en')).toBe('$1.00')
  })

  it('formats sub-dollar costs with four decimals', () => {
    expect(formatCostMicros(1234, 'en')).toBe('$0.0012')
  })
})

describe('formatDuration', () => {
  it('formats bare seconds', () => {
    expect(formatDuration(47)).toBe('47s')
  })

  it('formats minutes with padded seconds', () => {
    expect(formatDuration(90)).toBe('1m 30s')
  })

  it('clamps negative values to zero', () => {
    expect(formatDuration(-5)).toBe('0s')
  })

  it('formats long rests in hours and days', () => {
    expect(formatDuration(3 * 3600 + 5 * 60)).toBe('3h 5m')
    expect(formatDuration(207_480)).toBe('2d 9h 38m')
  })
})

describe('formatUntil', () => {
  it('shows the local date and time a rest ends', () => {
    const shown = formatUntil('2026-12-09T00:01:00+00:00', 'en')
    expect(shown).toMatch(/Dec \d{1,2}, \d{1,2}:\d{2}\s?[AP]M/)
  })
})
