// @vitest-environment jsdom
import { act, createElement, type ComponentType } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import extension from './extension'
import { liveApi, type LiveOverview, type LiveStatus, type SyncResult } from './api'
import { api } from '@/lib/api'

vi.mock('./api', async importOriginal => ({
  ...(await importOriginal<typeof import('./api')>()),
  liveApi: {
    status: vi.fn(),
    overview: vi.fn(),
    fees: vi.fn(),
    saveFees: vi.fn(),
    saveUrl: vi.fn(),
    syncWatchlist: vi.fn(),
  },
}))

vi.mock('@/lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      watchlistBatchAdd: vi.fn(),
      watchlistGroupCreate: vi.fn(),
      watchlistGroups: vi.fn(),
      watchlistList: vi.fn(),
    },
  }
})

const LivePage = extension.routes!.find(route => route.id === 'live')!.component
const ImportSource = extension.slots!.find(slot => slot.name === 'watchlist.import.source')!.component

const status: LiveStatus = {
  configured: true,
  url: 'http://127.0.0.1:5888',
  reachable: true,
  running: true,
  status: 'success',
  accounts: ['normal'],
  logged_in: true,
  credit_enabled: false,
  as_of: '2026-11-05T10:00:00',
  code: null,
  error: null,
}

const overview: LiveOverview = {
  status,
  accounts: [{
    account: 'normal', type: 'normal', label: '普通账户', total_assets: 100000,
    available_cash: 5000, financing_available: null, total_liabilities: null,
    currency: 'CNY', as_of: '2026-11-05T10:00:00',
  }],
  positions: [{
    account: 'normal', symbol: '600000.SH', broker_code: '600000', name: '浦发银行',
    qty: 1000, available_qty: 800, cost_price: 8, last_price: 10, prev_close: 9.5,
    market_value: 10000, pnl: 2000, pnl_pct: 0.25, day_pnl: 500,
    day_pnl_pct: 500 / (1000 * 9.5),
    price_source: 'realtime', price_date: '2026-11-05', as_of: '2026-11-05T10:00:00',
  }],
  deals: [],
  orders: [],
  warnings: [],
  fees: {
    credit_enabled: true,
    normal: { commission_rate: null, min_commission: null, stamp_tax_rate: null, transfer_fee_rate: null, configured: false },
    credit: { commission_rate: null, min_commission: null, stamp_tax_rate: null, transfer_fee_rate: null, configured: false },
  },
  estimated: true,
  as_of: '2026-11-05T10:00:00',
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.mocked(liveApi.status).mockResolvedValue(status)
  vi.mocked(liveApi.overview).mockResolvedValue(overview)
  vi.mocked(liveApi.fees).mockResolvedValue(overview.fees)
  vi.mocked(api.watchlistGroups).mockResolvedValue({ groups: [] })
  vi.mocked(api.watchlistList).mockResolvedValue({ symbols: [] })
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
})

afterEach(async () => {
  await act(async () => root.unmount())
  qc.clear()
  host.remove()
  vi.clearAllMocks()
})

async function flush() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)) })
}

async function render(component: ComponentType<any>, props: any = {}) {
  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(MemoryRouter, { initialEntries: ['/live'] }, createElement(component, props))),
  ))
  await flush()
}

function click(text: string) {
  const target = [...document.querySelectorAll('button')].find(item =>
    item.textContent?.includes(text) || item.title === text || item.getAttribute('aria-label') === text,
  )
  expect(target).toBeTruthy()
  return act(async () => (target as HTMLButtonElement).click())
}

it('shows the unreachable state instead of empty balances', async () => {
  vi.mocked(liveApi.status).mockResolvedValue({
    ...status, reachable: false, logged_in: false, accounts: [], code: 'broker_not_running', error: '无法连接 pyphon',
  })
  vi.mocked(liveApi.overview).mockRejectedValue(new Error('无法连接 pyphon'))

  await render(LivePage)

  expect(host.textContent).toContain('未连接 pyphon')
  expect(host.textContent).toContain('无法连接 pyphon')
  expect(host.textContent).not.toContain('总资产')
})

it('renders broker snapshot balances and positions', async () => {
  await render(LivePage)

  expect(host.textContent).toContain('普通账户')
  expect(host.textContent).toContain('100,000.00')
  expect(host.textContent).toContain('浦发银行')
  expect(host.textContent).toContain('更新于')
})

it('separates normal and credit positions into account groups', async () => {
  const collat = {
    ...overview.positions[0],
    account: 'collat',
    symbol: '000001.SZ',
    broker_code: '000001',
    name: '平安银行',
  }
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    accounts: [...overview.accounts, {
      ...overview.accounts[0], account: 'collat', type: 'credit_group', label: '信用账户',
      total_assets: 150000, financing_available: 3000, total_liabilities: 50000,
    }],
    positions: [...overview.positions, collat],
  })

  await render(LivePage)

  const text = document.querySelector('table')?.textContent ?? ''
  expect(text).toContain('普通账户')
  expect(text).toContain('信用账户')
  expect(text.indexOf('普通账户')).toBeLessThan(text.indexOf('信用账户'))
  expect(text).toContain('浦发银行')
  expect(text).toContain('平安银行')
})

it('filters positions when only one account card is selected', async () => {
  const collat = {
    ...overview.positions[0],
    account: 'collat',
    symbol: '000001.SZ',
    broker_code: '000001',
    name: '平安银行',
  }
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    accounts: [...overview.accounts, {
      ...overview.accounts[0], account: 'collat', type: 'credit_group', label: '信用账户',
    }],
    positions: [...overview.positions, collat],
  })

  await render(LivePage)
  await click('普通账户')

  let text = document.querySelector('table')?.textContent ?? ''
  expect(text).toContain('平安银行')
  expect(text).not.toContain('浦发银行')

  await click('普通账户')
  text = document.querySelector('table')?.textContent ?? ''
  expect(text).toContain('浦发银行')
  expect(text).toContain('平安银行')
})

it('puts warnings on the matching position instead of a summary block', async () => {
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    warnings: [{
      account: 'normal', code: '600000', name: '浦发银行', reason: '暂无面板最新价，盈亏不可用',
    }],
  })

  await render(LivePage)

  expect(host.querySelector('[title="暂无面板最新价，盈亏不可用"]')).toBeTruthy()
  expect(host.textContent).not.toContain('1 条提示')
})

it('sorts by market value desc, asc, then back to default', async () => {
  const other = {
    ...overview.positions[0],
    symbol: '000001.SZ',
    broker_code: '000001',
    name: '平安银行',
    market_value: 5000,
    pnl: -500,
    pnl_pct: -0.1,
    day_pnl: -100,
    day_pnl_pct: -0.01,
  }
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    positions: [...overview.positions, other],
  })

  await render(LivePage)
  const order = () => {
    const text = document.querySelector('table')?.textContent ?? ''
    return [text.indexOf('浦发银行'), text.indexOf('平安银行')]
  }

  expect(order()[0]).toBeLessThan(order()[1])
  await click('市值')
  expect(order()[0]).toBeLessThan(order()[1])
  await click('市值')
  expect(order()[0]).toBeGreaterThan(order()[1])
  await click('市值')
  expect(order()[0]).toBeLessThan(order()[1])
})

it('sorts the symbol column by code only', async () => {
  const row = (name: string, broker: string) => ({
    ...overview.positions[0],
    symbol: `${broker}.SH`,
    broker_code: broker,
    name,
  })
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    // 名称顺序与代码顺序相反，确认表头只按代码排序。
    positions: [
      row('乙公司', '600002'),
      row('甲公司', '600003'),
      row('丙公司', '600001'),
    ],
  })

  await render(LivePage)
  const order = () => {
    const text = document.querySelector('table')?.textContent ?? ''
    return ['甲公司', '乙公司', '丙公司'].map(name => text.indexOf(name))
  }
  const expectOrder = (names: string[]) => {
    const indexes = order()
    const all = ['甲公司', '乙公司', '丙公司']
    expect(names.map(name => indexes[all.indexOf(name)])).toEqual([...indexes].sort((a, b) => a - b))
  }

  expectOrder(['乙公司', '甲公司', '丙公司'])
  await click('标的')
  expectOrder(['甲公司', '乙公司', '丙公司'])
  await click('标的')
  expectOrder(['丙公司', '乙公司', '甲公司'])
  await click('标的')
  expectOrder(['乙公司', '甲公司', '丙公司'])
})

it('cycles PnL sorting value desc/asc, percent desc/asc, then default', async () => {
  const row = (name: string, broker: string, market: number, pnl: number, pct: number) => ({
    ...overview.positions[0],
    symbol: `${broker}.SH`,
    broker_code: broker,
    name,
    market_value: market,
    pnl,
    pnl_pct: pct,
  })
  vi.mocked(liveApi.overview).mockResolvedValue({
    ...overview,
    positions: [
      row('甲公司', '600001', 3000, 1000, 0.01),
      row('乙公司', '600002', 2000, 500, 0.5),
      row('丙公司', '600003', 1000, 100, 0.3),
    ],
  })

  await render(LivePage)
  const order = () => {
    const text = document.querySelector('table')?.textContent ?? ''
    return ['甲公司', '乙公司', '丙公司'].map(name => text.indexOf(name))
  }
  const header = () => [...document.querySelectorAll('th button')]
    .find(item => item.textContent?.includes('浮动盈亏'))?.textContent ?? ''

  const expectOrder = (names: string[]) => {
    const indexes = order()
    const all = ['甲公司', '乙公司', '丙公司']
    const actual = names.map(name => indexes[all.indexOf(name)])
    expect(actual).toEqual([...indexes].sort((a, b) => a - b))
  }

  await click('浮动盈亏')
  expectOrder(['甲公司', '乙公司', '丙公司'])
  await click('浮动盈亏')
  expectOrder(['丙公司', '乙公司', '甲公司'])
  await click('浮动盈亏')
  expect(header()).toContain('%')
  expectOrder(['乙公司', '丙公司', '甲公司'])
  await click('浮动盈亏')
  expectOrder(['甲公司', '丙公司', '乙公司'])
  await click('浮动盈亏')
  expect(header()).not.toContain('%')
  expectOrder(['甲公司', '乙公司', '丙公司'])
})

it('adds live positions to the shared candidate list with account groups', async () => {
  const result: SyncResult = {
    dry_run: true,
    groups: [
      {
        account: 'normal', group_id: null, group_name: '实盘·普通',
        added: ['600000.SH'], existing: [],
        candidates: [{
          code: '600000', symbol: '600000.SH', name: '浦发银行',
          matched: true, already_in_watchlist: false,
        }],
      },
      {
        account: 'collat', group_id: null, group_name: '实盘·信用',
        added: [], existing: ['600000.SH'],
        candidates: [{
          code: '600000', symbol: '600000.SH', name: '浦发银行',
          matched: true, already_in_watchlist: true,
        }],
      },
    ],
    skipped: [{
      account: 'normal', code: '510300', symbol: '510300.SH', name: '沪深300ETF', reason: '基金/ETF 已排除',
    }],
  }
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue(result)

  const addCandidates = vi.fn()
  await render(ImportSource, { addCandidates })
  await click('从实盘导入')

  expect(liveApi.syncWatchlist).toHaveBeenCalledWith({
    accounts: ['normal', 'collat'], exclude_funds: false, dry_run: true,
  })
  expect(addCandidates).toHaveBeenCalledWith([{
    code: '600000', symbol: '600000.SH', name: '浦发银行',
    matched: true, already_in_watchlist: false,
    group_names: ['实盘·普通', '实盘·信用'],
    accounts: ['normal', 'credit'],
  }])
  expect(document.querySelector('[role="dialog"]')).toBeNull()
})

it('syncs live positions from the page dialog into their account groups', async () => {
  const result: SyncResult = {
    dry_run: true,
    groups: [{
      account: 'normal', group_id: null, group_name: '实盘·普通',
      added: ['600000.SH'], existing: [],
      candidates: [{
        code: '600000', symbol: '600000.SH', name: '浦发银行',
        matched: true, already_in_watchlist: false,
      }],
    }],
    skipped: [],
  }
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue(result)
  vi.mocked(api.watchlistGroupCreate).mockResolvedValue({
    groups: [{ id: 'g1', name: '实盘·普通', color: 'sky' }],
    group: { id: 'g1', name: '实盘·普通', color: 'sky' },
  })
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await render(LivePage)
  await click('同步到自选')
  await flush()

  expect(liveApi.syncWatchlist).toHaveBeenCalledWith({
    accounts: ['normal', 'collat'], exclude_funds: false, dry_run: true,
  })
  expect(host.textContent).toContain('浦发银行')

  await click('导入所选')
  await flush()
  expect(api.watchlistGroupCreate).toHaveBeenCalledWith('实盘·普通', expect.any(String))
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, ['g1'])
})

it('filters sync candidates by account and funds without refetching', async () => {
  const result: SyncResult = {
    dry_run: true,
    groups: [
      {
        account: 'normal', group_id: null, group_name: '实盘·普通',
        added: [], existing: [],
        candidates: [
          { code: '600000', symbol: '600000.SH', name: '浦发银行', matched: true, already_in_watchlist: false, is_fund: false },
          { code: '510300', symbol: '510300.SH', name: '沪深300ETF', matched: true, already_in_watchlist: false, is_fund: true },
        ],
      },
      {
        account: 'collat', group_id: null, group_name: '实盘·信用',
        added: [], existing: [],
        candidates: [
          { code: '000001', symbol: '000001.SZ', name: '平安银行', matched: true, already_in_watchlist: false, is_fund: false },
        ],
      },
    ],
    skipped: [],
  }
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue(result)

  await render(LivePage)
  await click('同步到自选')
  await flush()

  const dialog = () => document.querySelector('[role="dialog"]') as HTMLElement
  expect(liveApi.syncWatchlist).toHaveBeenCalledTimes(1)
  expect(dialog().textContent).toContain('普通账户')
  expect(dialog().textContent).toContain('信用账户')
  expect(dialog().textContent).toContain('实盘·普通')
  expect(dialog().textContent).not.toContain('实盘·信用')
  expect(dialog().textContent).toContain('浦发银行')
  expect(dialog().textContent).not.toContain('平安银行')
  expect(dialog().textContent).not.toContain('沪深300ETF')

  const radios = () => [...dialog().querySelectorAll('input[type="radio"]')] as HTMLInputElement[]
  await act(async () => radios()[1].click())
  expect(dialog().textContent).toContain('平安银行')
  expect(dialog().textContent).not.toContain('浦发银行')
  expect(dialog().textContent).toContain('实盘·信用')
  expect(dialog().textContent).not.toContain('实盘·普通')

  await act(async () => radios()[0].click())
  const fundLabel = [...dialog().querySelectorAll('label')]
    .find(item => item.textContent?.includes('导入基金/ETF'))
  await act(async () => (fundLabel?.querySelector('input') as HTMLInputElement).click())
  expect(dialog().textContent).toContain('沪深300ETF')
  expect(liveApi.syncWatchlist).toHaveBeenCalledTimes(1)
})

it('shows both live group chips once the groups already exist', async () => {
  vi.mocked(api.watchlistGroups).mockResolvedValue({
    groups: [
      { id: 'g1', name: '实盘·普通', color: 'sky' },
      { id: 'g2', name: '实盘·信用', color: 'amber' },
    ],
  })
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue({
    dry_run: true,
    groups: [
      {
        account: 'normal', group_id: null, group_name: '实盘·普通',
        added: [], existing: [],
        candidates: [
          { code: '600000', symbol: '600000.SH', name: '浦发银行', matched: true, already_in_watchlist: false },
        ],
      },
      {
        account: 'collat', group_id: null, group_name: '实盘·信用',
        added: [], existing: [],
        candidates: [
          { code: '000001', symbol: '000001.SZ', name: '平安银行', matched: true, already_in_watchlist: false },
        ],
      },
    ],
    skipped: [],
  })

  await render(LivePage)
  await click('同步到自选')
  await flush()

  const dialog = document.querySelector('[role="dialog"]') as HTMLElement
  const chip = (name: string) =>
    [...dialog.querySelectorAll('button')].find(item => item.textContent?.includes(name)) as HTMLButtonElement
  expect(dialog.textContent).toContain('实盘·普通')
  expect(dialog.textContent).toContain('实盘·信用')
  expect(chip('实盘·普通').getAttribute('aria-pressed')).toBe('true')
  expect(chip('实盘·信用').getAttribute('aria-pressed')).toBe('false')

  const radios = [...dialog.querySelectorAll('input[type="radio"]')] as HTMLInputElement[]
  await act(async () => radios[1].click())
  expect(chip('实盘·普通').getAttribute('aria-pressed')).toBe('false')
  expect(chip('实盘·信用').getAttribute('aria-pressed')).toBe('true')
})

it('imports only into the selected live groups', async () => {
  vi.mocked(api.watchlistGroups).mockResolvedValue({
    groups: [
      { id: 'g1', name: '实盘·普通', color: 'sky' },
      { id: 'g2', name: '实盘·信用', color: 'amber' },
    ],
  })
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue({
    dry_run: true,
    groups: [
      {
        account: 'normal', group_id: null, group_name: '实盘·普通',
        added: [], existing: [],
        candidates: [
          { code: '600000', symbol: '600000.SH', name: '浦发银行', matched: true, already_in_watchlist: false },
        ],
      },
      {
        account: 'collat', group_id: null, group_name: '实盘·信用',
        added: [], existing: [],
        candidates: [
          { code: '600000', symbol: '600000.SH', name: '浦发银行', matched: true, already_in_watchlist: false },
        ],
      },
    ],
    skipped: [],
  })
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await render(LivePage)
  await click('同步到自选')
  await flush()

  await click('导入所选')
  await flush()

  expect(api.watchlistGroupCreate).not.toHaveBeenCalled()
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, ['g1'])
})

it('does not import into a live group the user unselected', async () => {
  vi.mocked(api.watchlistGroups).mockResolvedValue({
    groups: [
      { id: 'g1', name: '实盘·普通', color: 'sky' },
      { id: 'g2', name: '实盘·信用', color: 'amber' },
    ],
  })
  vi.mocked(liveApi.syncWatchlist).mockResolvedValue({
    dry_run: true,
    groups: [{
      account: 'normal', group_id: null, group_name: '实盘·普通',
      added: [], existing: [],
      candidates: [
        { code: '600000', symbol: '600000.SH', name: '浦发银行', matched: true, already_in_watchlist: false },
      ],
    }],
    skipped: [],
  })
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await render(LivePage)
  await click('同步到自选')
  await flush()

  const dialog = () => document.querySelector('[role="dialog"]') as HTMLElement
  const normalChip = [...dialog().querySelectorAll('button')]
    .find(item => item.textContent?.includes('实盘·普通')) as HTMLButtonElement
  expect(normalChip.getAttribute('aria-pressed')).toBe('true')
  await act(async () => normalChip.click())
  expect(normalChip.getAttribute('aria-pressed')).toBe('false')

  await click('导入所选')
  await flush()

  expect(api.watchlistGroupCreate).not.toHaveBeenCalled()
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, [])
})
