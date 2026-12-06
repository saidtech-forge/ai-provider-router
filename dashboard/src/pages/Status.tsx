import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../api'
import { Card, ErrorBox, Loading, PageHeader, PassFailBadge, StateBadge } from '../components/ui'
import { useT } from '../i18n'
import { formatDuration, formatTimestamp, formatUntil } from '../lib/format'
import { useUI } from '../store'

function CooldownRow({
  accountId,
  initial,
  until,
  reason,
  labels,
}: {
  accountId: string
  initial: number
  until?: string | null
  reason: string
  labels: Map<string, string>
}) {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const [remaining, setRemaining] = useState(initial)
  useEffect(() => {
    const id = setInterval(() => setRemaining((r) => Math.max(0, r - 1)), 1000)
    return () => clearInterval(id)
  }, [])
  return (
    <li data-testid="cooldown-row" className="flex items-center justify-between border border-edge bg-panel2 px-3 py-2">
      <span className="text-fg">{labels.get(accountId) ?? accountId}</span>
      <span className="flex items-center gap-3">
        <span className="text-dim">{reason}</span>
        <span data-testid="cooldown-remaining" className="text-amber">
          {formatDuration(remaining)}
        </span>
        {until && (
          <span data-testid="cooldown-until" className="text-muted">
            {t('cooldown.until')} {formatUntil(until, locale)}
          </span>
        )}
      </span>
    </li>
  )
}

function CatalogFreshness({ iso }: { iso: string }) {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const ageH = (Date.now() - new Date(iso).getTime()) / 3_600_000
  const fresh = ageH < 26
  return (
    <div>
      <div className="text-fg">{formatTimestamp(iso, locale)}</div>
      <div className="mt-1">
        <span
          data-testid="catalog-badge"
          className={`border px-1.5 py-0.5 text-[11px] uppercase ${
            fresh ? 'border-green/40 text-green' : 'border-amber/40 text-amber'
          }`}
        >
          {fresh ? t('status.catalog_fresh') : t('status.catalog_stale')}
        </span>
      </div>
    </div>
  )
}

export function Status() {
  const t = useT()
  const statusQ = useQuery({ queryKey: ['status'], queryFn: api.status })
  const doctorQ = useQuery({ queryKey: ['doctor'], queryFn: api.doctor })

  if (statusQ.isLoading) return <Loading />
  if (statusQ.isError) return <ErrorBox message={String(statusQ.error)} onRetry={() => statusQ.refetch()} />
  const s = statusQ.data
  if (!s) return null

  const labels = new Map(s.accounts.map((a) => [a.id, a.label]))

  return (
    <div>
      <PageHeader title={t('status.title')} subtitle={t('status.subtitle')} />
      <div className="grid gap-4 lg:grid-cols-3">
        <Card title={t('status.proxy')}>
          <div className="flex items-center gap-2">
            <span
              data-testid="proxy-dot"
              className={`inline-block h-2.5 w-2.5 rounded-full ${s.proxy_up ? 'bg-green' : 'bg-red'}`}
            />
            <span data-testid="proxy-state" className={`text-sm ${s.proxy_up ? 'text-green' : 'text-red'}`}>
              {s.proxy_up ? t('common.proxy_up') : t('common.proxy_down')}
            </span>
          </div>
          <dl className="mt-3 space-y-1 text-muted">
            <div className="flex justify-between">
              <dt>{t('status.port')}</dt>
              <dd className="text-fg">{s.port}</dd>
            </div>
            <div className="flex justify-between">
              <dt>{t('status.version')}</dt>
              <dd className="text-fg">{s.version}</dd>
            </div>
          </dl>
        </Card>

        <Card title={t('status.catalog_freshness')}>
          {s.catalog_freshness ? (
            <CatalogFreshness iso={s.catalog_freshness} />
          ) : (
            <p className="text-muted">{t('common.unknown')}</p>
          )}
          <div className="mt-3 border border-amber/40 bg-amber/5 p-2 text-[12px] text-amber" role="note">
            {t('status.oauth_notice')}
          </div>
        </Card>

        <Card title={t('status.cooldowns')}>
          {s.cooldowns.length === 0 ? (
            <p className="text-muted">{t('status.no_cooldowns')}</p>
          ) : (
            <ul className="space-y-2">
              {s.cooldowns.map((c) => (
                <CooldownRow
                  key={c.account_id}
                  accountId={c.account_id}
                  initial={c.remaining_s}
                  until={c.until}
                  reason={c.reason}
                  labels={labels}
                />
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card title={t('status.accounts_overview')} className="mt-4">
        <ul className="space-y-2">
          {s.accounts.map((a) => (
            <li
              key={a.id}
              data-testid="status-account"
              className="flex flex-wrap items-center gap-3 border border-edge bg-panel2 px-3 py-2"
            >
              <span className="text-fg">{a.label}</span>
              <span className="text-dim">{a.display_provider || a.provider}</span>
              <StateBadge state={a.state} />
              {a.disabled_reason && <span className="text-[12px] text-muted">{a.disabled_reason}</span>}
            </li>
          ))}
        </ul>
      </Card>

      <Card title={t('status.doctor')} className="mt-4">
        {doctorQ.isLoading && <p className="text-muted">{t('common.loading')}</p>}
        {doctorQ.isError && <ErrorBox message={String(doctorQ.error)} />}
        {doctorQ.data && (
          <ul className="space-y-2">
            {doctorQ.data.checks.map((c) => (
              <li
                key={c.name}
                data-testid="doctor-check"
                data-ok={c.ok}
                className={`flex flex-wrap items-center justify-between gap-2 border px-3 py-2 ${
                  c.ok ? 'border-edge bg-panel2' : 'border-red/60 bg-red/5'
                }`}
              >
                <span className={c.ok ? 'text-fg' : 'text-red'}>{c.name}</span>
                <span className="flex items-center gap-3">
                  <span className={c.ok ? 'text-muted' : 'text-red'}>{c.detail}</span>
                  <PassFailBadge ok={c.ok} />
                </span>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  )
}
