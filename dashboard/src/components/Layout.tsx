import { useQuery } from '@tanstack/react-query'
import { useEffect, type ReactNode } from 'react'
import { api } from '../api'
import { useT } from '../i18n'
import { useUI, type PageId } from '../store'

export function Layout({ children }: { children: ReactNode }) {
  const t = useT()
  const page = useUI((s) => s.page)
  const setPage = useUI((s) => s.setPage)
  const locale = useUI((s) => s.locale)
  const setLocale = useUI((s) => s.setLocale)

  const statusQ = useQuery({ queryKey: ['status'], queryFn: api.status, staleTime: 5_000 })
  const notifsQ = useQuery({
    queryKey: ['notifications'],
    queryFn: api.notifications,
    select: (n) => n.filter((x) => !x.read).length,
  })

  const items: { id: PageId; label: string }[] = [
    { id: 'status', label: t('nav.status') },
    { id: 'accounts', label: t('nav.accounts') },
    { id: 'catalog', label: t('nav.catalog') },
    { id: 'pools', label: t('nav.pools') },
    { id: 'groups', label: t('nav.groups') },
    { id: 'usage', label: t('nav.usage') },
    { id: 'memory', label: t('nav.memory') },
    { id: 'notifications', label: t('nav.notifications') },
    { id: 'clients', label: t('nav.clients') },
    { id: 'settings', label: t('nav.settings') },
  ]

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="flex shrink-0 flex-col border-edge bg-panel md:w-56 md:border-e">
        <div className="border-b border-edge px-4 py-4">
          <div className="text-base font-bold tracking-widest text-green">AI Provider Router</div>
          <div className="text-[11px] text-dim">{t('app.tagline')}</div>
          <div className="mt-2 flex items-center gap-2 text-[11px]">
            <span
              data-testid="proxy-dot"
              className={`inline-block h-2 w-2 rounded-full ${statusQ.data?.proxy_up ? 'bg-green' : 'bg-red'}`}
            />
            <span className={statusQ.data?.proxy_up ? 'text-green' : 'text-red'}>
              {statusQ.data?.proxy_up ? t('common.proxy_up') : t('common.proxy_down')}
            </span>
          </div>
        </div>
        <nav aria-label="main" className="flex flex-col p-2">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setPage(item.id)}
              aria-current={page === item.id ? 'page' : undefined}
              data-testid={`nav-${item.id}`}
              className={`flex items-center justify-between px-3 py-2 text-start transition-colors hover:text-cyan ${
                page === item.id ? 'border-s-2 border-cyan bg-panel2 text-cyan' : 'border-s-2 border-transparent text-muted'
              }`}
            >
              <span>{item.label}</span>
              {item.id === 'notifications' && (notifsQ.data ?? 0) > 0 && (
                <span
                  data-testid="unread-badge"
                  className="min-w-5 border border-amber/50 px-1 text-center text-[11px] text-amber"
                >
                  {notifsQ.data}
                </span>
              )}
            </button>
          ))}
        </nav>
        <div className="mt-auto flex gap-1 border-t border-edge p-3">
          {(['en', 'ar'] as const).map((l) => (
            <button
              key={l}
              type="button"
              onClick={() => setLocale(l)}
              aria-pressed={locale === l}
              data-testid={`lang-${l}`}
              className={`flex-1 border px-2 py-1 text-xs uppercase ${
                locale === l ? 'border-cyan text-cyan' : 'border-edge text-muted hover:text-fg'
              }`}
            >
              {l}
            </button>
          ))}
        </div>
      </aside>
      <main className="min-w-0 flex-1 p-6">{children}</main>
    </div>
  )
}

export function useDocumentDirection(): void {
  const locale = useUI((s) => s.locale)
  useEffect(() => {
    document.documentElement.lang = locale
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr'
  }, [locale])
}
