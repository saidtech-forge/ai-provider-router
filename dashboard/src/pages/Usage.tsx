import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import { api } from '../api'
import { btn, Card, ErrorBox, inputCls, labelCls, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'
import { formatCostMicros, formatNumber, formatTimestamp } from '../lib/format'
import { useUI } from '../store'

type Range = 7 | 14 | 30

function windowName(name: string): string {
  const pretty = name.replace('_', ' ')
  if (pretty.startsWith('five hour')) return '5-hour'
  if (pretty.startsWith('seven day')) {
    const model = name.replace(/^seven[_ ]day[_ ]?/, '')
    return model ? `Weekly — ${model}` : 'Weekly (7 day)'
  }
  return name
}

function isoDaysAgo(n: number): string {
  const d = new Date()
  d.setDate(d.getDate() - n)
  return d.toISOString().slice(0, 10)
}

export function Usage() {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const [group, setGroup] = useState('')
  const [account, setAccount] = useState('')
  const [aggregate, setAggregate] = useState<'day' | 'month'>('day')
  const [range, setRange] = useState<Range>(14)

  const poolsQ = useQuery({ queryKey: ['pools'], queryFn: api.pools })
  const accountsQ = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })

  const usageQ = useQuery({
    queryKey: ['usage', group, account, aggregate, range],
    queryFn: () =>
      api.usage({
        group: group || undefined,
        account: account || undefined,
        from: isoDaysAgo(range - 1),
        to: isoDaysAgo(0),
        aggregate,
      }),
  })
  const limits = useQuery({ queryKey: ['usage-limits'], queryFn: api.usageLimits, refetchInterval: 30000 })

  const eventsQ = useQuery({ queryKey: ['usage-events'], queryFn: () => api.usageEvents({ limit: 20 }) })

  if (poolsQ.isLoading || accountsQ.isLoading) return <Loading />
  const totals = usageQ.data?.totals

  const chartData = (usageQ.data?.rows ?? []).map((r) => ({
    bucket: r.bucket.slice(aggregate === 'day' ? 5 : 0),
    requests: r.requests,
    costUsd: r.cost_micros / 1_000_000,
  }))

  return (
    <div>
      <PageHeader title={t('usage.title')} subtitle={t('usage.subtitle')} />

      <div className="mb-4 flex flex-wrap items-end gap-3 border border-edge bg-panel p-3">
        <div>
          <label className={labelCls} htmlFor="u-group">{t('usage.group')}</label>
          <select id="u-group" data-testid="usage-group" className={inputCls} value={group} onChange={(e) => setGroup(e.target.value)}>
            <option value="">{t('common.all')}</option>
            {(poolsQ.data ?? []).map((p) => (
              <option key={p.group_name} value={p.group_name}>{p.group_name}</option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="u-account">{t('usage.account')}</label>
          <select id="u-account" data-testid="usage-account" className={inputCls} value={account} onChange={(e) => setAccount(e.target.value)}>
            <option value="">{t('common.all')}</option>
            {(accountsQ.data ?? []).map((a) => (
              <option key={a.id} value={a.id}>{a.label}</option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="u-aggregate">{t('usage.aggregate')}</label>
          <select id="u-aggregate" className={inputCls} value={aggregate} onChange={(e) => setAggregate(e.target.value as 'day' | 'month')}>
            <option value="day">{t('usage.day')}</option>
            <option value="month">{t('usage.month')}</option>
          </select>
        </div>
        <div>
          <span className={labelCls}>{t('usage.day')}</span>
          <div className="flex gap-1" role="group" aria-label="range">
            {([7, 14, 30] as Range[]).map((r) => (
              <button
                key={r}
                type="button"
                aria-pressed={range === r}
                data-testid={`range-${r}`}
                className={`${btn} ${range === r ? 'border-cyan text-cyan' : ''}`}
                onClick={() => setRange(r)}
              >
                {r === 7 ? t('usage.range7') : r === 14 ? t('usage.range14') : t('usage.range30')}
              </button>
            ))}
          </div>
        </div>
      </div>

      {usageQ.isLoading && <Loading />}
      {usageQ.isError && <ErrorBox message={String(usageQ.error)} onRetry={() => usageQ.refetch()} />}

      {totals && (
        <>
          {(usageQ.data?.unpriced_models?.length ?? 0) > 0 && (
            <p data-testid="unpriced-warning" className="mb-3 border border-amber/40 bg-amber/5 p-2 text-[12px] text-amber">
              {t('usage.unpriced')}: {usageQ.data?.unpriced_models?.join(', ')}
            </p>
          )}
          <div className="grid gap-3 md:grid-cols-5" data-testid="totals">
            {(
              [
                ['usage.requests', formatNumber(totals.requests, locale)],
                ['usage.tokens_in', formatNumber(totals.tokens_in, locale)],
                ['usage.tokens_out', formatNumber(totals.tokens_out, locale)],
                ['usage.cost', formatCostMicros(totals.cost_micros, locale)],
                ['usage.failovers', formatNumber(totals.failovers, locale)],
              ] as const
            ).map(([key, value]) => (
              <div key={key} className="border border-edge bg-panel p-3">
                <div className="text-[11px] uppercase tracking-wider text-dim">{t(key)}</div>
                <div data-testid={`total-${key.split('.')[1]}`} className="mt-1 text-lg text-fg">{value}</div>
              </div>
            ))}
          </div>
          {(totals.reused ?? 0) > 0 && (
            <p data-testid="reused-line" className="mt-2 text-[12px] text-cyan">
              {t('usage.reused')}: {formatNumber(totals.reused ?? 0, locale)}
            </p>
          )}

          <Card className="mt-4">
            <div className="h-64" data-testid="usage-chart">
              <ResponsiveContainer width="100%" height="100%">
                <AreaChart data={chartData} margin={{ top: 8, right: 8, bottom: 0, left: 8 }}>
                  <defs>
                    <pattern id="reqFill" width="4" height="4" patternUnits="userSpaceOnUse">
                      <rect width="4" height="4" fill="transparent" />
                      <line x1="0" y1="4" x2="4" y2="0" stroke="#22d3ee" strokeWidth="1" opacity="0.25" />
                    </pattern>
                  </defs>
                  <CartesianGrid stroke="#1e2836" strokeDasharray="3 3" />
                  <XAxis dataKey="bucket" tick={{ fill: '#8b98a8', fontSize: 11 }} tickLine={false} axisLine={{ stroke: '#1e2836' }} />
                  <YAxis yAxisId="req" tick={{ fill: '#8b98a8', fontSize: 11 }} tickLine={false} axisLine={{ stroke: '#1e2836' }} width={40} />
                  <YAxis yAxisId="cost" orientation="right" tick={{ fill: '#8b98a8', fontSize: 11 }} tickLine={false} axisLine={false} width={44} />
                  <Tooltip
                    contentStyle={{ background: '#10161f', border: '1px solid #1e2836', fontFamily: 'inherit', fontSize: 12 }}
                    labelStyle={{ color: '#d7e2ee' }}
                    itemStyle={{ color: '#22d3ee' }}
                  />
                  <Area yAxisId="req" type="stepAfter" dataKey="requests" stroke="#22d3ee" fill="url(#reqFill)" strokeWidth={1.5} />
                  <Area yAxisId="cost" type="monotone" dataKey="costUsd" stroke="#4ade80" fill="transparent" strokeWidth={1} strokeDasharray="4 3" />
                </AreaChart>
              </ResponsiveContainer>
            </div>
          </Card>
        </>
      )}

      <Card title={t('usage.limits_title')}>
        <p className="mb-3 text-[12px] text-muted">{t('usage.limits_note')}</p>
        {limits.isLoading && <Loading />}
        {limits.error && <ErrorBox message={String(limits.error)} />}
        {limits.data && limits.data.accounts.length === 0 && (
          <p className="text-[13px] text-muted">{t('usage.limits_empty')}</p>
        )}
        <div className="grid gap-3 md:grid-cols-2">
          {(limits.data?.accounts ?? []).map((a) => (
            <div key={a.account_id} data-testid={`limits-${a.account_id}`} className="border border-edge bg-panel2 p-3">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="text-[13px] font-semibold text-text">
                  {a.label}
                  {a.plan && <span className="ml-2 rounded bg-amber/10 px-1.5 py-0.5 text-[11px] text-amber">{a.plan}</span>}
                </span>
                <span className="rounded bg-panel px-1.5 py-0.5 text-[11px] text-amber">
                  {a.kind === 'oauth_subscription' ? t('usage.limits_plan') : t('usage.limits_api')}
                </span>
              </div>
              <p className="mb-2 text-[11px] text-muted">
                {t('usage.limits_today')}: {formatNumber(a.today.requests, locale)} · {formatCostMicros(a.today.cost_micros, locale)} ·{' '}
                {t('usage.limits_month')}: {formatNumber(a.month.requests, locale)} · {formatCostMicros(a.month.cost_micros, locale)}
              </p>
              {(a.plan_windows ?? []).map((w) => (
                <div key={w.name} className="mb-2">
                  <div className="flex justify-between text-[11px] text-muted">
                    <span>{windowName(w.name)}</span>
                    <span>
                      {w.used_pct}% · {t('usage.limits_remaining')}: {w.remaining_pct}%
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded bg-panel">
                    <div
                      className={`h-full ${w.remaining_pct <= 5 ? 'bg-red/70' : 'bg-amber/70'}`}
                      style={{ width: `${Math.max(2, w.remaining_pct)}%` }}
                    />
                  </div>
                  {w.resets_at && <p className="text-[11px] text-dim">{t('usage.limits_resets')}: {formatTimestamp(w.resets_at, locale)}</p>}
                </div>
              ))}
              {a.provider_exhausted && (
                <p data-testid={`limits-exhausted-${a.account_id}`} className="mb-2 rounded border border-red/40 bg-red/10 px-2 py-1 text-[11px] text-red">
                  {t('usage.limits_exhausted')}
                </p>
              )}
              {a.provider_balance?.remaining_usd != null && (
                <p className="mb-2 text-[12px] text-green">
                  {t('usage.limits_provider_balance')}: {a.provider_balance.remaining_usd < 0 ? '-' : ''}${Math.abs(a.provider_balance.remaining_usd).toFixed(2)}
                </p>
              )}
              {a.provider_balance?.remaining_text && (
                <p className="mb-2 text-[12px] text-green">
                  {t('usage.limits_provider_balance')}: {a.provider_balance.remaining_text} {a.provider_balance.currency}
                </p>
              )}
              {(a.provider_balance?.windows ?? []).map((w) => (
                <div key={w.name} className="mb-2">
                  <div className="flex justify-between text-[11px] text-muted">
                    <span>{w.name}</span>
                    <span>
                      {w.used_pct}% · {t('usage.limits_remaining')}: {w.remaining_pct}%
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded bg-panel">
                    <div className={`h-full ${w.remaining_pct <= 5 ? 'bg-red/70' : 'bg-cyan/70'}`} style={{ width: `${Math.max(2, w.remaining_pct)}%` }} />
                  </div>
                </div>
              ))}
              {a.caps.map((c) => (
                <div key={c.kind} className="mb-2">
                  <div className="flex justify-between text-[11px] text-muted">
                    <span>
                      {c.kind} <span className="text-dim">({t('usage.limits_cap_local')})</span>
                    </span>
                    <span>
                      {formatNumber(c.used, locale)} / {formatNumber(c.limit, locale)} · {t('usage.limits_remaining')}: {formatNumber(c.remaining, locale)}
                    </span>
                  </div>
                  <div className="h-2 w-full overflow-hidden rounded bg-panel">
                    <div
                      className={`h-full ${c.remaining === 0 ? 'bg-red/70' : 'bg-cyan/70'}`}
                      style={{ width: `${Math.min(100, (c.used / Math.max(1, c.limit)) * 100)}%` }}
                    />
                  </div>
                </div>
              ))}
              {a.kind === 'oauth_subscription' && !a.plan_windows && a.provider !== 'claude-cli' && (
                <p className="text-[11px] text-dim">{t('usage.limits_plan_unknown')}</p>
              )}
            </div>
          ))}
        </div>
      </Card>
      <Card title={t('usage.events')}>
        {eventsQ.isLoading && <Loading />}
        {eventsQ.isError && <ErrorBox message={String(eventsQ.error)} />}
        {eventsQ.data && eventsQ.data.rows.length === 0 && <p className="text-muted">{t('usage.no_events')}</p>}
        {eventsQ.data && eventsQ.data.rows.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full text-[13px]">
              <thead>
                <tr className="border-b border-edge text-[11px] uppercase tracking-wider text-dim">
                  <th className="py-2 pe-3 text-start">{t('usage.col_ts')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_account')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_pool')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_model')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_status')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_chain')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.cost')}</th>
                  <th className="py-2 pe-3 text-start">{t('usage.col_latency')}</th>
                </tr>
              </thead>
              <tbody>
                {eventsQ.data.rows.map((ev, i) => (
                  <tr key={`${ev.ts}-${i}`} data-testid="usage-event" className="border-b border-edge/60">
                    <td className="py-2 pe-3 text-muted">{formatTimestamp(ev.ts, locale)}</td>
                    <td className="py-2 pe-3 text-fg">{ev.account_label}</td>
                    <td className="py-2 pe-3 text-muted">{ev.pool}</td>
                    <td className="py-2 pe-3 text-muted">{ev.requested_model}</td>
                    <td className="py-2 pe-3">
                      <span
                        data-testid={`event-status-${ev.status}`}
                        className={`border px-1.5 py-0.5 text-[11px] uppercase ${
                          ev.status === 'ok'
                            ? 'border-green/40 text-green'
                            : ev.status === 'reused'
                              ? 'border-cyan/40 text-cyan'
                              : ev.status === 'failover'
                                ? 'border-amber/40 text-amber'
                                : 'border-red/50 text-red'
                        }`}
                      >
                        {ev.status}
                        {ev.estimated && (
                          <span className="ms-1 border border-dim/50 px-1 text-dim" title="estimated">
                            E
                          </span>
                        )}
                      </span>
                    </td>
                    <td className="py-2 pe-3 text-muted">{ev.failover_chain}</td>
                    <td className="py-2 pe-3 text-fg">{formatCostMicros(ev.cost_micros, locale)}</td>
                    <td className="py-2 pe-3 text-muted">{formatNumber(ev.latency_ms, locale)}ms</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  )
}
