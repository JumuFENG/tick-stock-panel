/** 实盘扩展专用端点与类型。 */
import { ApiError } from '@/lib/api'

export interface LiveStatus {
  configured: boolean
  url: string
  reachable: boolean
  running: boolean
  status: string
  accounts: string[]
  logged_in: boolean
  credit_enabled: boolean
  as_of: string
  code: string | null
  error: string | null
}

export interface LiveAccount {
  account: 'normal' | 'collat'
  type: 'normal' | 'credit_group'
  label: string
  total_assets: number | null
  available_cash: number | null
  financing_available: number | null
  total_liabilities: number | null
  currency: string
  as_of: string
}

export interface LivePosition {
  account: string
  symbol: string | null
  broker_code: string
  name: string
  qty: number
  available_qty: number
  cost_price: number | null
  last_price: number | null
  prev_close: number | null
  market_value: number | null
  pnl: number | null
  pnl_pct: number | null
  day_pnl: number | null
  day_pnl_pct: number | null
  price_source: 'realtime' | 'daily' | null
  price_date: string | null
  as_of: string
}

export interface LiveDeal {
  account: string
  date: string | null
  time: string | null
  symbol: string | null
  broker_code: string | null
  side: 'buy' | 'sell' | 'other'
  qty: number
  price: number | null
  amount: number | null
  broker_sid: string | null
  source: 'broker'
}

export interface LiveOrder {
  account: string
  broker_sid: string | null
  symbol: string | null
  broker_code: string | null
  name: string | null
  side: 'buy' | 'sell' | 'other'
  qty: number
  filled_qty: number
  price: number | null
  status: string | null
  created_at: string | null
  source: 'broker'
}

export interface FeeFields {
  commission_rate: number | null
  min_commission: number | null
  stamp_tax_rate: number | null
  transfer_fee_rate: number | null
}

export interface FeeSchedule extends FeeFields {
  configured: boolean
}

export interface LiveFees {
  credit_enabled: boolean
  normal: FeeSchedule
  credit: FeeSchedule
}

export interface LiveFeesInput {
  credit_enabled: boolean
  normal: FeeFields
  credit: FeeFields
}

export interface LiveWarning {
  account: string
  code: string
  name: string | null
  reason: string
}

export interface LiveOverview {
  status: LiveStatus
  accounts: LiveAccount[]
  positions: LivePosition[]
  deals: LiveDeal[]
  orders: LiveOrder[]
  warnings: LiveWarning[]
  fees: LiveFees
  estimated: boolean
  as_of: string
}

export interface SyncCandidate {
  code: string
  symbol: string | null
  name: string | null
  matched: boolean
  already_in_watchlist: boolean
  is_fund?: boolean
  reason?: string | null
}

export interface SyncPlan {
  account: string
  group_id: string | null
  group_name: string
  added: string[]
  existing: string[]
  candidates: SyncCandidate[]
}

export interface SyncSkipped {
  account: string
  code: string | null
  symbol: string | null
  name: string | null
  reason: string
}

export interface SyncResult {
  dry_run: boolean
  groups: SyncPlan[]
  skipped: SyncSkipped[]
}

export interface SyncRequest {
  accounts: string[]
  exclude_funds: boolean
  dry_run: boolean
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const controller = new AbortController()
  const timeout = window.setTimeout(() => controller.abort(), 30_000)
  try {
    const response = await fetch(`/api/custom/live-broker${path}`, {
      ...init,
      headers: init?.body === undefined ? init?.headers : { 'Content-Type': 'application/json', ...init.headers },
      signal: controller.signal,
    })
    const payload = await response.json().catch(() => null)
    if (!response.ok) {
      const detail = payload?.detail
      const message = typeof detail === 'string'
        ? detail
        : detail && typeof detail === 'object' && typeof detail.message === 'string'
          ? detail.message
          : `实盘请求失败 (${response.status})`
      throw new ApiError(response.status === 401 ? `未登录 (401)：${message}` : message, response.status)
    }
    return payload as T
  } catch (error) {
    if (controller.signal.aborted) throw new Error('实盘请求超时，请刷新后重试')
    throw error
  } finally {
    window.clearTimeout(timeout)
  }
}

export const liveKeys = {
  status: ['custom', 'live-broker', 'status'] as const,
  overview: ['custom', 'live-broker', 'overview'] as const,
  fees: ['custom', 'live-broker', 'fees'] as const,
}

export const liveApi = {
  status: () => request<LiveStatus>('/status'),
  overview: () => request<LiveOverview>('/overview'),
  fees: () => request<LiveFees>('/settings/fees'),
  saveFees: (body: LiveFeesInput) =>
    request<LiveFees>('/settings/fees', { method: 'PUT', body: JSON.stringify(body) }),
  saveUrl: (url: string) =>
    request<{ url: string; reachable: boolean; logged_in: boolean; error: string | null }>('/settings', {
      method: 'PUT',
      body: JSON.stringify({ url }),
    }),
  syncWatchlist: (body: SyncRequest) =>
    request<SyncResult>('/watchlist/sync', { method: 'POST', body: JSON.stringify(body) }),
}
