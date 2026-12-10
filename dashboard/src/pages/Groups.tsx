import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { btn, btnDanger, Card, ErrorBox, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'
import type { GroupSuggestion, ModelGroup } from '../types'

function entriesOf(group: ModelGroup | GroupSuggestion): { account_id: number | string; model_id: string }[] {
  return group.entries.map((entry) => ({ account_id: entry.account_id, model_id: entry.model_id }))
}

export function Groups() {
  const t = useT()
  const qc = useQueryClient()
  const groupsQ = useQuery({ queryKey: ['groups'], queryFn: api.groups })
  const suggestQ = useQuery({ queryKey: ['group-suggestions'], queryFn: api.groupSuggestions })

  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ['groups'] })
    void qc.invalidateQueries({ queryKey: ['group-suggestions'] })
    void qc.invalidateQueries({ queryKey: ['pools'] })
    void qc.invalidateQueries({ queryKey: ['catalog'] })
  }

  const save = useMutation({
    mutationFn: (body: { name: string; aliases: string[]; entries: { account_id: number | string; model_id: string }[] }) =>
      api.saveGroup(body),
    onSuccess: refresh,
  })
  const remove = useMutation({ mutationFn: (name: string) => api.deleteGroup(name), onSuccess: refresh })

  if (groupsQ.isLoading || suggestQ.isLoading) return <Loading />
  if (groupsQ.isError || suggestQ.isError)
    return <ErrorBox message={String(groupsQ.error ?? suggestQ.error)} onRetry={() => void refresh()} />

  const groups = groupsQ.data ?? []
  const suggestions = suggestQ.data ?? []

  function move(group: ModelGroup, index: number, step: -1 | 1) {
    const entries = entriesOf(group)
    const target = index + step
    if (target < 0 || target >= entries.length) return
    ;[entries[index], entries[target]] = [entries[target], entries[index]]
    save.mutate({ name: group.name, aliases: group.aliases, entries })
  }

  return (
    <div>
      <PageHeader title={t('groups.title')} subtitle={t('groups.subtitle')} />

      <Card title={t('groups.suggestions')} className="mb-4">
        {suggestions.length === 0 ? (
          <p className="text-muted">{t('groups.no_suggestions')}</p>
        ) : (
          <ul className="space-y-3">
            {suggestions.map((offer) => (
              <li key={offer.name} data-testid={`suggestion-${offer.name}`} className="border border-cyan/30 bg-panel2 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-semibold text-fg">{offer.name}</span>
                    <span className="ms-2 text-[12px] text-muted">
                      {t('groups.aliases')}: {offer.aliases.join(', ') || '—'}
                    </span>
                  </div>
                  <button
                    type="button"
                    className={btn}
                    data-testid={`approve-${offer.name}`}
                    disabled={save.isPending}
                    onClick={() =>
                      save.mutate({ name: offer.name, aliases: offer.aliases, entries: entriesOf(offer) })
                    }
                  >
                    {t('groups.approve')}
                  </button>
                </div>
                <p data-testid={`suggestion-order-${offer.name}`} className="mt-2 text-[12px] text-muted">
                  {offer.entries.map((entry) => `${entry.account_label}: ${entry.model_id}`).join(' → ')}
                </p>
              </li>
            ))}
          </ul>
        )}
      </Card>

      {groups.length === 0 ? (
        <Card>
          <p className="text-muted">{t('groups.empty')}</p>
        </Card>
      ) : (
        <ul className="space-y-3">
          {groups.map((group) => (
            <li key={group.name} data-testid={`group-${group.name}`} className="border border-edge bg-panel p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="font-semibold text-fg">{group.name}</span>
                  <span className="ms-2 text-[12px] text-muted">
                    {t('groups.aliases')}: {group.aliases.join(', ')}
                  </span>
                </div>
                <button
                  type="button"
                  className={btnDanger}
                  data-testid={`remove-group-${group.name}`}
                  disabled={remove.isPending}
                  onClick={() => remove.mutate(group.name)}
                >
                  {t('groups.remove')}
                </button>
              </div>
              <ol className="mt-3 space-y-1">
                {group.entries.map((entry, index) => (
                  <li
                    key={`${entry.account_id}:${entry.model_id}`}
                    data-testid={`group-entry-${group.name}-${index}`}
                    className="flex items-center justify-between border border-edge bg-panel2 px-3 py-1.5 text-[12px]"
                  >
                    <span className="text-fg">
                      {index + 1}. {entry.account_label} · {entry.model_id}
                    </span>
                    <span className="flex gap-1">
                      <button
                        type="button"
                        className={btn}
                        aria-label={t('groups.up')}
                        data-testid={`up-${group.name}-${index}`}
                        disabled={index === 0 || save.isPending}
                        onClick={() => move(group, index, -1)}
                      >
                        ↑
                      </button>
                      <button
                        type="button"
                        className={btn}
                        aria-label={t('groups.down')}
                        data-testid={`down-${group.name}-${index}`}
                        disabled={index === group.entries.length - 1 || save.isPending}
                        onClick={() => move(group, index, 1)}
                      >
                        ↓
                      </button>
                    </span>
                  </li>
                ))}
              </ol>
            </li>
          ))}
        </ul>
      )}
      {(save.isError || remove.isError) && (
        <p role="alert" className="mt-3 text-red">
          {String(save.error ?? remove.error)}
        </p>
      )}
      <p className="mt-4 text-[12px] text-dim">{t('groups.cli_hint')}</p>
    </div>
  )
}
