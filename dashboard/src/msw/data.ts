import type {
  Account,
  ModelGroup,
  GroupSuggestion,
  Subscription,
  CatalogModel,
  DoctorResponse,
  Notification,
  Pool,
  Settings,
  StatusResponse,
  UsageEvent,
  UsageResponse,
} from '../types'

function lcg(seed: number): () => number {
  let s = seed
  return () => {
    s = (s * 1103515245 + 12345) % 2147483648
    return s / 2147483648
  }
}

const iso = (d: Date): string => d.toISOString()
const dayKey = (d: Date): string => d.toISOString().slice(0, 10)

function daysAgo(n: number, hour = 12): Date {
  const d = new Date()
  d.setDate(d.getDate() - n)
  d.setHours(hour, 0, 0, 0)
  return d
}

export const subscriptions: Subscription[] = [
  {
    id: 'chatgpt',
    name: 'ChatGPT / Codex',
    cli: 'codex',
    cli_installed: true,
    cli_version: 'codex-cli 0.163.0',
    logged_in: true,
    plan: 'plus',
    routable: true,
    status: 'ready',
    reason: 'OpenAI allows open-source tools to use your ChatGPT plan through its own sign-in.',
    next_step: 'Connect ChatGPT',
    install_hint: '',
  },
  {
    id: 'claude',
    name: 'Claude Pro / Max',
    cli: 'claude',
    cli_installed: true,
    cli_version: '2.1.336',
    logged_in: true,
    plan: 'max',
    routable: true,
    status: 'ready',
    reason: 'The gateway runs your real claude CLI for each request, with all of its tools disabled.',
    next_step: 'Add an Anthropic API key (Accounts → Add) to route Claude models here',
    install_hint: '',
  },
  {
    id: 'gemini',
    name: 'Gemini (Google account)',
    cli: 'gemini',
    cli_installed: false,
    cli_version: null,
    logged_in: false,
    plan: null,
    routable: false,
    status: 'not_supported',
    reason: "Google's terms call using Gemini CLI sign-in from other software a violation.",
    next_step: 'Add a Gemini API key from Google AI Studio (free tier available) as an account',
    install_hint: 'Optional: npm i -g @google/gemini-cli',
  },
]

export const accounts: Account[] = [
  {
    id: 'acct-01',
    provider: 'openai',
    label: 'openai-main',
    kind: 'api_key',
    state: 'active',
    disabled_reason: null,
    tos_ack: false,
    quotas: [{ kind: 'monthly_usd', limit_value: 5_000_000, on_breach: 'demote' }],
  },
  {
    id: 'acct-02',
    provider: 'anthropic',
    label: 'anthropic-work',
    kind: 'api_key',
    state: 'cooling',
    disabled_reason: null,
    cooldown_reason: 'quota',
    cooldown_remaining_s: 207_480,
    cooldown_until: '2026-12-09T00:01:00+00:00',
    plan_usage: {
      status: 'allowed',
      at: '2026-12-07T15:00:00+00:00',
      windows: {
        five_hour: { utilization: 0.13, resets_at: '2026-12-07T19:00:00+00:00', status: 'allowed' },
        seven_day: { utilization: 0.44, resets_at: '2026-12-09T00:00:00+00:00', status: 'allowed' },
      },
    },
    tos_ack: false,
    quotas: [{ kind: 'rpm', limit_value: 500, on_breach: 'disable' }],
  },
  {
    id: 'acct-03',
    provider: 'google',
    label: 'gemini-spare',
    kind: 'api_key',
    state: 'disabled',
    disabled_reason: 'manually disabled pending key rotation',
    tos_ack: false,
    quotas: [{ kind: 'requests' as Account['quotas'][number]['kind'], limit_value: 100, on_breach: 'disable' }],
  },
]

export const cooldowns = [
  { account_id: 'acct-02', remaining_s: 207_480, until: '2026-12-09T00:01:00+00:00', reason: 'quota' },
]

export const pools: Pool[] = [
  {
    group_name: 'gpt-pool',
    entries: [
      {
        account_id: 'acct-01',
        position: 1,
        preferred: true,
        label: 'openai-main',
        provider: 'openai',
        state: 'active',
      },
      {
        account_id: 'acct-03',
        position: 2,
        preferred: false,
        label: 'gemini-spare',
        provider: 'google',
        state: 'disabled',
      },
    ],
    suggestions: [{ model_id: 'claude-sonnet-4-6', providers: ['anthropic'] }],
  },
  {
    group_name: 'claude-pool',
    entries: [
      {
        account_id: 'acct-02',
        position: 1,
        preferred: true,
        label: 'anthropic-work',
        provider: 'anthropic',
        state: 'cooling',
      },
    ],
    suggestions: [{ model_id: 'gpt-5.2-mini', providers: ['openai'] }],
  },
]

export function usage(aggregate: 'day' | 'month', days: number): UsageResponse {
  const rand = lcg(42)
  const rows = []
  const monthMap = new Map<string, { requests: number; tokens_in: number; tokens_out: number; cost_micros: number; failovers: number }>()
  for (let i = days - 1; i >= 0; i--) {
    const d = daysAgo(i)
    const requests = 8 + Math.floor(rand() * 40)
    const tokens_in = 12_000 + Math.floor(rand() * 90_000)
    const tokens_out = 4_000 + Math.floor(rand() * 30_000)
    const cost_micros = 120_000 + Math.floor(rand() * 900_000)
    const failovers = Math.floor(rand() * 5)
    const bucket = aggregate === 'day' ? dayKey(d) : dayKey(d).slice(0, 7)
    if (aggregate === 'day') {
      rows.push({ bucket, requests, tokens_in, tokens_out, cost_micros, failovers })
    } else {
      const acc = monthMap.get(bucket) ?? { requests: 0, tokens_in: 0, tokens_out: 0, cost_micros: 0, failovers: 0 }
      acc.requests += requests
      acc.tokens_in += tokens_in
      acc.tokens_out += tokens_out
      acc.cost_micros += cost_micros
      acc.failovers += failovers
      monthMap.set(bucket, acc)
    }
  }
  const final = aggregate === 'day' ? rows : [...monthMap.entries()].map(([bucket, v]) => ({ bucket, ...v }))
  const totals = final.reduce(
    (acc, r) => ({
      requests: acc.requests + r.requests,
      tokens_in: acc.tokens_in + r.tokens_in,
      tokens_out: acc.tokens_out + r.tokens_out,
      cost_micros: acc.cost_micros + r.cost_micros,
      failovers: acc.failovers + r.failovers,
    }),
    { requests: 0, tokens_in: 0, tokens_out: 0, cost_micros: 0, failovers: 0 },
  )
  return { rows: final, totals: { ...totals, reused: 3 }, unpriced_models: ['gemini-3-flash'] }
}

export const usageEvents: UsageEvent[] = Array.from({ length: 12 }, (_, i): UsageEvent => {
  const rand = lcg(7 + i)
  const failover = i % 4 === 1
  const error = i === 3
  const reused = i === 5
  return {
    ts: iso(daysAgo(0, 23 - i * 2)),
    account_label: i % 3 === 0 ? 'anthropic-work' : 'openai-main',
    pool: i % 3 === 0 ? 'claude-pool' : 'gpt-pool',
    requested_model: i % 3 === 0 ? 'claude-sonnet-4-6' : 'gpt-5.2',
    status: error ? 'error' : reused ? 'reused' : failover ? 'failover' : 'ok',
    estimated: i % 5 === 2,
    attempt_count: reused ? 0 : failover ? 2 : 1,
    failover_chain: failover ? 'openai-main → anthropic-work (rate_limited)' : 'openai-main',
    cost_micros: 2_000 + Math.floor(rand() * 40_000),
    latency_ms: 300 + Math.floor(rand() * 2500),
  }
})

export const notifications: Notification[] = [
  {
    id: 'ntf-01',
    ts: iso(daysAgo(0, 9)),
    kind: 'failover',
    title: 'openai-main → anthropic-work · rate_limited',
    detail: 'request r-91f3 failed with 429 after 2 attempts on the primary account; chain recovered on attempt 3.',
    read: false,
  },
  {
    id: 'ntf-02',
    ts: iso(daysAgo(0, 8)),
    kind: 'cooldown',
    title: 'anthropic-work cooling · rate_limited',
    detail: 'cooldown applied for 60s from Retry-After header.',
    read: false,
  },
  {
    id: 'ntf-03',
    ts: iso(daysAgo(1, 14)),
    kind: 'quota',
    title: 'openai-main cost cap at 80%',
    detail: 'daily cost reached 4.02 USD of the 5.00 USD cap; on breach: demote.',
    read: true,
  },
  {
    id: 'ntf-04',
    ts: iso(daysAgo(2, 10)),
    kind: 'catalog',
    title: 'new model: gemini-3-flash',
    detail: 'catalog refresh found gemini-3-flash; mapped pricing and marked new.',
    read: true,
  },
  {
    id: 'ntf-05',
    ts: iso(daysAgo(3, 19)),
    kind: 'health',
    title: 'gemini-spare marked unhealthy',
    detail: 'verify call failed: 401 invalid api key; account skipped in routing until it recovers.',
    read: true,
  },
]

export const doctor: DoctorResponse = {
  checks: [
    { name: 'database', ok: true, detail: 'SQLite ok, schema_version 3' },
    { name: 'keyring', ok: true, detail: 'Windows Credential Manager accessible' },
    { name: 'port 8787', ok: true, detail: 'proxy listening on 127.0.0.1:8787' },
    { name: 'account openai-main', ok: true, detail: 'reachable, 180 ms' },
    { name: 'account anthropic-work', ok: true, detail: 'reachable, 240 ms' },
    { name: 'account gemini-spare', ok: false, detail: '401 unauthorized — rotate api key' },
    { name: 'catalog', ok: true, detail: 'refreshed 2h ago' },
  ],
}

export const status: StatusResponse = {
  version: '0.1.0',
  proxy_up: true,
  port: 8787,
  accounts: accounts.map(({ id, provider, label, kind, state, disabled_reason }) => ({
    id,
    provider,
    label,
    kind,
    state,
    disabled_reason,
  })),
  cooldowns,
  catalog_freshness: iso(new Date(Date.now() - 2 * 3600 * 1000)),
  oauth_support: 'spike_pending',
}

export const settings: Settings = {
  port: 8787,
  locale: 'en',
  retention_days: 90,
  plan_web_tools: true,
  cache_ttl_1h: true,
  reuse_minutes: 10,
  small_model: '',
  chain_depth: 5,
  timeouts: { connect_s: 10, first_byte_s: 60, idle_s: 300 },
}

const listed = (
  provider: string,
  model_id: string,
  price_in_micros: number | null = null,
  price_out_micros: number | null = null,
  extra: Partial<CatalogModel> = {},
): CatalogModel => ({
  provider,
  model_id,
  display_name: model_id,
  status: 'new',
  price_in_micros,
  price_out_micros,
  capabilities: [],
  description: '',
  context_window: null,
  ...extra,
})

export const catalog: CatalogModel[] = [
  listed('google', 'gemini-3-flash', null, null, { capabilities: ['reasoning', 'vision'], context_window: 1_048_576 }),
  listed('anthropic', 'claude-sonnet-4-6', 3_000_000, 15_000_000, {
    capabilities: ['reasoning', 'tools', 'vision', 'pdf'],
    context_window: 1_000_000,
    description: 'Fast Claude model for everyday coding, agents, and knowledge work',
  }),
  listed('openai', 'gpt-5.2-mini', 0, 0, { capabilities: ['tools'], context_window: 128_000 }),
  listed('zai', 'glm-5.3', 560_000, 1_760_000, { capabilities: ['reasoning', 'tools'], context_window: 200_000 }),
  listed('zai-coding-plan', 'glm-5.3', 560_000, 1_760_000, { capabilities: ['reasoning', 'tools'], context_window: 200_000 }),
]

export const caps: Record<string, { kind: string; limit_value: number; on_breach: string }> = {
  'acct-01': { kind: 'monthly_usd', limit_value: 5_000_000, on_breach: 'demote' },
  'acct-02': { kind: 'rpm', limit_value: 500, on_breach: 'disable' },
}

export const clients = {
  automatic: ['opencode', 'continue', 'claude-code'],
  manual: ['vscode'],
  snippets: [
    { tool: 'opencode', config: '{ "model": "openai/gpt-5.2", "baseURL": "http://127.0.0.1:8787/v1" }' },
    { tool: 'claude-code', config: 'ANTHROPIC_BASE_URL=http://127.0.0.1:8787 ANTHROPIC_API_KEY=<proxy token>' },
    { tool: 'generic', config: 'base_url: http://127.0.0.1:8787/v1  api_key: <proxy token>' },
  ],
  limitations: [
    { app: 'opencode', status: 'full', note: 'tools and streaming verified' },
    { app: 'claude-code', status: 'full', note: 'env-based override' },
    { app: 'Multica', status: 'partial', note: 'no custom base_url; requires wrapper' },
  ],
}

export const groups: ModelGroup[] = [
  {
    name: "openrouter-only",
    aliases: ["acme/glm-5-openrouter"],
    entries: [{ account_id: "acct-01", account_label: "openai-main", model_id: "acme/glm-5-openrouter", position: 1 }],
  },
]

export const groupSuggestions: GroupSuggestion[] = [
  {
    name: "claude-opus-5-5",
    aliases: ["anthropic/claude-opus-5.5"],
    entries: [
      { account_id: "acct-01", account_label: "openai-main", model_id: "anthropic/claude-opus-5.5" },
      { account_id: "acct-02", account_label: "anthropic-work", model_id: "claude-opus-5-5" },
    ],
  },
]
