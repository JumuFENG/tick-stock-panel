// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from '@/lib/api'
import { finalizeFrontendExtensions } from '@/extensions/registry'
import { SettingsDataSourcesPanel } from './DataSources'

// 只需渲染路径上的 4 个查询; 其余方法一律返回空对象 (mutation/轮询不触发)。
// 按 key 记忆化, 否则每次读属性都是一个新 mock, 测试里设的返回值落不到组件那次调用上。
vi.mock('@/lib/api', () => {
  const fns = new Map<string, unknown>()
  return {
    api: new Proxy({}, {
      get: (_target, key: string) => {
        if (!fns.has(key)) fns.set(key, vi.fn(async () => ({})))
        return fns.get(key)
      },
    }) as unknown as typeof import('@/lib/api').api,
  }
})

let host: HTMLDivElement
let root: Root
let client: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  finalizeFrontendExtensions(new Set())  // ExtensionSlot 要求注册表已冻结
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.mocked(api.preferences).mockResolvedValue({} as never)
  vi.mocked(api.dataSources).mockResolvedValue({ builtin: [], plugins: [], custom: [], errors: [] } as never)
})

afterEach(async () => {
  await act(async () => root.unmount())
  client.clear()
  host.remove()
})

// 回归: timeshare 的 tf_tier 在后端是 null (TickFlow 结构性不提供)。
// 曾把 null 当 string 传给 tierStyle → label.split 抛错 → 整个应用白屏 (无错误边界)。
it('tf_tier=null 的能力不会让数据源页崩溃', async () => {
  vi.mocked(api.capabilityMatrix).mockResolvedValue({
    tickflow_tier: 'expert',
    capabilities: [
      { id: 'minute', label: '分钟K', desc: '', field: 'minute_data_provider', default: 'tickflow', tf_tier: 'pro', tf_available: true, usable: true, current: 'tickflow', current_display: 'TickFlow', effective: 'tickflow', effective_display: 'TickFlow', candidates: [], pending: [] },
      { id: 'timeshare', label: '分时', desc: '', field: 'timeshare_data_provider', default: 'pylone', tf_tier: null, tf_available: false, usable: true, current: 'pylone', current_display: 'pylone', effective: 'pylone', effective_display: 'pylone', candidates: [], pending: [] },
    ],
  } as never)
  vi.mocked(api.capabilities).mockResolvedValue({ capabilities: {}, label: 'Expert' } as never)

  await act(async () => root.render(<QueryClientProvider client={client}><SettingsDataSourcesPanel /></QueryClientProvider>))

  // 档位表渲染到「分时」且给出「仅插件」, 页面树仍挂着
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  expect(host.textContent).toContain('仅插件')
  expect(host.textContent).toContain('分时')
})
