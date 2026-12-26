import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api, getToken } from '../api'
import { btn, btnDanger, Card, ErrorBox, Loading, PageHeader } from '../components/ui'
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
  const qc = useQueryClient()
  const q = useQuery({ queryKey: ['clients'], queryFn: api.clients })
  const [project, setProject] = useState('')
  const [result, setResult] = useState<{ tool: string; ok: boolean; detail: string } | null>(null)

  const apply = useMutation({
    mutationFn: ({ tool, folder }: { tool: string; folder?: string }) => api.configureTool(tool, folder),
    onSuccess: (res, input) => {
      setResult({ tool: input.tool, ok: res.ok, detail: res.detail })
      void qc.invalidateQueries({ queryKey: ['clients'] })
    },
    onError: (error, input) => setResult({ tool: input.tool, ok: false, detail: String(error) }),
  })
  const restore = useMutation({
    mutationFn: ({ tool, folder }: { tool: string; folder?: string }) => api.rollbackTool(tool, folder),
    onSuccess: (res, input) => {
      setResult({ tool: input.tool, ok: res.ok, detail: res.detail })
      void qc.invalidateQueries({ queryKey: ['clients'] })
    },
    onError: (error, input) => setResult({ tool: input.tool, ok: false, detail: String(error) }),
  })

  if (q.isLoading) return <Loading />
  if (q.isError) return <ErrorBox message={String(q.error)} onRetry={() => q.refetch()} />
  const data = q.data ?? { snippets: [], limitations: [] }
  const automatic = data.automatic ?? ['opencode', 'continue', 'claude-code']
  const busy = apply.isPending || restore.isPending

  return (
    <div>
      <PageHeader title={t('clients.title')} subtitle={t('clients.subtitle')} />

      <Card title={t('clients.auto_title')} className="mb-4">
        <p className="mb-2 text-[12px] text-muted">{t('clients.auto_note')}</p>
        <p data-testid="routed-only" className="mb-3 border border-amber/30 bg-amber/5 px-2 py-1 text-[12px] text-amber">
          {t('clients.routed_only')}
        </p>
        <div className="grid gap-3 md:grid-cols-2">
          {automatic.map((tool) => (
            <div key={tool} data-testid={`auto-${tool}`} className="border border-edge bg-panel2 p-3">
              <div className="font-semibold text-fg">{tool}</div>
              {tool === 'claude-code' && (
                <input
                  className="mt-2 w-full border border-edge bg-bg px-2 py-1 text-[12px] text-fg"
                  placeholder={t('clients.project')}
                  data-testid="project-claude-code"
                  value={project}
                  onChange={(event) => setProject(event.target.value)}
                />
              )}
              <div className="mt-2 flex flex-wrap gap-2">
                <button
                  type="button"
                  className={btn}
                  data-testid={`apply-${tool}`}
                  disabled={busy || (tool === 'claude-code' && !project.trim())}
                  onClick={() => apply.mutate({ tool, folder: tool === 'claude-code' ? project.trim() : undefined })}
                >
                  {apply.isPending ? t('clients.applying') : t('clients.apply')}
                </button>
                <button
                  type="button"
                  className={btnDanger}
                  data-testid={`restore-${tool}`}
                  disabled={busy || (tool === 'claude-code' && !project.trim())}
                  onClick={() => restore.mutate({ tool, folder: tool === 'claude-code' ? project.trim() : undefined })}
                >
                  {restore.isPending ? t('clients.restoring') : t('clients.restore')}
                </button>
              </div>
            </div>
          ))}
        </div>
        <div className="mt-3 flex flex-wrap items-center gap-3">
          <button
            type="button"
            className={btn}
            data-testid="apply-all"
            disabled={busy}
            onClick={() => apply.mutate({ tool: 'all' })}
          >
            {t('clients.apply')} all
          </button>
          <button
            type="button"
            className={btnDanger}
            data-testid="restore-all"
            disabled={busy}
            onClick={() => restore.mutate({ tool: 'all' })}
          >
            {t('clients.restore_all')}
          </button>
        </div>
        {result && (
          <p
            data-testid="configure-result"
            className={`mt-3 text-[12px] ${result.ok ? 'text-green' : 'text-red'}`}
            role={result.ok ? 'status' : 'alert'}
          >
            {result.tool} · {t('clients.result')}: {result.detail}
          </p>
        )}
      </Card>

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
