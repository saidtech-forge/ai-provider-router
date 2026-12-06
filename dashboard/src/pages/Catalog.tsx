import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState } from 'react'
import { api } from '../api'
import { btn, Card, ErrorBox, inputCls, labelCls, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'

interface ModelRow {
  modelId: string
  providers: string[]
  pinned: boolean
  priceIn: number | null
  priceOut: number | null
}

const usdPerMillion = (micros: number): string => {
  const usd = micros / 1_000_000
  return `$${usd >= 1 ? usd.toFixed(2) : usd.toPrecision(2)}`.replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')
}

export function Catalog() {
  const t = useT()
  const qc = useQueryClient()
  const [provider, setProvider] = useState('')
  const [search, setSearch] = useState('')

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
    const byModel = new Map<string, ModelRow>()
    for (const m of live) {
      const row = byModel.get(m.model_id) ?? {
        modelId: m.model_id,
        providers: [],
        pinned: pinned.has(m.model_id),
        priceIn: null,
        priceOut: null,
      }
      row.providers.push(m.provider)
      if (row.priceIn === null && m.price_in_micros !== null && m.price_in_micros !== undefined) {
        row.priceIn = m.price_in_micros
        row.priceOut = m.price_out_micros ?? null
      }
      byModel.set(m.model_id, row)
    }
    return {
      rows: [...byModel.values()].sort((a, b) => a.modelId.localeCompare(b.modelId)),
      providers: [...new Set(live.map((m) => m.provider))].sort(),
    }
  }, [catalogQ.data, poolsQ.data])

  if (catalogQ.isLoading) return <Loading />
  if (catalogQ.isError) return <ErrorBox message={String(catalogQ.error)} onRetry={() => catalogQ.refetch()} />

  const needle = search.trim().toLowerCase()
  const shown = rows.filter(
    (r) => (!provider || r.providers.includes(provider)) && (!needle || r.modelId.toLowerCase().includes(needle)),
  )

  return (
    <div>
      <PageHeader title={t('catalog.title')} subtitle={t('catalog.subtitle')} />
      <p data-testid="catalog-auto-note" className="mb-4 text-[12px] text-muted">
        {t('pools.auto_note')}
      </p>
      <div className="mb-3 grid gap-3 sm:grid-cols-3">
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
          <table className="w-full text-start text-[13px]">
            <thead>
              <tr className="border-b border-edge text-start text-[11px] uppercase tracking-wider text-dim">
                <th className="py-2 pe-3 text-start">{t('catalog.col_model')}</th>
                <th className="py-2 pe-3 text-start">{t('catalog.col_providers')}</th>
                <th className="py-2 pe-3 text-start">{t('catalog.col_price')}</th>
                <th className="py-2 pe-3 text-start">{t('catalog.col_routing')}</th>
                <th className="py-2 pe-3 text-start" />
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.modelId} data-testid="catalog-row" className="border-b border-edge/60">
                  <td className="py-2 pe-3 text-fg">{r.modelId}</td>
                  <td className="py-2 pe-3 text-muted">{r.providers.join(', ')}</td>
                  <td data-testid={`price-${r.modelId}`} className="py-2 pe-3 text-muted">
                    {r.priceIn === null
                      ? t('catalog.price_unknown')
                      : r.priceIn === 0 && !r.priceOut
                        ? t('catalog.price_free')
                        : `${usdPerMillion(r.priceIn)} / ${r.priceOut === null ? '?' : usdPerMillion(r.priceOut)}`}
                  </td>
                  <td className={`py-2 pe-3 ${r.pinned ? 'text-green' : 'text-dim'}`}>
                    {r.pinned ? t('catalog.pinned') : t('catalog.auto')}
                  </td>
                  <td className="py-2 pe-3">
                    {!r.pinned && (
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
