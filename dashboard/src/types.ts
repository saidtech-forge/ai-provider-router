export type Locale = 'en' | 'ar'

export type AccountKind = 'api_key' | 'oauth' | 'oauth_subscription'

export interface Subscription {
  id: 'chatgpt' | 'claude' | 'gemini'
  name: string
  cli: string
  cli_installed: boolean
  cli_version: string | null
  logged_in: boolean
  plan: string | null
  routable: boolean
  status: 'connected' | 'ready' | 'needs_setup' | 'blocked' | 'not_supported'
  reason: string
  next_step: string
  install_hint: string
  check?: CliCheck | null
}

export interface LoginStart {
  attempt_id: string
  authorize_url: string
  user_code?: string
}

export interface LoginStatus {
  status: 'pending' | 'done' | 'error'
  detail: string
  label: string
}

export type AccountState =
  | 'active'
  | 'unverified'
  | 'unhealthy'
  | 'cooling'
  | 'disabled'
  | 'quota_exhausted'
  | 'token_expired'
  | 'unsupported'

export interface AccountSummary {
  id: string
  provider: string
  display_provider?: string
  label: string
  kind: AccountKind
  state: AccountState
  disabled_reason: string | null
  cooldown_reason?: string | null
  cooldown_remaining_s?: number
  cooldown_until?: string | null
  plan_usage?: PlanUsage | null
}

export interface Cooldown {
  account_id: string
  remaining_s: number
  until?: string | null
  reason: string
}

export interface MemoryItem {
  id: number
  scope: string
  subject?: string
  content: string
  last_used_at?: string
  created_at?: string
}

export interface MemoryView {
  counts: Record<string, number>
  memories: MemoryItem[]
}

export interface PlanWindowStatus {
  name: string
  used_pct: number
  remaining_pct: number
  resets_at?: string | null
  status?: string | null
}

export interface CapStatus {
  kind: string
  limit: number
  used: number
  remaining: number
}

export interface ProviderBalance {
  remaining_usd?: number
  remaining_text?: string
  currency?: string
  windows?: { name: string; used_pct: number; remaining_pct: number }[]
}

export interface AccountLimits {
  account_id: number
  label: string
  provider: string
  kind: string
  state: string
  plan?: string | null
  disabled_reason?: string | null
  today: { requests: number; cost_micros: number }
  month: { requests: number; cost_micros: number }
  plan_windows?: PlanWindowStatus[] | null
  plan_windows_at?: string | null
  caps: CapStatus[]
  provider_balance?: ProviderBalance | null
  provider_exhausted?: boolean
}

export interface LimitsResponse {
  accounts: AccountLimits[]
}

export interface StatusResponse {
  version: string
  proxy_up: boolean
  port: number
  accounts: AccountSummary[]
  cooldowns: Cooldown[]
  catalog_freshness: string
  oauth_support: 'spike_pending'
}

export interface DoctorCheck {
  name: string
  ok: boolean
  detail: string
}

export interface DoctorResponse {
  checks: DoctorCheck[]
}

export interface Quota {
  kind: 'rpm' | 'daily_requests' | 'monthly_requests' | 'daily_usd' | 'monthly_usd'
  limit_value: number
  on_breach: 'demote' | 'disable'
}

export interface Account extends AccountSummary {
  tos_ack: boolean
  quotas: Quota[]
}

export interface PoolEntry {
  account_id: string
  position: number
  preferred: boolean
  label: string
  provider: string
  display_provider?: string
  state: AccountState
}

export interface PoolSuggestion {
  model_id: string
  providers: string[]
}

export interface Pool {
  group_name: string
  entries: PoolEntry[]
  suggestions: PoolSuggestion[]
}

export interface UsageRow {
  bucket: string
  requests: number
  tokens_in: number
  tokens_out: number
  cost_micros: number
  failovers: number
}

export interface UsageTotals {
  requests: number
  tokens_in: number
  tokens_out: number
  cost_micros: number
  failovers: number
  reused?: number
}

export interface UsageResponse {
  rows: UsageRow[]
  totals: UsageTotals
  unpriced_models?: string[]
}

export interface UsageEvent {
  ts: string
  account_label: string
  pool: string
  requested_model: string
  status: string
  estimated: boolean
  attempt_count: number
  failover_chain: string
  cost_micros: number
  latency_ms: number
}

export interface UsageEventsResponse {
  rows: UsageEvent[]
}

export type NotificationKind = 'failover' | 'cooldown' | 'quota' | 'health' | 'catalog'

export interface Notification {
  id: string
  ts: string
  kind: NotificationKind
  title: string
  detail: string
  read: boolean
}

export interface CapPut {
  kind: Quota['kind']
  limit_value: number
  on_breach: Quota['on_breach']
}

export interface Settings {
  port: number
  locale: Locale
  retention_days: number
  chain_depth: number
  timeouts: { connect_s: number; first_byte_s: number; idle_s: number }
  plan_web_tools?: boolean
  cache_ttl_1h?: boolean
  reuse_minutes?: number
  small_model?: string
  optimizer_enabled?: boolean
  memory_enabled?: boolean
  memory_extraction?: boolean
  memory_embedding?: string
  memory_retention_days?: number
}

export interface PlanWindow {
  utilization: number
  resets_at: string | null
  status: string
}

export interface PlanUsage {
  status: string
  at: string
  windows: Partial<Record<'five_hour' | 'seven_day', PlanWindow>>
}

export interface CliCheck {
  version: string
  ok: boolean
  detail: string
  at: string
}

export interface CatalogModel {
  provider: string
  model_id: string
  display_name: string
  status: 'new' | 'known' | 'retired'
  price_in_micros: number | null
  price_out_micros: number | null
  context_window?: number | null
  max_output?: number | null
  capabilities?: string[]
  description?: string
}

export interface GroupEntry {
  account_id: number | string
  account_label: string
  model_id: string
  position: number
}

export interface ModelGroup {
  name: string
  aliases: string[]
  entries: GroupEntry[]
}

export interface GroupSuggestion {
  name: string
  aliases: string[]
  entries: { account_id: number | string; account_label: string; model_id: string }[]
}

export interface ClientsResponse {
  snippets: { tool: string; config: string }[]
  limitations: { app: string; status: string; note: string }[]
  automatic?: string[]
  manual?: string[]
}

export interface ConfigureResult {
  ok: boolean
  detail: string
}
