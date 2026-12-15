import type {
  Account,
  CapPut,
  CatalogModel,
  CliCheck,
  ClientsResponse,
  ConfigureResult,
  GroupSuggestion,
  ModelGroup,
  DoctorResponse,
  LoginStart,
  LoginStatus,
  Notification,
  Pool,
  MemoryView,
  LimitsResponse,
  Settings,
  StatusResponse,
  Subscription,
  UsageEventsResponse,
  UsageResponse,
} from './types'

const TOKEN_KEY = 'aiswap_token'

/** Token injected by the gateway into the page it serves (loopback). It wins over a pasted one. */
function bootToken(): string {
  const injected = (window as unknown as { __AISWAP_TOKEN__?: string }).__AISWAP_TOKEN__
  return typeof injected === 'string' ? injected : ''
}

export function hasBootToken(): boolean {
  return bootToken() !== ''
}

export function getToken(): string {
  return bootToken() || localStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(token: string): void {
  localStorage.setItem(TOKEN_KEY, token)
}

export class ApiError extends Error {
  constructor(
    public status: number,
    detail: string,
  ) {
    super(detail)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    ...(init?.headers as Record<string, string> | undefined),
    Authorization: `Bearer ${getToken()}`,
  }
  if (init?.body !== undefined) headers['Content-Type'] = 'application/json'
  const res = await fetch(path, { ...init, headers })
  if (!res.ok) {
    let detail = `${res.status}`
    try {
      const body = (await res.json()) as { detail?: string }
      if (typeof body.detail === 'string') detail = body.detail
    } catch {
      /* non-json error body */
    }
    throw new ApiError(res.status, detail)
  }
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

const json = (body: unknown): string => JSON.stringify(body)

export interface ScanResult {
  found: {
    provider: string
    label: string
    masked: string
    base_url: string | null
    source: string
  }[]
  notes: string[]
  imported: string[]
}

export const api = {
  status: () => request<StatusResponse>('/api/status'),
  doctor: () => request<DoctorResponse>('/api/doctor'),
  scanPc: (dryRun = false) =>
    request<ScanResult>(`/api/accounts/scan?dry_run=${dryRun}`, { method: 'POST' }),
  accounts: () => request<Account[]>('/api/accounts'),
  subscriptions: () => request<Subscription[]>('/api/subscriptions'),
  providers: () => request<{ id: string; base_url: string | null; local: boolean }[]>('/api/providers'),
  chatgptLogin: (accountId?: string) =>
    request<LoginStart>('/api/subscriptions/chatgpt/login', {
      method: 'POST',
      body: json(accountId ? { account_id: Number(accountId) } : {}),
    }),
  claudeCheck: () => request<CliCheck>('/api/subscriptions/claude/check', { method: 'POST' }),
  claudeConnect: (body: { acknowledge_terms: boolean; config_dir?: string; oauth_token?: string }) =>
    request<Account>('/api/subscriptions/claude/connect', { method: 'POST', body: json(body) }),
  chatgptLoginStatus: (attemptId: string) =>
    request<LoginStatus>(`/api/subscriptions/chatgpt/login/${attemptId}`),
  createAccount: (body: {
    provider: string
    label: string
    kind: Account['kind']
    api_key?: string
    base_url_override?: string
  }) => request<Account>('/api/accounts', { method: 'POST', body: json(body) }),
  patchAccount: (
    id: string,
    body: Partial<Pick<Account, 'label' | 'tos_ack'>> & { enabled?: boolean },
  ) => request<Account>(`/api/accounts/${id}`, { method: 'PATCH', body: json(body) }),
  deleteAccount: (id: string) =>
    request<void>(`/api/accounts/${id}?confirm=true`, { method: 'DELETE' }),
  verifyAccount: (id: string) =>
    request<{ ok: boolean; detail: string }>(`/api/accounts/${id}/verify`, { method: 'POST' }),
  pools: () => request<Pool[]>('/api/pools'),
  groups: () => request<ModelGroup[]>('/api/groups'),
  groupSuggestions: () => request<GroupSuggestion[]>('/api/groups/suggestions'),
  saveGroup: (body: {
    name: string
    aliases: string[]
    entries: { account_id: number | string; model_id: string }[]
  }) => request<ModelGroup>('/api/groups', { method: 'PUT', body: json(body) }),
  deleteGroup: (name: string) => request<void>(`/api/groups/${encodeURIComponent(name)}`, { method: 'DELETE' }),
  putPool: (
    group: string,
    entries: { account_id: string; position: number; preferred: boolean }[],
  ) => request<Pool>(`/api/pools/${group}`, { method: 'PUT', body: json({ entries }) }),
  deletePool: (group: string) => request<void>(`/api/pools/${group}`, { method: 'DELETE' }),
  poolFromModel: (model_id: string) =>
    request<{ group: string; entries: number }>('/api/pools/from-model', {
      method: 'POST',
      body: json({ model_id }),
    }),
  testPool: (group: string) =>
    request<{ results: { account_id: string; ok: boolean; latency_ms: number; detail: string }[] }>(
      `/api/pools/${group}/test`,
      { method: 'POST' },
    ),
  usage: (params: {
    group?: string
    account?: string
    from?: string
    to?: string
    aggregate?: 'day' | 'month'
  }) => {
    const qs = new URLSearchParams()
    for (const [k, v] of Object.entries(params)) if (v) qs.set(k, v)
    const suffix = qs.toString()
    return request<UsageResponse>(`/api/usage${suffix ? `?${suffix}` : ''}`)
  },
  usageEvents: (params: { limit?: number; offset?: number }) => {
    const qs = new URLSearchParams()
    if (params.limit !== undefined) qs.set('limit', String(params.limit))
    if (params.offset !== undefined) qs.set('offset', String(params.offset))
    const suffix = qs.toString()
    return request<UsageEventsResponse>(`/api/usage/events${suffix ? `?${suffix}` : ''}`)
  },
  notifications: () => request<Notification[]>('/api/notifications'),
  memory: (q?: string) => request<MemoryView>(`/api/memory${q ? `?q=${encodeURIComponent(q)}` : ''}`),
  usageLimits: () => request<LimitsResponse>('/api/usage/limits'),
  forgetMemory: (q?: string) =>
    request<{ removed: number }>(`/api/memory${q ? `?q=${encodeURIComponent(q)}` : ''}`, { method: 'DELETE' }),
  readNotifications: (ids: string[]) =>
    request<void>('/api/notifications/read', { method: 'POST', body: json({ ids }) }),
  caps: () => request<Record<string, CapPut>>('/api/caps'),
  putCap: (accountId: string, body: CapPut) =>
    request<CapPut>(`/api/caps/${accountId}`, { method: 'PUT', body: json(body) }),
  settings: () => request<Settings>('/api/settings'),
  patchSettings: (body: Partial<Settings>) =>
    request<Settings>('/api/settings', { method: 'PATCH', body: json(body) }),
  catalog: () => request<CatalogModel[]>('/api/catalog'),
  clients: () => request<ClientsResponse>('/api/clients'),
  configureTool: (tool: string, project?: string) =>
    request<ConfigureResult>(`/api/configure/${tool}`, {
      method: 'POST',
      body: json(project ? { project } : {}),
    }),
  rollbackTool: (tool: string, project?: string) =>
    request<ConfigureResult>(`/api/configure/${tool}${project ? `?project=${encodeURIComponent(project)}` : ''}`, {
      method: 'DELETE',
    }),
}
