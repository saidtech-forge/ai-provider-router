import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { api } from '../api'
import { btn, Card, ErrorBox, inputCls, labelCls, Loading, PageHeader } from '../components/ui'
import { type MsgKey, useT } from '../i18n'
import type { CatalogModel } from '../types'

interface ModelRow {
  modelId: string
  providers: string[]
  pinned: boolean
  priceIn: number | null
  priceOut: number | null
  context: number | null
  capabilities: string[]
  description: string
}

type SortKey = 'model' | 'priceIn' | 'priceOut' | 'context' | 'providers'

const CAPS = ['reasoning', 'tools', 'vision', 'pdf', 'structured', 'web_search', 'audio'] as const

const usdPerMillion = (micros: number): string => {
  const usd = micros / 1_000_000
  return `$${usd >= 1 ? usd.toFixed(2) : usd.toPrecision(2)}`.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')
}

const tokens = (n: number | null): string =>
  n === null ? '—' : n >= 1_000_000 ? `${+(n / 1_000_000).toFixed(1)}M` : n >= 1000 ? `${Math.round(n / 1000)}K` : String(n)

function merge(rows: CatalogModel[], pinned: Set<string>): ModelRow[] {
  const byModel = new Map<string, ModelRow>()
  for (const m of rows) {
    const row = byModel.get(m.model_id) ?? {
      modelId: m.model_id,
      providers: [],
      pinned: pinned.has(m.model_id),
      priceIn: null,
      priceOut: null,
      context: null,
      capabilities: [],
      description: '',
    }
    row.providers.push(m.provider)
    if (m.price_in_micros !== null && m.price_in_micros !== undefined && (row.priceIn === null || m.price_in_micros < row.priceIn)) {
      row.priceIn = m.price_in_micros
      row.priceOut = m.price_out_micros ?? null
    }
    if (m.context_window && (row.context === null || m.context_window > row.context)) row.context = m.context_window
    row.capabilities = [...new Set([...row.capabilities, ...(m.capabilities ?? [])])]
    if (!row.description && m.description) row.description = m.description
    byModel.set(m.model_id, row)
  }
  return [...byModel.values()]
}

/** Sort order; unknown numbers always go last, whichever direction is chosen. */
function compare(a: ModelRow, b: ModelRow, key: SortKey, desc: boolean): number {
  const dir = desc ? -1 : 1
  const numbers = (x: number | null, y: number | null) =>
    x === null ? (y === null ? 0 : 1) : y === null ? -1 : dir * (x - y)
  switch (key) {
    case 'priceIn':
      return numbers(a.priceIn, b.priceIn)
    case 'priceOut':
      return numbers(a.priceOut, b.priceOut)
    case 'context':
      return numbers(a.context, b.context)
    case 'providers':
      return dir * (a.providers.length - b.providers.length)
    default:
      return dir * a.modelId.localeCompare(b.modelId)
  }
}

export function Catalog() {
  const t = useT()
  const qc = useQueryClient()
  const [provider, setProvider] = useState('')
  const [search, setSearch] = useState('')
  const [capability, setCapability] = useState('')
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'model', desc: false })

  const catalogQ = useQuery({ queryKey: ['catalog'], queryFn: api.catalog })
  const poolsQ = useQuery({ queryKey: ['pools'], queryFn: api.pools })

  const pin = useMutation({
    mutationFn: (modelId: string) => api.poolFromModel(modelId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['pools'] })
    },
  })

  const { rows, providers } = useMemo(() => {
    const pinned = new Set((poolsQ.data ?? []).map((p) => p.group_name))
    const live = (catalogQ.data ?? []).filter((m) => m.status !== 'retired')
    return { rows: merge(live, pinned), providers: [...new Set(live.map((m) => m.provider))].sort() }
  }, [catalogQ.data, poolsQ.data])

  if (catalogQ.isLoading) return <Loading />
  if (catalogQ.isError) return <ErrorBox message={String(catalogQ.error)} onRetry={() => catalogQ.refetch()} />

  const needle = search.trim().toLowerCase()
  const shown = rows
    .filter(
      (r) =>
        (!provider || r.providers.includes(provider)) &&
        (!capability || r.capabilities.includes(capability)) &&
        (!needle || r.modelId.toLowerCase().includes(needle) || r.description.toLowerCase().includes(needle)),
    )
    .sort((a, b) => compare(a, b, sort.key, sort.desc))

  const header = (key: SortKey, label: MsgKey) => (
    <th className="py-2 pe-3 text-start">
      <button
        type="button"
        data-testid={`sort-${key}`}
        className="uppercase tracking-wider hover:text-fg"
        onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : false }))}
      >
        {t(label)}
        {sort.key === key ? (sort.desc ? ' ▼' : ' ▲') : ''}
      </button>
    </th>
  )

  const bestFor = (r: ModelRow): string =>
    r.description ||
    [r.capabilities.includes('reasoning') ? t('catalog.best_reasoning') : '', r.capabilities.includes('tools') ? t('catalog.best_agents') : '', r.capabilities.includes('vision') ? t('catalog.best_images') : '', r.context !== null && r.context >= 500_000 ? t('catalog.best_long') : '']
      .filter(Boolean)
      .join(', ') ||
    '—'

  return (
    <div>
      <PageHeader title={t('catalog.title')} subtitle={t('catalog.subtitle')} />
      <p data-testid="catalog-auto-note" className="mb-4 text-[12px] text-muted">
        {t('pools.auto_note')}
      </p>
      <div className="mb-3 grid gap-3 sm:grid-cols-4">
        <div>
          <label className={labelCls} htmlFor="catalog-provider">
            {t('catalog.provider')}
          </label>
          <select
            id="catalog-provider"
            data-testid="catalog-provider"
            className={inputCls}
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
          >
            <option value="">{t('catalog.all_providers')}</option>
            {providers.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="catalog-capability">
            {t('catalog.capability')}
          </label>
          <select
            id="catalog-capability"
            data-testid="catalog-capability"
            className={inputCls}
            value={capability}
            onChange={(e) => setCapability(e.target.value)}
          >
            <option value="">{t('catalog.any_capability')}</option>
            {CAPS.map((c) => (
              <option key={c} value={c}>
                {t(`cap_tag.${c}` as MsgKey)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="catalog-search">
            {t('catalog.search')}
          </label>
          <input
            id="catalog-search"
            data-testid="catalog-search"
            className={inputCls}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <div className="flex items-end pb-2 text-muted" data-testid="catalog-count">
          {shown.length} {t('catalog.models')}
        </div>
      </div>
      <Card>
        {shown.length === 0 ? (
          <p className="text-muted">{t('catalog.empty')}</p>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-start text-[13px]">
              <thead>
                <tr className="border-b border-edge text-start text-[11px] uppercase tracking-wider text-dim">
                  {header('model', 'catalog.col_model')}
                  {header('providers', 'catalog.col_providers')}
                  {header('priceIn', 'catalog.col_price_in')}
                  {header('priceOut', 'catalog.col_price_out')}
                  {header('context', 'catalog.col_context')}
                  <th className="py-2 pe-3 text-start">{t('catalog.col_thinking')}</th>
                  <th className="py-2 pe-3 text-start">{t('catalog.col_capabilities')}</th>
                  <th className="py-2 pe-3 text-start">{t('catalog.col_best_for')}</th>
                  <th className="py-2 pe-3 text-start">{t('catalog.col_routing')}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((r) => (
                  <tr key={r.modelId} data-testid="catalog-row" className="border-b border-edge/60 align-top">
                    <td className="py-2 pe-3 text-fg">{r.modelId}</td>
                    <td className="py-2 pe-3 text-muted">{r.providers.join(', ')}</td>
                    <td data-testid={`price-in-${r.modelId}`} className="py-2 pe-3 text-muted">
                      {r.priceIn === null ? t('catalog.price_unknown') : r.priceIn === 0 && !r.priceOut ? t('catalog.price_free') : usdPerMillion(r.priceIn)}
                    </td>
                    <td data-testid={`price-out-${r.modelId}`} className="py-2 pe-3 text-muted">
                      {r.priceOut === null ? (r.priceIn === 0 ? t('catalog.price_free') : '—') : r.priceIn === 0 && !r.priceOut ? t('catalog.price_free') : usdPerMillion(r.priceOut)}
                    </td>
                    <td data-testid={`context-${r.modelId}`} className="py-2 pe-3 text-muted">
                      {tokens(r.context)}
                    </td>
                    <td data-testid={`thinking-${r.modelId}`} className={`py-2 pe-3 ${r.capabilities.includes('reasoning') ? 'text-green' : 'text-dim'}`}>
                      {r.capabilities.includes('reasoning') ? t('catalog.thinking_yes') : '—'}
                    </td>
                    <td data-testid={`caps-${r.modelId}`} className="py-2 pe-3">
                      <div className="flex flex-wrap gap-1">
                        {r.capabilities
                          .filter((c) => c !== 'reasoning')
                          .map((c) => (
                            <span key={c} className="border border-edge px-1 text-[11px] text-muted">
                              {t(`cap_tag.${c}` as MsgKey)}
                            </span>
                          ))}
                      </div>
                    </td>
                    <td data-testid={`best-${r.modelId}`} className="max-w-[280px] py-2 pe-3 text-[12px] text-muted">
                      {bestFor(r)}
                    </td>
                    <td className="py-2 pe-3">
                      {r.pinned ? (
                        <span className="text-green">{t('catalog.pinned')}</span>
                      ) : (
                        <button
                          type="button"
                          className={btn}
                          data-testid={`pin-${r.modelId}`}
                          disabled={pin.isPending}
                          onClick={() => pin.mutate(r.modelId)}
                        >
                          + {t('pools.suggested_add')}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {pin.isError && (
          <p role="alert" className="mt-2 text-red">
            {t('common.action_failed')}: {String(pin.error)}
          </p>
        )}
      </Card>
    </div>
  )
}
