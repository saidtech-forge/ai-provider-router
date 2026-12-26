import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api'
import { Card } from '../components/ui'
import { useT } from '../i18n'

export function Memory() {
  const t = useT()
  const queryClient = useQueryClient()
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState<string | undefined>(undefined)

  const view = useQuery({
    queryKey: ['memory', search],
    queryFn: () => api.memory(search),
    refetchInterval: 15000,
  })
  const forget = useMutation({
    mutationFn: (q?: string) => api.forgetMemory(q),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['memory'] }),
  })

  const rows = view.data?.memories ?? []
  const counts = Object.entries(view.data?.counts ?? {})
    .map(([scope, n]) => `${scope}: ${n}`)
    .join(' · ')

  return (
    <div>
      <Card title={t('memory.title')}>
        <p className="mb-3 text-[12px] text-muted">{t('memory.note')}</p>
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <input
            data-testid="memory-query"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={t('memory.search_placeholder')}
            className="min-w-56 flex-1 rounded border border-edge bg-panel2 px-2 py-1 text-[13px] text-text outline-none focus:border-amber"
            onKeyDown={(e) => {
              if (e.key === 'Enter') setSearch(query || undefined)
            }}
          />
          <button
            data-testid="memory-search"
            onClick={() => setSearch(query || undefined)}
            className="rounded border border-edge bg-panel2 px-3 py-1 text-[13px] text-text hover:border-amber"
          >
            {t('memory.search')}
          </button>
          <button
            data-testid="memory-clear"
            onClick={() => forget.mutate(undefined)}
            className="rounded border border-red/40 bg-red/10 px-3 py-1 text-[13px] text-red hover:bg-red/20"
          >
            {t('memory.clear')}
          </button>
        </div>
        <p className="mb-2 text-[12px] text-muted">{counts || t('memory.empty_counts')}</p>
        {search !== undefined && (
          <button onClick={() => { setSearch(undefined); setQuery('') }} className="mb-2 text-[12px] text-amber hover:underline">
            {t('memory.show_all')}
          </button>
        )}
        <div data-testid="memory-list" className="grid gap-2">
          {rows.length === 0 && <p className="text-[13px] text-muted">{t('memory.empty')}</p>}
          {rows.map((m) => (
            <div key={m.id} className="flex items-start gap-2 border border-edge bg-panel2 p-2">
              <span className="rounded bg-amber/10 px-1.5 py-0.5 text-[11px] text-amber">{m.scope}</span>
              <span className="flex-1 text-[13px] text-text">{m.content}</span>
              <button
                onClick={() => forget.mutate(m.content.slice(0, 40))}
                className="text-[11px] text-muted hover:text-red"
                title={t('memory.forget')}
              >
                ✕
              </button>
            </div>
          ))}
        </div>
      </Card>
    </div>
  )
}
