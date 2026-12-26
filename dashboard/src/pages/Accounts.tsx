import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { api } from '../api'
import {
  btn,
  btnDanger,
  Card,
  Dialog,
  ErrorBox,
  inputCls,
  labelCls,
  Loading,
  PageHeader,
  StateBadge,
} from '../components/ui'
import { useT } from '../i18n'
import { formatDuration, formatTimestamp, formatUntil } from '../lib/format'
import { useUI } from '../store'
import type { Account, Quota } from '../types'

function AddAccountDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [provider, setProvider] = useState('openai')
  const [label, setLabel] = useState('')
  const [apiKey, setApiKey] = useState('')
  const [baseUrl, setBaseUrl] = useState<string | null>(null)
  const [error, setError] = useState('')
  const providersQ = useQuery({ queryKey: ['providers'], queryFn: api.providers })
  const options = providersQ.data ?? [{ id: 'openai', base_url: null, local: false }]
  const preset = options.find((p) => p.id === provider)
  const showUrl = provider === 'custom' || Boolean(preset?.base_url)
  const urlValue = baseUrl ?? preset?.base_url ?? ''
  const keyOptional = Boolean(preset?.local)

  const create = useMutation({
    mutationFn: async () => {
      const account = await api.createAccount({
        provider,
        label,
        kind: 'api_key',
        ...(apiKey ? { api_key: apiKey } : {}),
        ...(showUrl && urlValue ? { base_url_override: urlValue } : {}),
      })
      // An account is routed only once it is verified: check the new one at once, as its provider allows.
      await api.verifyAccount(account.id).catch(() => undefined)
      return account
    },
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['accounts'] })
      void qc.invalidateQueries({ queryKey: ['status'] })
      onClose()
    },
    onError: (e) => setError(String(e)),
  })

  return (
    <Dialog title={t('accounts.add_title')} onClose={onClose} testId="add-account-dialog">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          setError('')
          create.mutate()
        }}
        className="space-y-3"
      >
        <div>
          <label className={labelCls} htmlFor="add-provider">
            {t('accounts.provider')}
          </label>
          <select
            id="add-provider"
            data-testid="add-provider"
            className={inputCls}
            value={provider}
            onChange={(e) => {
              setProvider(e.target.value)
              setBaseUrl(null)
            }}
          >
            {options.map((p) => (
              <option key={p.id} value={p.id}>
                {p.id}
                {p.local ? ` (${t('accounts.local')})` : ''}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="add-label">
            {t('accounts.label')}
          </label>
          <input
            id="add-label"
            data-testid="add-label"
            className={inputCls}
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            required
            autoFocus
          />
        </div>
        {showUrl && (
          <div>
            <label className={labelCls} htmlFor="add-base-url">
              {t('accounts.base_url')}
            </label>
            <input
              id="add-base-url"
              data-testid="add-base-url"
              type="url"
              placeholder="https://api.example.com/v1"
              className={inputCls}
              value={urlValue}
              onChange={(e) => setBaseUrl(e.target.value)}
              required
            />
            <p className="mt-1 text-[11px] text-dim">{t('accounts.base_url_hint')}</p>
          </div>
        )}
        <div>
          <label className={labelCls} htmlFor="add-api-key">
            {t('accounts.api_key')}
            {keyOptional ? ` (${t('accounts.key_optional')})` : ''}
          </label>
          <input
            id="add-api-key"
            data-testid="add-api-key"
            type="password"
            className={inputCls}
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
          />
          <p className="mt-1 text-[11px] text-dim">
            {keyOptional ? t('accounts.local_hint') : t('accounts.api_key_hint')}
          </p>
        </div>
        <p className="text-[11px] text-dim">{t('accounts.oauth_note')}</p>
        {error && (
          <p role="alert" className="text-red">
            {t('common.action_failed')}: {error}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className={btn} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" data-testid="add-submit" className={btn} disabled={create.isPending}>
            {t('accounts.add_submit')}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

function useChatGPTLogin() {
  const qc = useQueryClient()
  const [attempt, setAttempt] = useState<string | null>(null)
  const [code, setCode] = useState<string | null>(null)

  const start = useMutation({
    mutationFn: (accountId?: string) => api.chatgptLogin(accountId),
    onSuccess: (res) => {
      setAttempt(res.attempt_id)
      setCode(res.user_code ?? null)
      window.open(res.authorize_url, '_blank', 'noopener')
    },
  })

  const statusQ = useQuery({
    queryKey: ['chatgpt-login', attempt],
    queryFn: () => api.chatgptLoginStatus(attempt as string),
    enabled: attempt !== null,
    refetchInterval: (q) => (q.state.data && q.state.data.status !== 'pending' ? false : 2000),
  })

  const finished = statusQ.data?.status === 'done' || statusQ.data?.status === 'error'
  if (finished && statusQ.data?.status === 'done') {
    void qc.invalidateQueries({ queryKey: ['accounts'] })
    void qc.invalidateQueries({ queryKey: ['subscriptions'] })
    void qc.invalidateQueries({ queryKey: ['catalog'] })
  }
  return { start, attempt, code, status: statusQ.data }
}

function SubscriptionsPanel() {
  const t = useT()
  const subsQ = useQuery({ queryKey: ['subscriptions'], queryFn: api.subscriptions })
  const login = useChatGPTLogin()
  const [consenting, setConsenting] = useState(false)
  const locale = useUI((s) => s.locale)
  const qc = useQueryClient()
  const check = useMutation({
    mutationFn: api.claudeCheck,
    onSettled: () => void qc.invalidateQueries({ queryKey: ['subscriptions'] }),
  })

  if (subsQ.isLoading) return <Loading />
  if (subsQ.isError) return <ErrorBox message={String(subsQ.error)} onRetry={() => subsQ.refetch()} />
  const items = subsQ.data ?? []

  return (
    <Card className="mb-4">
      <div data-testid="subscriptions-panel">
        <h2 className="text-[13px] uppercase tracking-wider text-dim">{t('subs.title')}</h2>
        <p className="mb-3 text-[12px] text-muted">{t('subs.subtitle')}</p>
        <div className="grid gap-3 md:grid-cols-3">
          {items.map((s) => (
            <div key={s.id} data-testid={`sub-${s.id}`} className="border border-edge bg-[#0d1420] p-3">
              <div className="flex items-center justify-between">
                <span className="text-fg">{s.name}</span>
                <span
                  data-testid={`sub-status-${s.id}`}
                  className={s.status === 'not_supported' || s.status === 'blocked' ? 'text-amber' : 'text-green'}
                >
                  {t(`subs.status_${s.status}` as 'subs.status_ready')}
                </span>
              </div>
              <p className="mt-1 text-[11px] text-dim">
                {t('subs.cli')}: {s.cli_installed ? `${s.cli} ${s.cli_version ?? ''}` : t('subs.cli_missing')} ·{' '}
                {s.logged_in ? t('subs.signed_in') : t('subs.signed_out')}
                {s.plan ? ` · ${t('subs.plan')}: ${s.plan}` : ''}
              </p>
              <p className="mt-2 text-[12px] text-muted">{s.reason}</p>
              {s.install_hint && <p className="mt-1 text-[11px] text-dim">{s.install_hint}</p>}
              {s.id === 'claude' && s.status === 'connected' && (
                <div data-testid="claude-check" className="mt-2 text-[11px]">
                  {s.check ? (
                    <span className={s.check.ok ? 'text-green' : 'text-red'}>
                      {s.check.ok ? t('subs.check_ok') : t('subs.check_failed')} · CLI {s.check.version} ·{' '}
                      {formatTimestamp(s.check.at, locale)}
                      {!s.check.ok && <span className="block text-muted">{s.check.detail}</span>}
                    </span>
                  ) : (
                    <span className="text-dim">{t('subs.check_never')}</span>
                  )}
                  <button
                    type="button"
                    data-testid="claude-check-now"
                    className={`${btn} ms-2`}
                    disabled={check.isPending}
                    onClick={() => check.mutate()}
                  >
                    {check.isPending ? t('subs.checking') : t('subs.check_now')}
                  </button>
                </div>
              )}
              {s.id === 'claude' && (s.status === 'ready' || s.status === 'connected') ? (
                <button
                  type="button"
                  data-testid="connect-claude"
                  className={`${btn} mt-2`}
                  onClick={() => setConsenting(true)}
                >
                  {s.status === 'connected' ? t('subs.claude_again') : t('subs.claude_connect')}
                </button>
              ) : s.id !== 'claude' && s.routable ? (
                <button
                  type="button"
                  data-testid={`connect-${s.id}`}
                  className={`${btn} mt-2`}
                  disabled={login.start.isPending || s.status === 'blocked'}
                  onClick={() => login.start.mutate(undefined)}
                >
                  {s.status === 'connected'
                    ? t('subs.connect_again')
                    : s.status === 'blocked'
                      ? t('subs.blocked_button')
                      : t('subs.connect')}
                </button>
              ) : (
                <p data-testid={`next-${s.id}`} className="mt-2 text-[12px] text-fg">
                  {s.next_step}
                </p>
              )}
            </div>
          ))}
        </div>
        {login.attempt && login.code && login.status?.status === 'pending' && (
          <p data-testid="login-code" className="mt-3 text-fg">
            {t('subs.enter_code')} <code className="text-cyan">{login.code}</code>
          </p>
        )}
        {login.attempt && (
          <p
            data-testid="login-status"
            role="status"
            className={login.status?.status === 'error' ? 'mt-3 text-red' : 'mt-3 text-muted'}
          >
            {login.status?.status === 'done'
              ? `${t('subs.done')}: ${login.status.label}`
              : login.status?.status === 'error'
                ? `${t('subs.failed')}: ${login.status.detail}`
                : t('subs.waiting')}
          </p>
        )}
        {login.start.isError && (
          <p role="alert" className="mt-3 text-red">
            {t('common.action_failed')}: {String(login.start.error)}
          </p>
        )}
      </div>
      {consenting && <ClaudeConsentDialog onClose={() => setConsenting(false)} />}
    </Card>
  )
}

function ClaudeConsentDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [ack, setAck] = useState(false)
  const [configDir, setConfigDir] = useState('')
  const [token, setToken] = useState('')
  const connect = useMutation({
    mutationFn: () =>
      api.claudeConnect({
        acknowledge_terms: ack,
        ...(token ? { oauth_token: token } : configDir ? { config_dir: configDir } : {}),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['accounts'] })
      void qc.invalidateQueries({ queryKey: ['subscriptions'] })
      void qc.invalidateQueries({ queryKey: ['catalog'] })
      onClose()
    },
  })
  return (
    <Dialog title={t('subs.claude_title')} onClose={onClose} testId="claude-consent">
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault()
          connect.mutate()
        }}
      >
        <p className="border border-amber/40 bg-amber/5 p-2 text-[12px] text-amber">{t('subs.claude_risk')}</p>
        <p className="text-[12px] text-muted">{t('subs.claude_safety')}</p>
        <div>
          <label className={labelCls} htmlFor="claude-token">
            {t('subs.claude_token')}
          </label>
          <input
            id="claude-token"
            data-testid="claude-token"
            type="password"
            className={inputCls}
            placeholder="sk-ant-oat01-…"
            value={token}
            onChange={(e) => setToken(e.target.value)}
          />
          <p className="mt-1 text-[11px] text-dim">{t('subs.claude_token_hint')}</p>
        </div>
        <div>
          <label className={labelCls} htmlFor="claude-config-dir">
            {t('subs.claude_dir')}
          </label>
          <input
            id="claude-config-dir"
            data-testid="claude-config-dir"
            className={inputCls}
            placeholder="C:\\Users\\you\\.claude-work"
            value={configDir}
            onChange={(e) => setConfigDir(e.target.value)}
          />
          <p className="mt-1 text-[11px] text-dim">{t('subs.claude_dir_hint')}</p>
        </div>
        <label className="flex items-start gap-2 text-[12px] text-fg">
          <input type="checkbox" data-testid="claude-ack" checked={ack} onChange={(e) => setAck(e.target.checked)} />
          {t('subs.claude_ack')}
        </label>
        {connect.isError && (
          <p role="alert" className="text-red">
            {t('common.action_failed')}: {String(connect.error)}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" data-testid="claude-submit" className={btn} disabled={!ack || connect.isPending}>
            {t('subs.claude_connect')}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

const COOLDOWN_KEYS = [
  'cooldown.quota',
  'cooldown.rate_limit',
  'cooldown.timeout',
  'cooldown.server_error',
  'cooldown.network',
  'cooldown.auth',
  'cooldown.first_byte',
] as const
const cooldownKey = (reason: string): (typeof COOLDOWN_KEYS)[number] =>
  COOLDOWN_KEYS.find((k) => k === `cooldown.${reason}`) ?? 'cooldown.rate_limit'

const CAP_KINDS: readonly string[] = ['rpm', 'daily_requests', 'monthly_requests', 'daily_usd', 'monthly_usd']
const isKnownKind = (kind: string): kind is Quota['kind'] => CAP_KINDS.includes(kind)
const isUsd = (kind: Quota['kind']): boolean => kind === 'daily_usd' || kind === 'monthly_usd'
const formatLimit = (kind: Quota['kind'], value: number): string =>
  isUsd(kind) ? `$${value / 1_000_000}` : String(value)
const limitToInput = (kind: Quota['kind'], value: number): string =>
  String(isUsd(kind) ? value / 1_000_000 : value)
const inputToLimit = (kind: Quota['kind'], raw: string): number =>
  Math.round(isUsd(kind) ? Number(raw) * 1_000_000 : Number(raw))

function CapsDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [kind, setKind] = useState<Quota['kind']>(
    account.quotas.map((q) => q.kind as string).find(isKnownKind) ?? 'rpm',
  )
  const existing = account.quotas.find((q) => q.kind === kind)
  const [limitDraft, setLimitDraft] = useState<string | null>(null)
  const [breachDraft, setBreachDraft] = useState<Quota['on_breach'] | null>(null)
  const limit = limitDraft ?? (existing ? limitToInput(kind, existing.limit_value) : '')
  const breach = breachDraft ?? existing?.on_breach ?? 'demote'

  const put = useMutation({
    mutationFn: () =>
      api.putCap(account.id, { kind, limit_value: inputToLimit(kind, limit), on_breach: breach }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['accounts'] })
      onClose()
    },
  })

  return (
    <Dialog title={t('accounts.caps_title')} onClose={onClose} testId="caps-dialog">
      <form onSubmit={(e) => { e.preventDefault(); put.mutate() }} className="space-y-3">
        <div>
          <label className={labelCls} htmlFor="cap-kind">{t('accounts.caps_kind')}</label>
          <select
            id="cap-kind"
            data-testid="cap-kind"
            className={inputCls}
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as Quota['kind'])
              setLimitDraft(null)
              setBreachDraft(null)
            }}
          >
            <option value="rpm">{t('cap.rpm')}</option>
            <option value="daily_requests">{t('cap.daily_requests')}</option>
            <option value="monthly_requests">{t('cap.monthly_requests')}</option>
            <option value="daily_usd">{t('cap.daily_usd')}</option>
            <option value="monthly_usd">{t('cap.monthly_usd')}</option>
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="cap-limit">
            {t('accounts.caps_limit')}
            {isUsd(kind) ? ' ($)' : ''}
          </label>
          <input
            id="cap-limit"
            type="number"
            min={isUsd(kind) ? 0.01 : 1}
            step={isUsd(kind) ? 0.01 : 1}
            className={inputCls}
            value={limit}
            onChange={(e) => setLimitDraft(e.target.value)}
            required
          />
        </div>
        <div>
          <label className={labelCls} htmlFor="cap-breach">{t('accounts.caps_breach')}</label>
          <select id="cap-breach" className={inputCls} value={breach} onChange={(e) => setBreachDraft(e.target.value as Quota['on_breach'])}>
            <option value="demote">{t('breach.demote')}</option>
            <option value="disable">{t('breach.disable')}</option>
          </select>
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className={btn} onClick={onClose}>{t('common.cancel')}</button>
          <button type="submit" className={btn} disabled={put.isPending || !(Number(limit) > 0)}>{t('common.save')}</button>
        </div>
        {put.isError && (
          <p role="alert" className="text-red">{t('common.action_failed')}: {String(put.error)}</p>
        )}
      </form>
    </Dialog>
  )
}

function DeleteDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const del = useMutation({
    mutationFn: () => api.deleteAccount(account.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['accounts'] })
      void qc.invalidateQueries({ queryKey: ['status'] })
      void qc.invalidateQueries({ queryKey: ['pools'] })
      onClose()
    },
  })
  return (
    <Dialog title={t('accounts.delete_title')} onClose={onClose} testId="delete-dialog">
      <p className="text-muted">{t('accounts.delete_body')}</p>
      <p className="mt-2 text-fg">{account.label}</p>
      <div className="mt-4 flex justify-end gap-2">
        <button type="button" className={btn} onClick={onClose}>{t('common.cancel')}</button>
        <button type="button" data-testid="delete-confirm" className={btnDanger} onClick={() => del.mutate()} disabled={del.isPending}>
          {t('common.delete')}
        </button>
      </div>
    </Dialog>
  )
}

export function Accounts() {
  const t = useT()
  const locale = useUI((s) => s.locale)
  const qc = useQueryClient()
  const [adding, setAdding] = useState(false)
  const [capsFor, setCapsFor] = useState<Account | null>(null)
  const [deleting, setDeleting] = useState<Account | null>(null)
  const [verify, setVerify] = useState<Record<string, string>>({})

  const accountsQ = useQuery({ queryKey: ['accounts'], queryFn: api.accounts, refetchInterval: 15_000 })

  const scanQ = useMutation({
    mutationFn: () => api.scanPc(false),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['accounts'] }),
  })

  const patch = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.patchAccount(id, { enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['accounts'] }),
  })

  const reconnect = useMutation({
    mutationFn: (id: string) => api.chatgptLogin(id),
    onSuccess: (res) => {
      window.open(res.authorize_url, '_blank', 'noopener')
    },
  })

  const doVerify = useMutation({
    mutationFn: (id: string) => api.verifyAccount(id),
    onSuccess: (res, id) => {
      setVerify((v) => ({ ...v, [id]: res.ok ? t('accounts.verify_ok') : `${t('accounts.verify_fail')}: ${res.detail}` }))
      void qc.invalidateQueries({ queryKey: ['accounts'] }) // the check changes the account's state
    },
  })

  if (accountsQ.isLoading) return <Loading />
  if (accountsQ.isError) return <ErrorBox message={String(accountsQ.error)} onRetry={() => accountsQ.refetch()} />
  const rows = accountsQ.data ?? []

  return (
    <div>
      <PageHeader
        title={t('accounts.title')}
        subtitle={t('accounts.subtitle')}
        actions={
          <div className="flex items-center gap-2">
            <button
              type="button"
              data-testid="scan-pc-btn"
              className={btn}
              disabled={scanQ.isPending}
              onClick={() => scanQ.mutate()}
            >
              {scanQ.isPending ? '…' : t('accounts.scan')}
            </button>
            <button type="button" data-testid="add-account-btn" className={btn} onClick={() => setAdding(true)}>
              + {t('accounts.add')}
            </button>
          </div>
        }
      />
      {scanQ.data && (
        <div className="mb-3 rounded border border-[#1e2633] bg-[#0d1420] p-3 text-[12px]">
          {scanQ.data.found.length === 0 ? (
            <span data-testid="scan-none">{t('accounts.scan_none')}</span>
          ) : scanQ.data.imported.length === 0 ? (
            <span data-testid="scan-already" className="text-[#39d98a]">
              {t('accounts.scan_already')}
            </span>
          ) : (
            <div data-testid="scan-result">
              <div className="text-[#39d98a]">
                {t('accounts.scan_imported')}: {scanQ.data.imported.join(', ')}
              </div>
              {scanQ.data.notes.map((n) => (
                <div key={n} className="text-[#8aa2b8]">
                  {t('accounts.scan_note')}: {n}
                </div>
              ))}
            </div>
          )}
          {scanQ.data.imported.length > 0 &&
            scanQ.data.notes.map((n) => (
              <div key={n} className="text-[#8aa2b8]">
                {t('accounts.scan_note')}: {n}
              </div>
            ))}
        </div>
      )}
      {scanQ.isError && <ErrorBox message={String(scanQ.error)} onRetry={() => scanQ.mutate()} />}
      <SubscriptionsPanel />
      <Card>
        <table className="w-full text-start text-[13px]">
          <thead>
            <tr className="border-b border-edge text-start text-[11px] uppercase tracking-wider text-dim">
              <th className="py-2 pe-3 text-start">{t('accounts.col_label')}</th>
              <th className="py-2 pe-3 text-start">{t('accounts.col_provider')}</th>
              <th className="py-2 pe-3 text-start">{t('accounts.col_kind')}</th>
              <th className="py-2 pe-3 text-start">{t('accounts.col_state')}</th>
              <th className="py-2 pe-3 text-start">{t('accounts.col_quotas')}</th>
              <th className="py-2 pe-3 text-start">{t('accounts.col_actions')}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id} data-testid="account-row" className="border-b border-edge/60">
                <td className="py-2 pe-3 text-fg">{a.label}</td>
                <td className="py-2 pe-3 text-muted">{a.display_provider || a.provider}</td>
                <td className="py-2 pe-3 text-muted">{t(`kind.${a.kind}`)}</td>
                <td className="py-2 pe-3">
                  <StateBadge state={a.state} />
                  {a.cooldown_reason && (
                    <div data-testid={`resting-${a.id}`} className="mt-1 text-[11px] text-amber">
                      {t(cooldownKey(a.cooldown_reason))} · {formatDuration(a.cooldown_remaining_s ?? 0)}
                      {a.cooldown_until && (
                        <span data-testid={`resting-until-${a.id}`} className="text-muted">
                          {' '}
                          · {t('cooldown.until')} {formatUntil(a.cooldown_until, locale)}
                        </span>
                      )}
                    </div>
                  )}
                  {a.plan_usage && (
                    <div data-testid={`plan-usage-${a.id}`} className="mt-1 text-[11px] text-muted">
                      {(['five_hour', 'seven_day'] as const)
                        .filter((w) => a.plan_usage?.windows[w])
                        .map((w) => {
                          const win = a.plan_usage!.windows[w]!
                          const reset = win.resets_at ? ` (${t('plan.resets')} ${formatUntil(win.resets_at, locale)})` : ''
                          return `${t(`plan.${w}`)} ${Math.round(win.utilization * 100)}%${reset}`
                        })
                        .join(' · ')}
                    </div>
                  )}
                  {!a.cooldown_reason && a.state === 'disabled' && a.disabled_reason && (
                    <div className="mt-1 text-[11px] text-dim">{a.disabled_reason}</div>
                  )}
                </td>
                <td className="py-2 pe-3 text-muted">
                  {a.quotas.length === 0
                    ? t('accounts.quota_none')
                    : a.quotas
                        .map((q) =>
                          isKnownKind(q.kind)
                            ? `${t(`cap.${q.kind}`)} ≤ ${formatLimit(q.kind, q.limit_value)} (${t(`breach.${q.on_breach}`)})`
                            : `${String(q.kind)} ≤ ${q.limit_value} (${t('accounts.cap_unenforced')})`,
                        )
                        .join(', ')}
                </td>
                <td className="py-2 pe-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      className={btn}
                      data-testid={`verify-${a.id}`}
                      onClick={() => doVerify.mutate(a.id)}
                    >
                      {t('accounts.verify')}
                    </button>
                    {a.kind === 'oauth_subscription' && a.state === 'token_expired' && (
                      <button
                        type="button"
                        className={btn}
                        data-testid={`reconnect-${a.id}`}
                        disabled={reconnect.isPending}
                        onClick={() => reconnect.mutate(a.id)}
                      >
                        {t('subs.reconnect')}
                      </button>
                    )}
                    {(a.state === 'cooling' || a.state === 'quota_exhausted') && (
                      <button
                        type="button"
                        className={btn}
                        data-testid={`retry-${a.id}`}
                        disabled={patch.isPending}
                        onClick={() => patch.mutate({ id: a.id, enabled: true })}
                      >
                        {t('accounts.retry_now')}
                      </button>
                    )}
                    <button
                      type="button"
                      className={btn}
                      data-testid={`toggle-${a.id}`}
                      disabled={patch.isPending}
                      onClick={() => patch.mutate({ id: a.id, enabled: a.state === 'disabled' })}
                    >
                      {a.state === 'disabled' ? t('accounts.enable') : t('accounts.disable')}
                    </button>
                    <button type="button" className={btn} data-testid={`caps-${a.id}`} onClick={() => setCapsFor(a)}>
                      {t('accounts.caps')}
                    </button>
                    <button type="button" className={btnDanger} onClick={() => setDeleting(a)}>
                      {t('common.delete')}
                    </button>
                    {verify[a.id] && (
                      <span data-testid={`verify-result-${a.id}`} className={verify[a.id] === t('accounts.verify_ok') ? 'text-green' : 'text-red'}>
                        {verify[a.id]}
                      </span>
                    )}
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      {adding && <AddAccountDialog onClose={() => setAdding(false)} />}
      {capsFor && <CapsDialog account={capsFor} onClose={() => setCapsFor(null)} />}
      {deleting && <DeleteDialog account={deleting} onClose={() => setDeleting(null)} />}
    </div>
  )
}
