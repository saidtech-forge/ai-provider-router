import { HttpResponse, http, type JsonBodyType } from 'msw'
import {
  accounts,
  subscriptions,
  caps,
  catalog,
  clients,
  doctor,
  notifications,
  pools,
  settings,
  status,
  usage,
  usageEvents,
  groups,
  groupSuggestions,
} from './data'
import type { Account, CapPut, Pool } from '../types'

declare global {
  interface Window {
    __poolPuts?: unknown[]
    __poolFromModel?: unknown[]
    __capsPuts?: unknown[]
    __settingsPatches?: unknown[]
    __createdAccounts?: unknown[]
    __logins?: unknown[]
    __claudeConnects?: unknown[]
    __verifyCalls?: string[]
    __deletedAccounts?: string[]
    __groupsPuts?: unknown[]
    __configureCalls?: { method: string; tool: string; body: unknown }[]
  }
}

const ok = <T extends JsonBodyType>(body: T, status = 200) => HttpResponse.json(body, { status })

export const handlers = [
  http.get('*/api/status', () => ok(status)),

  http.get('*/api/doctor', () => ok(doctor)),

  http.get('*/api/accounts', () => ok(accounts)),

  http.get('*/api/subscriptions', () => ok(subscriptions)),

  http.get('*/api/providers', () =>
    ok([
      { id: 'openai', base_url: null, local: false },
      { id: 'anthropic', base_url: null, local: false },
      { id: 'gemini', base_url: null, local: false },
      { id: 'groq', base_url: 'https://api.groq.com/openai/v1', local: false },
      { id: 'ollama', base_url: 'http://localhost:11434/v1', local: true },
      { id: 'openrouter', base_url: 'https://openrouter.ai/api/v1', local: false },
      { id: 'custom', base_url: null, local: false },
    ]),
  ),

  http.post('*/api/subscriptions/chatgpt/login', async ({ request }) => {
    const body = (await request.json()) as { account_id?: number }
    ;(window.__logins ??= []).push(body)
    return ok({ attempt_id: 'attempt-1', authorize_url: 'about:blank', user_code: 'CODE-1' })
  }),

  http.post('*/api/subscriptions/claude/check', () => {
    const claude = subscriptions.find((s) => s.id === 'claude')
    const record = { version: '2.1.337', ok: true, detail: 'tool round trip and answer in 4.2 s', at: '2026-12-07T15:10:00+00:00' }
    if (claude) claude.check = record
    return ok(record)
  }),

  http.post('*/api/subscriptions/claude/connect', async ({ request }) => {
    const body = (await request.json()) as { acknowledge_terms?: boolean; config_dir?: string }
    ;(window.__claudeConnects ??= []).push(body)
    if (!body.acknowledge_terms) return HttpResponse.json({ detail: 'acknowledge_terms must be true' }, { status: 422 })
    const account: Account = {
      id: `acct-${String(accounts.length + 1).padStart(2, '0')}`,
      provider: 'claude-cli',
      label: 'claude-max',
      kind: 'oauth_subscription',
      state: 'active',
      disabled_reason: null,
      tos_ack: true,
      quotas: [],
    }
    accounts.push(account)
    const claude = subscriptions.find((s) => s.id === 'claude')
    if (claude) claude.status = 'connected'
    return ok(account, 201)
  }),

  http.get('*/api/subscriptions/chatgpt/login/:id', () =>
    ok({ status: 'done', detail: '', label: 'chatgpt-owner' }),
  ),

  http.post('*/api/accounts', async ({ request }) => {
    const body = (await request.json()) as {
      provider: string
      label: string
      kind: string
      api_key?: string
    }
    if (!body.label || !body.provider) {
      return HttpResponse.json({ detail: 'provider and label are required' }, { status: 400 })
    }
    if (body.kind === 'oauth') {
      return HttpResponse.json(
        { detail: 'oauth kind requires an acknowledged tos (spike pending)' },
        { status: 422 },
      )
    }
    const account: Account = {
      id: `acct-${String(accounts.length + 1).padStart(2, '0')}`,
      provider: body.provider,
      label: body.label,
      kind: body.kind as Account['kind'],
      state: body.label === 'uncheckable' ? 'unverified' : 'active',
      disabled_reason: null,
      tos_ack: false,
      quotas: [],
    }
    accounts.push(account)
    ;(window.__createdAccounts ??= []).push(body)
    return ok(account, 201)
  }),

  http.patch('*/api/accounts/:id', async ({ request, params }) => {
    const id = params.id as string
    const acct = accounts.find((a) => a.id === id)
    if (!acct) return HttpResponse.json({ detail: 'account not found' }, { status: 404 })
    const body = (await request.json()) as {
      label?: string
      enabled?: boolean
      tos_ack?: boolean
    }
    if (body.label !== undefined) acct.label = body.label
    if (body.tos_ack !== undefined) acct.tos_ack = body.tos_ack
    if (body.enabled !== undefined) {
      acct.state = body.enabled ? 'active' : 'disabled'
      acct.disabled_reason = body.enabled ? null : 'manually disabled'
    }
    return ok(acct)
  }),

  http.delete('*/api/accounts/:id', ({ params, request }) => {
    const id = params.id as string
    const confirm = new URL(request.url).searchParams.get('confirm')
    if (confirm !== 'true') {
      return HttpResponse.json({ detail: 'confirm=true required' }, { status: 400 })
    }
    const idx = accounts.findIndex((a) => a.id === id)
    if (idx === -1) return HttpResponse.json({ detail: 'account not found' }, { status: 404 })
    accounts.splice(idx, 1)
    ;(window.__deletedAccounts ??= []).push(id)
    return new HttpResponse(null, { status: 204 })
  }),

  http.post('*/api/accounts/:id/verify', ({ params }) => {
    const id = params.id as string
    ;(window.__verifyCalls ??= []).push(id)
    if (accounts.find((a) => a.id === id)?.state === 'unverified')
      return ok({ ok: false, detail: 'provider-native check pending for this provider' })
    if (id === 'acct-03') return ok({ ok: false, detail: '401 unauthorized — invalid api key' })
    return ok({ ok: true, detail: 'reachable, 190 ms' })
  }),

  http.get('*/api/pools', () => ok(pools)),

  http.post('*/api/pools/from-model', async ({ request }) => {
    const body = (await request.json()) as { model_id: string }
    ;(window.__poolFromModel ??= []).push(body)
    const created: Pool = {
      group_name: body.model_id,
      entries: accounts.slice(0, 1).map((a, i) => ({
        account_id: a.id,
        position: i + 1,
        preferred: i === 0,
        label: a.label,
        provider: a.provider,
        state: a.state,
      })),
      suggestions: [],
    }
    pools.push(created)
    return ok({ group: body.model_id, entries: created.entries.length }, 201)
  }),

  http.put('*/api/pools/:group', async ({ request, params }) => {
    const group = params.group as string
    const body = (await request.json()) as {
      entries: { account_id: string; position: number; preferred: boolean }[]
    }
    const pool = pools.find((p) => p.group_name === group)
    if (!pool) return HttpResponse.json({ detail: 'pool not found' }, { status: 404 })
    ;(window.__poolPuts ??= []).push({ group, entries: body.entries })
    pool.entries = body.entries.map((e) => {
      const acct = accounts.find((a) => a.id === e.account_id)
      return {
        ...e,
        label: acct?.label ?? e.account_id,
        provider: acct?.provider ?? 'unknown',
        state: acct?.state ?? 'disabled',
      }
    })
    return ok(pool)
  }),

  http.delete('*/api/pools/:group', ({ params }) => {
    const group = params.group as string
    const idx = pools.findIndex((p) => p.group_name === group)
    if (idx === -1) return HttpResponse.json({ detail: 'pool not found' }, { status: 404 })
    pools.splice(idx, 1)
    return new HttpResponse(null, { status: 204 })
  }),

  http.post('*/api/pools/:group/test', ({ params }) => {
    const group = params.group as string
    const pool = pools.find((p) => p.group_name === group)
    if (!pool) return HttpResponse.json({ detail: 'pool not found' }, { status: 404 })
    return ok({
      results: pool.entries.map((e) => ({
        account_id: e.account_id,
        ok: e.state === 'active',
        latency_ms: e.state === 'active' ? 210 : 0,
        detail:
          e.state === 'active'
            ? 'tiny completion succeeded'
            : e.state === 'cooling'
              ? '429 rate_limited — in cooldown'
              : 'account disabled — skipped',
      })),
    })
  }),

  http.get('*/api/usage', ({ request }) => {
    const url = new URL(request.url)
    const aggregate = url.searchParams.get('aggregate') === 'month' ? 'month' : 'day'
    const from = url.searchParams.get('from')
    const to = url.searchParams.get('to')
    let resp = usage(aggregate, 14)
    if (from || to) {
      const days = from
        ? Math.max(
            1,
            Math.round((Date.now() - new Date(from).getTime()) / 86_400_000),
          )
        : 14
      resp = usage(aggregate, Math.min(days, 30))
    }
    return ok(resp)
  }),

  http.get('*/api/usage/events', () => ok({ rows: usageEvents })),

  http.get('*/api/notifications', () => ok(notifications)),

  http.post('*/api/notifications/read', async ({ request }) => {
    const body = (await request.json()) as { ids: string[] }
    for (const n of notifications) if (body.ids.includes(n.id)) n.read = true
    return new HttpResponse(null, { status: 204 })
  }),

  http.get('*/api/caps', () => ok(caps)),

  http.put('*/api/caps/:accountId', async ({ request, params }) => {
    const id = params.accountId as string
    const body = (await request.json()) as CapPut
    ;(window.__capsPuts ??= []).push({ id, ...body })
    caps[id] = body
    const acct = accounts.find((a) => a.id === id)
    if (acct) acct.quotas = [...acct.quotas.filter((q) => q.kind !== body.kind), body]
    return ok(body)
  }),

  http.get('*/api/settings', () => ok(settings)),

  http.patch('*/api/settings', async ({ request }) => {
    const body = (await request.json()) as Partial<typeof settings>
    ;(window.__settingsPatches ??= []).push(body)
    Object.assign(settings, body)
    return ok(settings)
  }),

  http.get('*/api/catalog', () => ok(catalog)),

  http.get('*/api/clients', () => ok(clients)),

  http.post('*/api/configure/:tool', async ({ params, request }) => {
    const body = await request.json()
    ;(window.__configureCalls ??= []).push({ method: 'POST', tool: String(params.tool), body })
    return ok({ ok: true, detail: `${params.tool}: configured ${JSON.stringify(body)}`.trim() })
  }),

  http.delete('*/api/configure/:tool', ({ params }) => {
    ;(window.__configureCalls ??= []).push({ method: 'DELETE', tool: String(params.tool), body: null })
    return ok({ ok: true, detail: `${params.tool}: restored` })
  }),

  http.get("*/api/groups", () => ok(groups)),

  http.get("*/api/groups/suggestions", () =>
    ok(groupSuggestions.filter((s) => !groups.some((g) => g.name === s.name))),
  ),

  http.put("*/api/groups", async ({ request }) => {
    const body = (await request.json()) as {
      name: string
      aliases: string[]
      entries: { account_id: number; model_id: string }[]
    }
    ;(window.__groupsPuts ??= []).push(body)
    const entries = body.entries.map((entry, index) => ({
      account_id: entry.account_id,
      account_label: accounts.find((a) => String(a.id) === String(entry.account_id))?.label ?? "?",
      model_id: entry.model_id,
      position: index + 1,
    }))
    const saved = { name: body.name, aliases: body.aliases, entries }
    const existing = groups.findIndex((g) => g.name === body.name)
    if (existing === -1) groups.push(saved)
    else groups[existing] = saved
    return ok(saved)
  }),

  http.delete("*/api/groups/:name", ({ params }) => {
    const index = groups.findIndex((g) => g.name === params.name)
    if (index !== -1) groups.splice(index, 1)
    return ok({ deleted: params.name })
  }),
]
