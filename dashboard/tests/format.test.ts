import { describe, expect, it } from 'vitest'
import { formatCostMicros, formatDuration } from '../src/lib/format'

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
})
