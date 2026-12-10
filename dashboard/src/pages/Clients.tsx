import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { api, getToken } from '../api'
import { btn, Card, ErrorBox, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'

/** The real proxy token makes the snippet pastable as it is; without one the placeholder stays. */
function withToken(config: string): string {
  const token = getToken()
  return token ? config.replaceAll('<proxy token>', token) : config
}

function CopyButton({ tool, text }: { tool: string; text: string }) {
  const t = useT()
  const [copied, setCopied] = useState(false)

  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      const area = document.createElement('textarea')
      area.value = text
      document.body.append(area)
      area.select()
      document.execCommand('copy')
      area.remove()
    }
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }

  return (
    <button type="button" className={btn} data-testid={`copy-${tool}`} onClick={() => void copy()}>
      {copied ? t('clients.copied') : t('clients.copy')}
    </button>
  )
}

export function Clients() {
  const t = useT()
  const q = useQuery({ queryKey: ['clients'], queryFn: api.clients })

  if (q.isLoading) return <Loading />
  if (q.isError) return <ErrorBox message={String(q.error)} onRetry={() => q.refetch()} />
  const data = q.data ?? { snippets: [], limitations: [] }

  return (
    <div>
      <PageHeader title={t('clients.title')} subtitle={t('clients.subtitle')} />
      <div className="space-y-4">
        {data.snippets.map((snippet) => {
          const text = withToken(snippet.config)
          return (
            <Card key={snippet.tool} title={snippet.tool}>
              <div className="flex flex-col gap-2 sm:flex-row sm:items-start">
                <pre
                  data-testid={`snippet-${snippet.tool}`}
                  className="min-w-0 flex-1 overflow-x-auto border border-edge bg-bg px-3 py-2 text-[12px] text-fg"
                >
                  {text}
                </pre>
                <CopyButton tool={snippet.tool} text={text} />
              </div>
            </Card>
          )
        })}
        <Card title={t('clients.limitations')}>
          <table className="w-full text-start text-[12px]">
            <tbody>
              {data.limitations.map((row) => (
                <tr key={row.app} data-testid="limitation" className="border-b border-edge/60 align-top">
                  <td className="py-1.5 pe-3 font-semibold text-fg">{row.app}</td>
                  <td className="py-1.5 pe-3 text-cyan">{row.status}</td>
                  <td className="py-1.5 text-muted">{row.note}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      </div>
    </div>
  )
}
