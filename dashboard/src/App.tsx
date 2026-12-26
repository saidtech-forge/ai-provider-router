import { useEffect } from 'react'
import { Layout, useDocumentDirection } from './components/Layout'
import { Accounts } from './pages/Accounts'
import { Catalog } from './pages/Catalog'
import { Groups } from './pages/Groups'
import { Clients } from './pages/Clients'
import { Memory } from './pages/Memory'
import { Notifications } from './pages/Notifications'
import { Pools } from './pages/Pools'
import { Settings } from './pages/Settings'
import { Status } from './pages/Status'
import { Usage } from './pages/Usage'
import { useUI } from './store'

function ActivePage() {
  const page = useUI((s) => s.page)
  switch (page) {
    case 'accounts':
      return <Accounts />
    case 'catalog':
      return <Catalog />
    case 'pools':
      return <Pools />
    case 'groups':
      return <Groups />
    case 'usage':
      return <Usage />
    case 'memory':
      return <Memory />
    case 'notifications':
      return <Notifications />
    case 'clients':
      return <Clients />
    case 'settings':
      return <Settings />
    default:
      return <Status />
  }
}

export function App() {
  useDocumentDirection()
  const setPage = useUI((s) => s.setPage)
  useEffect(() => {
    const onHash = () => setPage(useUI.getState().page)
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [setPage])
  return (
    <Layout>
      <ActivePage />
    </Layout>
  )
}
