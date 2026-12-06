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
import type { Account, AccountKind } from '../types'

function AddAccountDialog({ onClose }: { onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [provider, setProvider] = useState('openai')
  const [label, setLabel] = useState('')
  const [kind, setKind] = useState<AccountKind>('api_key')
  const [apiKey, setApiKey] = useState('')
  const [tosAck, setTosAck] = useState(false)
  const [error, setError] = useState('')

  const create = useMutation({
    mutationFn: () =>
      api.createAccount({
        provider,
        label,
        kind,
        ...(kind === 'api_key' && apiKey ? { api_key: apiKey } : {}),
      }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['accounts'] })
      void qc.invalidateQueries({ queryKey: ['status'] })
      onClose()
    },
    onError: (e) => setError(String(e)),
  })

  const oauthBlocked = kind === 'oauth' && !tosAck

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
            onChange={(e) => setProvider(e.target.value)}
          >
            {['openai', 'anthropic', 'google', 'azure', 'openrouter', 'custom'].map((p) => (
              <option key={p} value={p}>
                {p}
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
        <div>
          <label className={labelCls} htmlFor="add-kind">
            {t('accounts.kind')}
          </label>
          <select
            id="add-kind"
            data-testid="add-kind"
            className={inputCls}
            value={kind}
            onChange={(e) => setKind(e.target.value as AccountKind)}
          >
            <option value="api_key">{t('kind.api_key')}</option>
            <option value="oauth">{t('kind.oauth')}</option>
          </select>
        </div>
        {kind === 'api_key' && (
          <div>
            <label className={labelCls} htmlFor="add-api-key">
              {t('accounts.api_key')}
            </label>
            <input
              id="add-api-key"
              data-testid="add-api-key"
              type="password"
              className={inputCls}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
            <p className="mt-1 text-[11px] text-dim">{t('accounts.api_key_hint')}</p>
          </div>
        )}
        {kind === 'oauth' && (
          <div className="space-y-2" data-testid="oauth-gate">
            <p className="border border-amber/40 bg-amber/5 p-2 text-[12px] text-amber">
              {t('accounts.oauth_note')}
            </p>
            <label className="flex items-center gap-2 text-muted">
              <input
                type="checkbox"
                data-testid="tos-checkbox"
                checked={tosAck}
                onChange={(e) => setTosAck(e.target.checked)}
              />
              {t('accounts.tos_checkbox')}
            </label>
          </div>
        )}
        {error && (
          <p role="alert" className="text-red">
            {t('common.action_failed')}: {error}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className={btn} onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            data-testid="add-submit"
            className={btn}
            disabled={oauthBlocked || create.isPending}
          >
            {t('accounts.add_submit')}
          </button>
        </div>
      </form>
    </Dialog>
  )
}

function CapsDialog({ account, onClose }: { account: Account; onClose: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const existing = account.quotas[0]
  const [kind, setKind] = useState<'requests' | 'tokens' | 'cost'>(existing?.kind ?? 'requests')
  const [limit, setLimit] = useState(String(existing?.limit_value ?? 1000))
  const [breach, setBreach] = useState<'demote' | 'disable'>(existing?.on_breach ?? 'demote')

  const put = useMutation({
    mutationFn: () => api.putCap(account.id, { kind, limit_value: Number(limit), on_breach: breach }),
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
          <select id="cap-kind" className={inputCls} value={kind} onChange={(e) => setKind(e.target.value as 'requests' | 'tokens' | 'cost')}>
            <option value="requests">{t('cap.requests')}</option>
            <option value="tokens">{t('cap.tokens')}</option>
            <option value="cost">{t('cap.cost')}</option>
          </select>
        </div>
        <div>
          <label className={labelCls} htmlFor="cap-limit">{t('accounts.caps_limit')}</label>
          <input id="cap-limit" type="number" min={1} className={inputCls} value={limit} onChange={(e) => setLimit(e.target.value)} required />
        </div>
        <div>
          <label className={labelCls} htmlFor="cap-breach">{t('accounts.caps_breach')}</label>
          <select id="cap-breach" className={inputCls} value={breach} onChange={(e) => setBreach(e.target.value as 'demote' | 'disable')}>
            <option value="demote">{t('breach.demote')}</option>
            <option value="disable">{t('breach.disable')}</option>
          </select>
        </div>
        <div className="flex justify-end gap-2 pt-2">
          <button type="button" className={btn} onClick={onClose}>{t('common.cancel')}</button>
          <button type="submit" className={btn} disabled={put.isPending}>{t('common.save')}</button>
        </div>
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
  const qc = useQueryClient()
  const [adding, setAdding] = useState(false)
  const [capsFor, setCapsFor] = useState<Account | null>(null)
  const [deleting, setDeleting] = useState<Account | null>(null)
  const [verify, setVerify] = useState<Record<string, string>>({})

  const accountsQ = useQuery({ queryKey: ['accounts'], queryFn: api.accounts })

  const scanQ = useMutation({
    mutationFn: () => api.scanPc(false),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['accounts'] }),
  })

  const patch = useMutation({
    mutationFn: ({ id, enabled }: { id: string; enabled: boolean }) => api.patchAccount(id, { enabled }),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['accounts'] }),
  })

  const doVerify = useMutation({
    mutationFn: (id: string) => api.verifyAccount(id),
    onSuccess: (res, id) => setVerify((v) => ({ ...v, [id]: res.ok ? t('accounts.verify_ok') : t('accounts.verify_fail') })),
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
                </td>
                <td className="py-2 pe-3 text-muted">
                  {a.quotas.length === 0
                    ? t('accounts.quota_none')
                    : a.quotas.map((q) => `${t(`cap.${q.kind}`)} ≤ ${q.limit_value} (${t(`breach.${q.on_breach}`)})`).join(', ')}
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
                    <button
                      type="button"
                      className={btn}
                      data-testid={`toggle-${a.id}`}
                      disabled={patch.isPending}
                      onClick={() => patch.mutate({ id: a.id, enabled: a.state === 'disabled' })}
                    >
                      {a.state === 'disabled' ? t('accounts.enable') : t('accounts.disable')}
                    </button>
                    <button type="button" className={btn} onClick={() => setCapsFor(a)}>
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
