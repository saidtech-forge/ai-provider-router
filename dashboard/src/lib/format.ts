import type { Locale } from '../types'

const localeTag: Record<Locale, string> = { en: 'en-US', ar: 'ar-u-nu-latn' }

export function formatNumber(value: number, locale: Locale): string {
  return new Intl.NumberFormat(localeTag[locale]).format(value)
}

export function formatCostMicros(micros: number, locale: Locale): string {
  const usd = micros / 1_000_000
  const digits = usd >= 1 ? 2 : 4
  return new Intl.NumberFormat(localeTag[locale], {
    style: 'currency',
    currency: 'USD',
    maximumFractionDigits: digits,
    minimumFractionDigits: usd >= 1 ? 2 : 4,
  }).format(usd)
}

export function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  const m = Math.floor((s % 3600) / 60)
  const rem = s % 60
  if (d > 0) return `${d}d ${h}h ${m}m`
  if (h > 0) return `${h}h ${m}m`
  if (m === 0) return `${rem}s`
  return `${m}m ${String(rem).padStart(2, '0')}s`
}

/** Local date and time a rest period ends, e.g. "Dec 9, 3:01 AM". */
export function formatUntil(iso: string, locale: Locale): string {
  return new Intl.DateTimeFormat(localeTag[locale], {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  }).format(new Date(iso))
}

export function formatTimestamp(iso: string, locale: Locale): string {
  return new Intl.DateTimeFormat(localeTag[locale], {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(new Date(iso))
}
