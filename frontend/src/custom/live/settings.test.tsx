// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { LiveBrokerSettings } from './settings'
import { liveApi, type LiveFees, type LiveStatus } from './api'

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

const status: LiveStatus = {
  configured: true,
  url: 'http://127.0.0.1:5888',
  reachable: true,
  running: true,
  status: 'success',
  accounts: ['normal', 'collat'],
  logged_in: true,
  credit_enabled: true,
  as_of: '2026-11-05T10:00:00',
  code: null,
  error: null,
}

const fees: LiveFees = {
  credit_enabled: true,
  normal: {
    commission_rate: 0.00025, min_commission: 5,
    stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001, configured: true,
  },
  credit: {
    commission_rate: 0.0005, min_commission: 5,
    stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001, configured: true,
  },
}

let host: HTMLDivElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.mocked(liveApi.status).mockResolvedValue(status)
  vi.mocked(liveApi.fees).mockResolvedValue(fees)
  vi.mocked(liveApi.saveFees).mockResolvedValue(fees)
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

async function render() {
  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc }, createElement(LiveBrokerSettings)),
  ))
  await flush()
}

function findButton(text: string) {
  const target = [...document.querySelectorAll('button')].find(item => item.textContent?.includes(text))
  expect(target).toBeTruthy()
  return target as HTMLButtonElement
}

it('saves separate normal and credit fees plus the credit toggle', async () => {
  await render()

  expect(host.textContent).toContain('普通账户')
  expect(host.textContent).toContain('信用账户')

  await act(async () => findButton('保存设置').click())
  expect(liveApi.saveFees).toHaveBeenLastCalledWith({
    credit_enabled: true,
    normal: {
      commission_rate: 0.00025, min_commission: 5,
      stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001,
    },
    credit: {
      commission_rate: 0.0005, min_commission: 5,
      stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001,
    },
  })

  const toggle = host.querySelector('[role="switch"]') as HTMLButtonElement
  expect(toggle).toBeTruthy()
  vi.mocked(liveApi.saveFees).mockResolvedValueOnce({ ...fees, credit_enabled: false })
  await act(async () => toggle.click())
  await flush()
  await act(async () => findButton('保存设置').click())

  expect(liveApi.saveFees).toHaveBeenLastCalledWith({
    credit_enabled: false,
    normal: {
      commission_rate: 0.00025, min_commission: 5,
      stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001,
    },
    credit: {
      commission_rate: 0.0005, min_commission: 5,
      stamp_tax_rate: 0.0005, transfer_fee_rate: 0.00001,
    },
  })
})
