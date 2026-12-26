import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import { btn, Card, ErrorBox, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'
import { formatTimestamp } from '../lib/format'
import { useUI } from '../store'
import type { Notification } from '../types'

const kindStyles: Record<Notification['kind'], string> = {
  failover: 'border-amber/40 text-amber',
  cooldown: 'border-amber/40 text-amber',
  quota: 'border-red/50 text-red',
  health: 'border-red/50 text-red',
  catalog: 'border-cyan/40 text-cyan',
}

export function Notifications() {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const qc = useQueryClient()

  const q = useQuery({ queryKey: ['notifications'], queryFn: api.notifications })

  const read = useMutation({
    mutationFn: (ids: string[]) => api.readNotifications(ids),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['notifications'] }),
  })

  if (q.isLoading) return <Loading />
  if (q.isError) return <ErrorBox message={String(q.error)} onRetry={() => q.refetch()} />
  const rows = q.data ?? []
  const unread = rows.filter((r) => !r.read)

  return (
    <div>
      <PageHeader
        title={t('notifs.title')}
        subtitle={t('notifs.subtitle')}
        actions={
          unread.length > 0 ? (
            <button
              type="button"
              data-testid="mark-all"
              className={btn}
              disabled={read.isPending}
              onClick={() => read.mutate(unread.map((u) => u.id))}
            >
              {t('notifs.mark_all')} ({unread.length})
            </button>
          ) : undefined
        }
      />
      {rows.length === 0 ? (
        <Card>
          <p className="text-muted">{t('notifs.empty')}</p>
        </Card>
      ) : (
        <ul className="space-y-2">
          {rows.map((n) => (
            <li
              key={n.id}
              data-testid="notification"
              data-read={n.read}
              className={`flex flex-wrap items-start justify-between gap-3 border px-4 py-3 ${
                n.read ? 'border-edge bg-panel' : 'border-cyan/40 bg-panel2'
              }`}
            >
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <span className={`border px-1.5 py-0.5 text-[11px] uppercase ${kindStyles[n.kind]}`}>{n.kind}</span>
                  <span className={`font-semibold ${n.read ? 'text-muted' : 'text-fg'}`}>{n.title}</span>
                  {!n.read && (
                    <span data-testid="notif-unread-dot" className="inline-block h-1.5 w-1.5 rounded-full bg-cyan" />
                  )}
                </div>
                <p className="mt-1 text-[12px] text-muted">{n.detail}</p>
                <p className="mt-1 text-[11px] text-dim">{formatTimestamp(n.ts, locale)}</p>
              </div>
              {!n.read && (
                <button
                  type="button"
                  className={btn}
                  data-testid={`mark-read-${n.id}`}
                  disabled={read.isPending}
                  onClick={() => read.mutate([n.id])}
                >
                  {t('notifs.mark_read')}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
