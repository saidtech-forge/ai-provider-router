import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../api'
import { btn, btnDanger, Card, ErrorBox, Loading, PageHeader, StateBadge } from '../components/ui'
import { useT } from '../i18n'
import type { Pool, PoolEntry } from '../types'

function reorder(entries: PoolEntry[], index: number, delta: -1 | 1): PoolEntry[] {
  const target = index + delta
  if (target < 0 || target >= entries.length) return entries
  const next = [...entries]
  const [moved] = next.splice(index, 1)
  next.splice(target, 0, moved)
  return next.map((e, i) => ({ ...e, position: i + 1 }))
}

function TestResults({ results, accountLabels }: { results: { account_id: string; ok: boolean; latency_ms: number; detail: string }[]; accountLabels: Map<string, string> }) {
  const t = useT()
  return (
    <div data-testid="pool-test-results" className="mt-3 border border-edge">
      <div className="border-b border-edge px-3 py-1.5 text-[11px] uppercase tracking-wider text-dim">
        {t('pools.test_results')}
      </div>
      <ul>
        {results.map((r) => (
          <li key={r.account_id} className="flex items-center justify-between gap-3 px-3 py-1.5">
            <span className="text-fg">{accountLabels.get(r.account_id) ?? r.account_id}</span>
            <span className="flex items-center gap-3">
              <span className="text-muted">{r.detail}</span>
              <span className={r.ok ? 'text-green' : 'text-red'}>
                {r.ok ? `${t('pools.result_ok')} · ${r.latency_ms}ms` : t('pools.result_fail')}
              </span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function Pools() {
  const t = useT()
  const qc = useQueryClient()
  const [selected, setSelected] = useState<string | null>(null)
  const [entries, setEntries] = useState<PoolEntry[]>([])
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [savedAt, setSavedAt] = useState(0)

  const poolsQ = useQuery({ queryKey: ['pools'], queryFn: api.pools })
  const pools = poolsQ.data ?? []
  const active: Pool | undefined = pools.find((p) => p.group_name === (selected ?? pools[0]?.group_name))

  useEffect(() => {
    if (active) setEntries(active.entries)
  }, [active])

  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ['pools'] })
  }

  const put = useMutation({
    mutationFn: () =>
      api.putPool(
        (active as Pool).group_name,
        entries.map((e) => ({ account_id: e.account_id, position: e.position, preferred: e.preferred })),
      ),
    onSuccess: () => {
      invalidate()
      setSavedAt(Date.now())
    },
  })

  const test = useMutation({ mutationFn: () => api.testPool((active as Pool).group_name) })

  const del = useMutation({
    mutationFn: () => api.deletePool((active as Pool).group_name),
    onSuccess: () => {
      setSelected(null)
      setConfirmDelete(false)
      invalidate()
    },
  })

  const mapModel = useMutation({
    mutationFn: (modelId: string) => api.poolFromModel(modelId),
    onSuccess: (_result, modelId) => {
      invalidate()
      setSelected(modelId)
    },
  })

  if (poolsQ.isLoading) return <Loading />
  if (poolsQ.isError) return <ErrorBox message={String(poolsQ.error)} onRetry={() => poolsQ.refetch()} />

  const labels = new Map(
    pools.flatMap((p) => p.entries.map((e) => [e.account_id, e.label] as const)),
  )

  return (
    <div>
      <PageHeader title={t('pools.title')} subtitle={t('pools.subtitle')} />
      <p data-testid="pools-auto-note" className="mb-4 text-[12px] text-muted">
        {t('pools.auto_note')}
      </p>
      {pools.length === 0 ? (
        <Card>
          <p className="text-muted">{t('pools.no_pools')}</p>
        </Card>
      ) : (
        <div className="grid gap-4 lg:grid-cols-4">
          <Card className="lg:col-span-1">
            <ul className="space-y-1">
              {pools.map((p) => (
                <li key={p.group_name}>
                  <button
                    type="button"
                    data-testid={`pool-tab-${p.group_name}`}
                    onClick={() => setSelected(p.group_name)}
                    aria-current={active?.group_name === p.group_name ? 'true' : undefined}
                    className={`w-full px-3 py-2 text-start transition-colors hover:text-cyan ${
                      active?.group_name === p.group_name
                        ? 'border-s-2 border-cyan bg-panel2 text-cyan'
                        : 'border-s-2 border-transparent text-muted'
                    }`}
                  >
                    <div className="text-fg">{p.group_name}</div>
                    <div className="text-[11px] text-dim">
                      {p.entries.length} {t('pools.entries').toLowerCase()}
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          </Card>

          <div className="space-y-4 lg:col-span-3">
            {active && (
              <>
                <Card title={`${t('pools.entries')} — ${active.group_name}`}>
                  {entries.length === 0 ? (
                    <p className="text-muted">{t('pools.empty_entries')}</p>
                  ) : (
                    <ul className="space-y-2">
                      {entries.map((e, i) => (
                        <li
                          key={e.account_id}
                          data-testid="pool-entry"
                          className="flex flex-wrap items-center justify-between gap-2 border border-edge bg-panel2 px-3 py-2"
                        >
                          <span className="flex items-center gap-3">
                            <span className="w-6 text-center text-dim">{e.position}</span>
                            <button
                              type="button"
                              aria-pressed={e.preferred}
                              aria-label={`${t('pools.preferred_toggle')} ${e.label}`}
                              data-testid={`prefer-${e.account_id}`}
                              onClick={() =>
                                setEntries((es) =>
                                  es.map((x) => (x.account_id === e.account_id ? { ...x, preferred: !x.preferred } : { ...x, preferred: false })),
                                )
                              }
                              className={e.preferred ? 'text-amber' : 'text-dim hover:text-amber'}
                            >
                              {e.preferred ? '★' : '☆'}
                            </button>
                            <span className="text-fg">{e.label}</span>
                            <span className="text-dim">{e.display_provider || e.provider}</span>
                            <StateBadge state={e.state} />
                          </span>
                          <span className="flex items-center gap-1">
                            <button
                              type="button"
                              className={btn}
                              data-testid={`up-${e.account_id}`}
                              aria-label={`${t('pools.move_up')} ${e.label}`}
                              disabled={i === 0}
                              onClick={() => setEntries((es) => reorder(es, i, -1))}
                            >
                              ↑
                            </button>
                            <button
                              type="button"
                              className={btn}
                              data-testid={`down-${e.account_id}`}
                              aria-label={`${t('pools.move_down')} ${e.label}`}
                              disabled={i === entries.length - 1}
                              onClick={() => setEntries((es) => reorder(es, i, 1))}
                            >
                              ↓
                            </button>
                            <button
                              type="button"
                              className={btnDanger}
                              aria-label={`${t('pools.remove_entry')} ${e.label}`}
                              onClick={() => setEntries((es) => es.filter((x) => x.account_id !== e.account_id).map((x, j) => ({ ...x, position: j + 1 })))}
                            >
                              ×
                            </button>
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                  <div className="mt-4 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      data-testid="save-order"
                      className={btn}
                      disabled={put.isPending}
                      onClick={() => put.mutate()}
                    >
                      {t('pools.save_order')}
                    </button>
                    <button
                      type="button"
                      data-testid="test-chain"
                      className={btn}
                      disabled={test.isPending}
                      onClick={() => test.mutate()}
                    >
                      {t('pools.test_chain')}
                    </button>
                    <button
                      type="button"
                      data-testid="delete-pool"
                      className={btnDanger}
                      onClick={() => setConfirmDelete(true)}
                    >
                      {t('pools.delete_group')}
                    </button>
                    {savedAt > 0 && put.isSuccess && (
                      <span data-testid="save-ok" className="text-green">
                        ✓ {t('common.save')}
                      </span>
                    )}
                    {put.isError && (
                      <span role="alert" className="text-red">
                        {t('common.action_failed')}: {String(put.error)}
                      </span>
                    )}
                  </div>
                  {confirmDelete && (
                    <div className="mt-3 flex items-center gap-2 border border-red/50 bg-red/5 p-3">
                      <span className="text-red">{t('pools.delete_group_confirm')}</span>
                      <button type="button" className={btn} onClick={() => setConfirmDelete(false)}>
                        {t('common.cancel')}
                      </button>
                      <button type="button" className={btnDanger} data-testid="delete-pool-confirm" onClick={() => del.mutate()}>
                        {t('common.delete')}
                      </button>
                    </div>
                  )}
                  {test.data && <TestResults results={test.data.results} accountLabels={labels} />}
                </Card>

                <Card title={t('pools.suggestions')}>
                  {active.suggestions.length === 0 ? (
                    <p className="text-muted">{t('common.none')}</p>
                  ) : (
                    <ul className="space-y-2">
                      {active.suggestions.map((s) => (
                        <li
                          key={s.model_id}
                          className="flex items-center justify-between border border-edge bg-panel2 px-3 py-2"
                        >
                          <span className="text-muted">
                            <span className="text-fg">{s.model_id}</span> · {s.providers.join(', ')}
                          </span>
                          <button
                            type="button"
                            className={btn}
                            data-testid={`add-suggestion-${s.model_id}`}
                            disabled={mapModel.isPending}
                            onClick={() => mapModel.mutate(s.model_id)}
                          >
                            + {t('pools.suggested_add')}
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                  {mapModel.isError && (
                    <p role="alert" className="mt-2 text-red">
                      {t('common.action_failed')}: {String(mapModel.error)}
                    </p>
                  )}
                </Card>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
