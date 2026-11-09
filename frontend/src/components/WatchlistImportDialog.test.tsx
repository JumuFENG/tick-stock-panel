// @vitest-environment jsdom
import { act, createElement } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { WatchlistImportDialog } from './WatchlistImportDialog'
import { api, type WatchlistImportCandidate } from '@/lib/api'
import { finalizeFrontendExtensions, loadFrontendExtensions } from '@/extensions/registry'
import type { FrontendExtension } from '@/extensions/types'

vi.mock('@/lib/api', async importOriginal => {
  const actual = await importOriginal<typeof import('@/lib/api')>()
  return {
    ...actual,
    api: {
      ...actual.api,
      watchlistBatchAdd: vi.fn(),
      watchlistGroupAddMember: vi.fn(),
      watchlistGroupCreate: vi.fn(),
      watchlistGroups: vi.fn(),
      watchlistList: vi.fn(),
    },
  }
})

// 注册一个假来源插槽，模拟实盘把候选并入批量导入列表。
await loadFrontendExtensions({
  'test-live-source': async () => ({
    default: {
      id: 'test.live-source',
      apiVersion: 1,
      slots: [{
        name: 'watchlist.import.source',
        id: 'test-live-candidates',
        component: ({ addCandidates }: { addCandidates: (c: WatchlistImportCandidate[]) => void }) =>
          createElement(
            'button',
            {
              onClick: () => addCandidates([{
                code: '600000', symbol: '600000.SH', name: '浦发银行',
                matched: true, already_in_watchlist: false, group_names: ['实盘·普通'],
              }]),
            },
            '从实盘导入',
          ),
      }],
    } as unknown as FrontendExtension,
  }),
})
finalizeFrontendExtensions(new Set())

let host: HTMLDivElement
let root: Root
let qc: QueryClient

beforeEach(() => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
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

async function clickText(text: string) {
  const target = [...document.querySelectorAll('button')].find(item => item.textContent?.includes(text))
  expect(target).toBeTruthy()
  await act(async () => (target as HTMLButtonElement).click())
}

it('creates the live default group on import and adds the selected positions', async () => {
  vi.mocked(api.watchlistGroupCreate).mockResolvedValue({
    groups: [{ id: 'g1', name: '实盘·普通', color: 'sky' }],
    group: { id: 'g1', name: '实盘·普通', color: 'sky' },
  })
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(WatchlistImportDialog, {
        open: true,
        onClose: vi.fn(),
        groups: [],
        existingBySymbol: new Map<string, string[]>(),
      })),
  ))

  await clickText('从实盘导入')

  const confirm = [...document.querySelectorAll('button')]
    .find(item => item.textContent?.includes('导入所选')) as HTMLButtonElement
  expect(confirm.textContent).toContain('(1)')
  await act(async () => confirm.click())

  expect(api.watchlistGroupCreate).toHaveBeenCalledWith('实盘·普通', expect.any(String))
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, ['g1'])
})

it('only adds the group for symbols already in the watchlist', async () => {
  vi.mocked(api.watchlistGroupCreate).mockResolvedValue({
    groups: [{ id: 'g1', name: '实盘·普通', color: 'sky' }],
    group: { id: 'g1', name: '实盘·普通', color: 'sky' },
  })
  vi.mocked(api.watchlistGroupAddMember).mockResolvedValue({ symbols: [] })

  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(WatchlistImportDialog, {
        open: true,
        onClose: vi.fn(),
        groups: [],
        existingBySymbol: new Map([['600000.SH', []]]),
      })),
  ))

  await clickText('从实盘导入')
  await clickText('导入所选')

  expect(api.watchlistBatchAdd).not.toHaveBeenCalled()
  expect(api.watchlistGroupAddMember).toHaveBeenCalledWith('g1', '600000.SH')
})

it('does not import into a live group chip the user unselected', async () => {
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(WatchlistImportDialog, {
        open: true,
        onClose: vi.fn(),
        groups: [{ id: 'g1', name: '实盘·普通', color: 'sky' }],
        existingBySymbol: new Map<string, string[]>(),
      })),
  ))

  await clickText('从实盘导入')

  const chip = [...document.querySelectorAll('button')]
    .find(item => item.textContent?.includes('实盘·普通')) as HTMLButtonElement
  expect(chip.getAttribute('aria-pressed')).toBe('true')
  await act(async () => chip.click())
  expect(chip.getAttribute('aria-pressed')).toBe('false')

  await clickText('导入所选')

  expect(api.watchlistGroupCreate).not.toHaveBeenCalled()
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, [])
})

it('does not add to the live group page it was opened from after unselecting', async () => {
  vi.mocked(api.watchlistBatchAdd).mockResolvedValue({ symbols: [], added: 1 })

  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(WatchlistImportDialog, {
        open: true,
        onClose: vi.fn(),
        groupId: 'g1',
        groups: [{ id: 'g1', name: '实盘·普通', color: 'sky' }],
        existingBySymbol: new Map<string, string[]>(),
      })),
  ))

  await clickText('从实盘导入')

  const chip = [...document.querySelectorAll('button')]
    .find(item => item.textContent?.includes('实盘·普通')) as HTMLButtonElement
  expect(chip.getAttribute('aria-pressed')).toBe('true')
  await act(async () => chip.click())
  expect(chip.getAttribute('aria-pressed')).toBe('false')

  await clickText('导入所选')

  expect(api.watchlistGroupCreate).not.toHaveBeenCalled()
  expect(api.watchlistBatchAdd).toHaveBeenCalledWith(['600000.SH'], '', undefined, [])
})

it('keeps both source buttons visible and swaps live candidates for the code box', async () => {
  await act(async () => root.render(
    createElement(QueryClientProvider, { client: qc },
      createElement(WatchlistImportDialog, {
        open: true,
        onClose: vi.fn(),
        groups: [],
        existingBySymbol: new Map<string, string[]>(),
      })),
  ))

  const sourceButton = [...document.querySelectorAll('button')]
    .find(item => item.textContent?.includes('从实盘导入'))!
  const pasteButton = [...document.querySelectorAll('button')]
    .find(item => item.textContent?.includes('粘贴证券代码'))!
  expect(sourceButton.closest('div.flex.items-center.gap-2')).toBe(pasteButton.parentElement)
  expect(pasteButton.parentElement?.textContent).toContain('或')

  await clickText('从实盘导入')
  expect(document.body.textContent).toContain('浦发银行')
  expect(document.querySelector('textarea')).toBeNull()

  await clickText('粘贴证券代码')
  expect(document.querySelector('textarea')).toBeTruthy()
  expect([...document.querySelectorAll('button')]
    .some(item => item.textContent?.includes('从实盘导入'))).toBe(true)
  expect(document.body.textContent).not.toContain('浦发银行')

  await clickText('从实盘导入')
  expect(document.querySelector('textarea')).toBeNull()
  expect(document.body.textContent).toContain('浦发银行')
})
