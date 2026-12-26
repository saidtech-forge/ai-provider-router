import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api, getToken, hasBootToken, setToken } from '../api'
import { btn, Card, inputCls, labelCls, Loading, PageHeader } from '../components/ui'
import { useT } from '../i18n'
import { useUI } from '../store'
import type { Settings as SettingsData } from '../types'

function mask(token: string): string {
  if (!token) return '—'
  const tail = token.slice(-4)
  return `${'•'.repeat(Math.min(12, Math.max(4, token.length - 4)))}${tail}`
}

export function Settings() {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const setLocale = useUI((s) => s.setLocale)
  const qc = useQueryClient()

  const q = useQuery({ queryKey: ['settings'], queryFn: api.settings })
  const modelsQ = useQuery({ queryKey: ['catalog'], queryFn: api.catalog })

  const [form, setForm] = useState<SettingsData | null>(null)
  useEffect(() => {
    if (q.data) setForm(q.data)
  }, [q.data])

  const [tokenDraft, setTokenDraft] = useState('')
  const [copied, setCopied] = useState(false)
  const [savedFlash, setSavedFlash] = useState(false)

  const patch = useMutation({
    mutationFn: (body: Partial<SettingsData>) => api.patchSettings(body),
    onSuccess: (data) => {
      qc.setQueryData(['settings'], data)
      setForm(data)
      if (data.locale !== locale) setLocale(data.locale)
      setSavedFlash(true)
      setTimeout(() => setSavedFlash(false), 2000)
    },
  })

  if (q.isLoading || !form) return <Loading />
  const num = (v: string) => (v === '' ? 0 : Number(v))
  const models = [...new Set((modelsQ.data ?? []).map((m) => m.model_id))].sort()

  return (
    <div>
      <PageHeader title={t('settings.title')} subtitle={t('settings.subtitle')} />
      <div className="grid gap-4 lg:grid-cols-2">
        <Card title={t('settings.title')}>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault()
              patch.mutate({
                port: form.port,
                locale: form.locale,
                retention_days: form.retention_days,
                chain_depth: form.chain_depth,
                timeouts: form.timeouts,
                plan_web_tools: form.plan_web_tools,
                cache_ttl_1h: form.cache_ttl_1h,
                reuse_minutes: form.reuse_minutes,
                small_model: form.small_model,
              })
            }}
          >
            <div className="grid grid-cols-2 gap-3">
              <div>
                <label className={labelCls} htmlFor="s-port">{t('settings.port')}</label>
                <input
                  id="s-port"
                  type="number"
                  className={inputCls}
                  value={form.port}
                  onChange={(e) => setForm({ ...form, port: num(e.target.value) })}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="s-locale">{t('settings.locale')}</label>
                <select
                  id="s-locale"
                  className={inputCls}
                  value={form.locale}
                  onChange={(e) => setForm({ ...form, locale: e.target.value as 'en' | 'ar' })}
                >
                  <option value="en">en</option>
                  <option value="ar">ar</option>
                </select>
              </div>
              <div>
                <label className={labelCls} htmlFor="s-retention">{t('settings.retention')}</label>
                <input
                  id="s-retention"
                  type="number"
                  className={inputCls}
                  value={form.retention_days}
                  onChange={(e) => setForm({ ...form, retention_days: num(e.target.value) })}
                />
              </div>
              <div>
                <label className={labelCls} htmlFor="s-depth">{t('settings.chain_depth')}</label>
                <input
                  id="s-depth"
                  type="number"
                  className={inputCls}
                  value={form.chain_depth}
                  onChange={(e) => setForm({ ...form, chain_depth: num(e.target.value) })}
                />
              </div>
            </div>
            <fieldset>
              <legend className={`${labelCls}`}>{t('settings.timeouts')}</legend>
              <div className="grid grid-cols-3 gap-3">
                <div>
                  <label className={labelCls} htmlFor="s-connect">{t('settings.connect_s')}</label>
                  <input
                    id="s-connect"
                    type="number"
                    className={inputCls}
                    value={form.timeouts.connect_s}
                    onChange={(e) => setForm({ ...form, timeouts: { ...form.timeouts, connect_s: num(e.target.value) } })}
                  />
                </div>
                <div>
                  <label className={labelCls} htmlFor="s-firstbyte">{t('settings.first_byte_s')}</label>
                  <input
                    id="s-firstbyte"
                    type="number"
                    className={inputCls}
                    value={form.timeouts.first_byte_s}
                    onChange={(e) => setForm({ ...form, timeouts: { ...form.timeouts, first_byte_s: num(e.target.value) } })}
                  />
                </div>
                <div>
                  <label className={labelCls} htmlFor="s-idle">{t('settings.idle_s')}</label>
                  <input
                    id="s-idle"
                    type="number"
                    className={inputCls}
                    value={form.timeouts.idle_s}
                    onChange={(e) => setForm({ ...form, timeouts: { ...form.timeouts, idle_s: num(e.target.value) } })}
                  />
                </div>
              </div>
            </fieldset>
            <label className="flex items-start gap-2 text-[12px] text-fg">
              <input
                type="checkbox"
                data-testid="s-plan-web"
                checked={form.plan_web_tools ?? true}
                onChange={(e) => setForm({ ...form, plan_web_tools: e.target.checked })}
              />
              <span>
                {t('settings.plan_web')}
                <span className="block text-[11px] text-dim">{t('settings.plan_web_hint')}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-[12px] text-fg">
              <input
                type="checkbox"
                data-testid="s-cache-hour"
                checked={form.cache_ttl_1h ?? true}
                onChange={(e) => setForm({ ...form, cache_ttl_1h: e.target.checked })}
              />
              <span>
                {t('settings.cache_hour')}
                <span className="block text-[11px] text-dim">{t('settings.cache_hour_hint')}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-[12px] text-fg">
              <input
                type="checkbox"
                data-testid="s-memory"
                checked={form.memory_enabled ?? false}
                onChange={(e) => setForm({ ...form, memory_enabled: e.target.checked })}
              />
              <span>
                {t('settings.memory')}
                <span className="block text-[11px] text-dim">{t('settings.memory_hint')}</span>
              </span>
            </label>
            <label className="flex items-start gap-2 text-[12px] text-fg">
              <input
                type="checkbox"
                data-testid="s-memory-extraction"
                checked={form.memory_extraction ?? false}
                onChange={(e) => setForm({ ...form, memory_extraction: e.target.checked })}
              />
              <span>
                {t('settings.memory_extraction')}
                <span className="block text-[11px] text-dim">{t('settings.memory_extraction_hint')}</span>
              </span>
            </label>
            <div>
              <label className={labelCls} htmlFor="s-memory-embedding">{t('settings.memory_embedding')}</label>
              <input
                id="s-memory-embedding"
                className={inputCls}
                placeholder="text-embedding-3-small"
                value={form.memory_embedding ?? ''}
                onChange={(e) => setForm({ ...form, memory_embedding: e.target.value })}
              />
              <p className="mt-1 text-[11px] text-dim">{t('settings.memory_embedding_hint')}</p>
            </div>
            <div>
              <label className={labelCls} htmlFor="s-reuse">{t('settings.reuse')}</label>
              <input
                id="s-reuse"
                type="number"
                min={0}
                className={inputCls}
                data-testid="s-reuse"
                value={form.reuse_minutes ?? 0}
                onChange={(e) => setForm({ ...form, reuse_minutes: num(e.target.value) })}
              />
              <p className="mt-1 text-[11px] text-dim">{t('settings.reuse_hint')}</p>
            </div>
            <div>
              <label className={labelCls} htmlFor="s-small">{t('settings.small_model')}</label>
              <select
                id="s-small"
                className={inputCls}
                data-testid="s-small-model"
                value={form.small_model ?? ''}
                onChange={(e) => setForm({ ...form, small_model: e.target.value })}
              >
                <option value="">{t('settings.small_model_auto')}</option>
                {models.map((id) => (
                  <option key={id} value={id}>{id}</option>
                ))}
              </select>
              <p className="mt-1 text-[11px] text-dim">{t('settings.small_model_hint')}</p>
            </div>
            <div className="flex items-center gap-3 pt-1">
              <button type="submit" className={btn} data-testid="settings-save" disabled={patch.isPending}>
                {t('common.save')}
              </button>
              {savedFlash && patch.isSuccess && (
                <span data-testid="settings-saved" className="text-green">{t('settings.saved')}</span>
              )}
              {patch.isError && (
                <span role="alert" className="text-red">{t('common.action_failed')}: {String(patch.error)}</span>
              )}
            </div>
          </form>
        </Card>

        <Card title={t('settings.token')}>
          <div className="flex items-center justify-between gap-3 border border-edge bg-panel2 px-3 py-2">
            <code data-testid="token-masked" className="truncate text-muted">{mask(getToken())}</code>
            <button
              type="button"
              className={btn}
              data-testid="token-copy"
              onClick={() => {
                void navigator.clipboard?.writeText(getToken()).then(() => {
                  setCopied(true)
                  setTimeout(() => setCopied(false), 1500)
                })
              }}
            >
              {copied ? t('common.copied') : t('common.copy')}
            </button>
          </div>
          <p className="mt-2 text-[11px] text-dim">{t('settings.token_hint')}</p>
          {!hasBootToken() && (
            <form
              className="mt-3 flex items-end gap-2"
              onSubmit={(e) => {
                e.preventDefault()
                if (tokenDraft.trim()) {
                  setToken(tokenDraft.trim())
                  setTokenDraft('')
                  setCopied(false)
                }
              }}
            >
              <div className="flex-1">
                <label className={labelCls} htmlFor="s-token">{t('settings.token_new')}</label>
                <input
                  id="s-token"
                  type="password"
                  className={inputCls}
                  data-testid="token-input"
                  value={tokenDraft}
                  onChange={(e) => setTokenDraft(e.target.value)}
                />
              </div>
              <button type="submit" className={btn} data-testid="token-set" disabled={!tokenDraft.trim()}>
                {t('settings.token_set')}
              </button>
            </form>
          )}
        </Card>
      </div>
    </div>
  )
}
