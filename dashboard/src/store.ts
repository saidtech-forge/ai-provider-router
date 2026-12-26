import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import type { Locale } from './types'

export type PageId =
  | 'status'
  | 'accounts'
  | 'catalog'
  | 'pools'
  | 'groups'
  | 'usage'
  | 'memory'
  | 'notifications'
  | 'clients'
  | 'settings'

interface UIState {
  locale: Locale
  page: PageId
  setLocale: (locale: Locale) => void
  setPage: (page: PageId) => void
}

const pageIds: PageId[] = [
  'status',
  'accounts',
  'catalog',
  'pools',
  'groups',
  'usage',
  'memory',
  'notifications',
  'clients',
  'settings',
]

function pageFromHash(): PageId {
  if (typeof window === 'undefined') return 'status'
  const h = window.location.hash.replace(/^#\/?/, '')
  return pageIds.includes(h as PageId) ? (h as PageId) : 'status'
}

export const useUI = create<UIState>()(
  persist(
    (set) => ({
      locale: 'en',
      page: pageFromHash(),
      setLocale: (locale) => set({ locale }),
      setPage: (page) => {
        window.location.hash = `#/${page}`
        set({ page })
      },
    }),
    {
      name: 'aiswap-ui',
      partialize: (s) => ({ locale: s.locale }) as UIState,
    },
  ),
)
