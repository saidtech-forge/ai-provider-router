import { useEffect, type ReactNode } from 'react'
import { useT } from '../i18n'
import type { AccountState } from '../types'

export const btn =
  'inline-flex items-center gap-1.5 border border-edge bg-panel2 px-3 py-1.5 text-fg transition-colors hover:border-cyan hover:text-cyan disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-edge disabled:hover:text-fg'
export const btnDanger =
  'inline-flex items-center gap-1.5 border border-edge bg-panel2 px-3 py-1.5 text-red transition-colors hover:border-red disabled:cursor-not-allowed disabled:opacity-40'
export const inputCls =
  'w-full border border-edge bg-bg px-2 py-1.5 text-fg placeholder:text-dim focus:border-cyan focus:outline-none'
export const labelCls = 'mb-1 block text-muted'

const stateStyles: Record<AccountState, string> = {
  active: 'border-green/40 text-green',
  unverified: 'border-amber/40 text-amber',
  unhealthy: 'border-red/50 text-red',
  cooling: 'border-amber/40 text-amber',
  disabled: 'border-edge text-muted',
  quota_exhausted: 'border-red/50 text-red',
  token_expired: 'border-red/50 text-red',
  unsupported: 'border-dim/40 text-dim',
}

export function StateBadge({ state }: { state: AccountState }) {
  const t = useT()
  return (
    <span
      data-testid={`state-${state}`}
      className={`inline-block border px-1.5 py-0.5 text-[11px] uppercase tracking-wide ${stateStyles[state]}`}
    >
      {t(`state.${state}`)}
    </span>
  )
}

export function Card({
  title,
  children,
  className = '',
}: {
  title?: string
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`border border-edge bg-panel p-4 ${className}`}>
      {title && <h2 className="mb-3 text-sm font-semibold uppercase tracking-wider text-cyan">{title}</h2>}
      {children}
    </section>
  )
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle: string; actions?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-start justify-between gap-3">
      <div>
        <h1 className="text-lg font-bold tracking-wide text-fg">{title}</h1>
        <p className="mt-0.5 text-muted">{subtitle}</p>
      </div>
      {actions && <div className="flex items-center gap-2">{actions}</div>}
    </header>
  )
}

export function Loading() {
  const t = useT()
  return <p className="p-4 text-muted">{t('common.loading')}</p>
}

export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  const t = useT()
  return (
    <div role="alert" className="m-4 border border-red/50 bg-red/5 p-4 text-red">
      <p>
        {t('common.error')}: {message}
      </p>
      {onRetry && (
        <button type="button" className={`${btn} mt-2`} onClick={onRetry}>
          {t('common.retry')}
        </button>
      )}
    </div>
  )
}

export function Dialog({
  title,
  onClose,
  children,
  testId,
}: {
  title: string
  onClose: () => void
  children: ReactNode
  testId?: string
}) {
  const t = useT()
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-black/70 p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        data-testid={testId}
        className="w-full max-w-md border border-edge bg-panel p-5"
      >
        <div className="mb-4 flex items-center justify-between">
          <h2 className="font-semibold text-fg">{title}</h2>
          <button type="button" className={btn} onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        {children}
      </div>
    </div>
  )
}

export function PassFailBadge({ ok }: { ok: boolean }) {
  const t = useT()
  return (
    <span
      data-testid={ok ? 'badge-pass' : 'badge-fail'}
      className={`inline-block border px-1.5 py-0.5 text-[11px] uppercase ${
        ok ? 'border-green/40 text-green' : 'border-red/50 text-red'
      }`}
    >
      {ok ? t('status.check_pass') : t('status.check_fail')}
    </span>
  )
}
