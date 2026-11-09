/** 实盘镜像 (P1 只读)：pyphon 快照 + 当日委托，可同步持仓到自选。不轮询，进页面加载一次。 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, ListPlus, Loader2, Radio, RefreshCw, Settings, Wallet, X } from 'lucide-react'
import { Modal } from '@/components/Modal'
import { PageHeader } from '@/components/PageHeader'
import { toast } from '@/components/Toast'
import { WatchlistCandidateList, candidateRowState } from '@/components/WatchlistCandidateList'
import { WatchlistGroupPicker, LIVE_GROUP_BY_ACCOUNT, visibleLiveGroups } from '@/components/WatchlistGroupPicker'
import { cn } from '@/lib/cn'
import { fmtPct, fmtPrice, priceColorClass } from '@/lib/format'
import { api, type WatchlistImportCandidate } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useImportCandidates } from '@/lib/useImportCandidates'
import type { FrontendExtension, FrontendSlotRegistration } from '@/extensions/types'

import {
  liveApi,
  liveKeys,
  type LiveAccount,
  type LiveOrder,
  type LivePosition,
  type LiveStatus,
  type LiveWarning,
  type SyncResult,
} from './api'


const ACCOUNT_LABEL: Record<string, string> = { normal: '普通', collat: '信用' }
const SIDE_LABEL: Record<string, string> = { buy: '买入', sell: '卖出', other: '其他' }

function money(value: number | null | undefined): string {
  if (value == null || Number.isNaN(value)) return '—'
  return value.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/** 实盘持仓 → 批量导入候选，同一标的在多个账户时合并分组与账户。 */
function toLiveCandidates(result: SyncResult): WatchlistImportCandidate[] {
  const bySymbol = new Map<string, WatchlistImportCandidate>()
  for (const plan of result.groups) {
    const account = plan.account === 'collat' ? 'credit' : plan.account
    for (const row of plan.candidates ?? []) {
      const key = row.symbol ?? row.code
      const prev = bySymbol.get(key)
      if (!prev) {
        bySymbol.set(key, { ...row, group_names: [plan.group_name], accounts: [account] })
        continue
      }
      bySymbol.set(key, {
        ...prev,
        group_names: [...new Set([...(prev.group_names ?? []), plan.group_name])],
        accounts: [...new Set([...(prev.accounts ?? []), account])],
        is_fund: prev.is_fund || row.is_fund,
      })
    }
  }
  return [...bySymbol.values()]
}

function cnNow(): Date {
  return new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Shanghai' }))
}

function inTradingSession(now: Date): boolean {
  const day = now.getDay()
  if (day === 0 || day === 6) return false
  const minutes = now.getHours() * 60 + now.getMinutes()
  return (minutes >= 570 && minutes <= 690) || (minutes >= 780 && minutes <= 900)
}

function phaseOf(status: LiveStatus | undefined): { label: string; tone: string } {
  if (!status) return { label: '连接中', tone: 'bg-muted/10 text-muted' }
  if (!status.reachable) return { label: '未连接', tone: 'bg-danger/10 text-danger' }
  if (!status.logged_in) return { label: '未登录', tone: 'bg-warning/10 text-warning' }
  return inTradingSession(cnNow())
    ? { label: '交易中', tone: 'bg-success/10 text-success' }
    : { label: '非交易时段', tone: 'bg-muted/10 text-muted' }
}

function AccountCard({
  account,
  selected,
  onToggle,
}: {
  account: LiveAccount
  selected: boolean
  onToggle: () => void
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-pressed={selected}
      className={cn(
        'rounded-card border bg-surface p-4 text-left transition-colors',
        selected ? 'border-accent bg-accent/5' : 'border-border hover:border-accent/50',
      )}
    >
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Wallet className="h-4 w-4 text-accent" />
          <span className="text-sm font-medium">{account.label}</span>
        </div>
        <span className="rounded-full bg-elevated px-2 py-0.5 text-[10px] text-muted">
          {account.type === 'credit_group' ? '担保品 + 融资' : '普通'}
        </span>
      </div>
      <div className="mt-3 grid grid-cols-2 gap-3 text-xs">
        <div>
          <div className="text-muted">总资产</div>
          <div className="mt-0.5 font-mono text-base text-foreground">{money(account.total_assets)}</div>
        </div>
        <div>
          <div className="text-muted">可用资金</div>
          <div className="mt-0.5 font-mono text-base text-foreground">{money(account.available_cash)}</div>
        </div>
        {account.type === 'credit_group' && (
          <>
            <div>
              <div className="text-muted">融资可用</div>
              <div className="mt-0.5 font-mono text-sm text-foreground">{money(account.financing_available)}</div>
            </div>
            <div>
              <div className="text-muted">总负债</div>
              <div className="mt-0.5 font-mono text-sm text-foreground">{money(account.total_liabilities)}</div>
            </div>
          </>
        )}
      </div>
      <div className="mt-3 text-[10px] text-muted">更新于 {account.as_of.replace('T', ' ')}</div>
    </button>
  )
}

type SortDir = 'desc' | 'asc'

type PositionSort =
  | { key: 'name' | 'qty' | 'cost' | 'price' | 'market_value'; dir: SortDir }
  | { key: 'pnl' | 'day_pnl'; dir: SortDir; field: 'value' | 'pct' }

const DUAL_SORT_STEPS = [
  { dir: 'desc', field: 'value' },
  { dir: 'asc', field: 'value' },
  { dir: 'desc', field: 'pct' },
  { dir: 'asc', field: 'pct' },
] as const

function nextPositionSort(current: PositionSort | null, key: PositionSort['key']): PositionSort | null {
  if (key === 'pnl' || key === 'day_pnl') {
    if (!current || current.key !== key || !('field' in current)) {
      return { key, dir: 'desc', field: 'value' }
    }
    const index = DUAL_SORT_STEPS.findIndex(step => step.dir === current.dir && step.field === current.field)
    if (index === DUAL_SORT_STEPS.length - 1) return null
    return { key, ...DUAL_SORT_STEPS[index + 1] }
  }
  if (current?.key !== key) return { key, dir: 'desc' }
  if (current.dir === 'desc') return { key, dir: 'asc' }
  return null
}

function positionSortValue(row: LivePosition, sort: PositionSort): string | number | null {
  switch (sort.key) {
    case 'name':
      return row.broker_code
    case 'qty':
      return row.qty
    case 'cost':
      return row.cost_price
    case 'price':
      return row.last_price
    case 'market_value':
      return row.market_value
    case 'pnl':
      return sort.field === 'pct' ? row.pnl_pct : row.pnl
    case 'day_pnl':
      return sort.field === 'pct' ? row.day_pnl_pct : row.day_pnl
  }
}

function comparePosition(a: LivePosition, b: LivePosition, sort: PositionSort): number {
  const left = positionSortValue(a, sort)
  const right = positionSortValue(b, sort)
  if (left == null && right == null) return 0
  if (left == null) return 1
  if (right == null) return -1
  const result = typeof left === 'string' && typeof right === 'string'
    ? left.localeCompare(right)
    : Number(left) - Number(right)
  return sort.dir === 'desc' ? -result : result
}

/** 标的表头只按代码排序，名称顺序不参与。 */
const POSITION_COLUMNS: Array<{
  key: PositionSort['key']
  label: string
  align: 'left' | 'right'
  dual?: boolean
}> = [
  { key: 'name', label: '标的', align: 'left' },
  { key: 'qty', label: '持仓 / 可卖', align: 'right' },
  { key: 'cost', label: '成本', align: 'right' },
  { key: 'price', label: '现价', align: 'right' },
  { key: 'market_value', label: '市值', align: 'right' },
  { key: 'pnl', label: '浮动盈亏', align: 'right', dual: true },
  { key: 'day_pnl', label: '当日盈亏', align: 'right', dual: true },
]

function PositionTable({ positions, warnings }: { positions: LivePosition[]; warnings: LiveWarning[] }) {
  const [sort, setSort] = useState<PositionSort | null>(null)
  const warningMap = useMemo(() => {
    const map = new Map<string, string[]>()
    for (const warning of warnings) {
      const key = `${warning.account}:${warning.code}`
      map.set(key, [...(map.get(key) ?? []), warning.reason])
    }
    return map
  }, [warnings])

  if (!positions.length) {
    return <div className="py-10 text-center text-xs text-muted">券商当前无持仓</div>
  }
  const groupOf = (account: string) => positions.filter(row => row.account === account)
  const groups = ['normal', 'collat']
    .map(account => ({ account, rows: groupOf(account) }))
    .filter(group => group.rows.length > 0)

  const headerLabel = (column: (typeof POSITION_COLUMNS)[number]) =>
    column.dual && sort?.key === column.key && 'field' in sort && sort.field === 'pct'
      ? `${column.label}%`
      : column.label

  return (
    <div className="overflow-x-auto">
      <table className="w-full whitespace-nowrap text-xs">
        <thead>
          <tr className="border-b border-border text-[10px] text-muted">
            {POSITION_COLUMNS.map(column => (
              <th
                key={column.key}
                className={cn('py-2 font-normal', column.align === 'right' ? 'pr-4 text-right' : 'pr-4 text-left')}
              >
                <button
                  type="button"
                  onClick={() => setSort(current => nextPositionSort(current, column.key))}
                  className={cn(
                    'inline-flex items-center gap-0.5 hover:text-foreground',
                    column.align === 'right' && 'flex-row-reverse',
                    sort?.key === column.key && 'text-foreground',
                  )}
                >
                  {headerLabel(column)}
                  {sort?.key === column.key && <span>{sort.dir === 'desc' ? '↓' : '↑'}</span>}
                </button>
              </th>
            ))}
          </tr>
        </thead>
        {groups.map(group => {
          const rows = sort ? [...group.rows].sort((a, b) => comparePosition(a, b, sort)) : group.rows
          return (
            <tbody key={group.account}>
              <tr className="border-b border-border/60 bg-base/60">
                <td colSpan={POSITION_COLUMNS.length} className="py-1.5 text-[11px] font-medium text-secondary">
                  {ACCOUNT_LABEL[group.account] ?? group.account}账户
                  <span className="ml-2 font-normal text-muted">{group.rows.length} 只</span>
                </td>
              </tr>
              {rows.map((row, index) => {
                const reasons = warningMap.get(`${row.account}:${row.broker_code}`) ?? []
                return (
                  <tr key={`${row.account}-${row.broker_code}-${index}`} className="border-b border-border/50 last:border-0">
                    <td className="py-2 pr-4">
                      <div className="flex items-center gap-1.5 font-medium">
                        <span>{row.name || row.symbol || row.broker_code}</span>
                        {reasons.length > 0 && (
                          <span
                            title={reasons.join('\n')}
                            aria-label={reasons.join('；')}
                            className="inline-flex shrink-0 items-center justify-center rounded-full bg-warning/10 p-0.5 text-warning"
                          >
                            <AlertTriangle className="h-3 w-3" />
                          </span>
                        )}
                      </div>
                      <div className="font-mono text-[10px] text-muted">{row.symbol ?? row.broker_code}</div>
                    </td>
                    <td className="py-2 pr-4 text-right font-mono">
                      <div>{row.qty.toLocaleString()}</div>
                      <div className="text-[10px] text-muted">{row.available_qty.toLocaleString()}</div>
                    </td>
                    <td className="py-2 pr-4 text-right font-mono">{fmtPrice(row.cost_price, 3)}</td>
                    <td className="py-2 pr-4 text-right font-mono">{fmtPrice(row.last_price, 3)}</td>
                    <td className="py-2 pr-4 text-right font-mono">{money(row.market_value)}</td>
                    <td className={cn('py-2 pr-4 text-right font-mono', priceColorClass(row.pnl))}>
                      <div>{money(row.pnl)}</div>
                      <div className="text-[10px]">{fmtPct(row.pnl_pct)}</div>
                    </td>
                    <td className={cn('py-2 text-right font-mono', priceColorClass(row.day_pnl))}>
                      <div>{money(row.day_pnl)}</div>
                      <div className="text-[10px]">{fmtPct(row.day_pnl_pct)}</div>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          )
        })}
      </table>
    </div>
  )
}

function OrderTable({ orders }: { orders: LiveOrder[] }) {
  if (!orders.length) return <div className="py-10 text-center text-xs text-muted">当日暂无委托</div>
  return (
    <div className="overflow-x-auto">
      <table className="w-full whitespace-nowrap text-xs">
        <thead>
          <tr className="border-b border-border text-left text-[10px] text-muted">
            <th className="py-2 pr-4 font-normal">时间</th>
            <th className="py-2 pr-4 font-normal">账户</th>
            <th className="py-2 pr-4 font-normal">标的</th>
            <th className="py-2 pr-4 font-normal">方向</th>
            <th className="py-2 pr-4 font-normal">状态</th>
            <th className="py-2 pr-4 text-right font-normal">委托 / 成交</th>
            <th className="py-2 pr-4 text-right font-normal">价格</th>
            <th className="py-2 text-right font-normal">委托号</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((row, index) => (
            <tr key={`${row.account}-${row.broker_sid}-${index}`} className="border-b border-border/50 last:border-0">
              <td className="py-2 pr-4 font-mono text-muted">{row.created_at ?? '—'}</td>
              <td className="py-2 pr-4 text-muted">{ACCOUNT_LABEL[row.account] ?? row.account}</td>
              <td className="py-2 pr-4">
                <div>{row.name || row.symbol || row.broker_code || '—'}</div>
                <div className="font-mono text-[10px] text-muted">{row.symbol ?? row.broker_code ?? '—'}</div>
              </td>
              <td className="py-2 pr-4">{SIDE_LABEL[row.side] ?? row.side}</td>
              <td className="py-2 pr-4">{row.status ?? '—'}</td>
              <td className="py-2 pr-4 text-right font-mono">
                <div>{row.qty.toLocaleString()}</div>
                <div className="text-[10px] text-muted">{row.filled_qty.toLocaleString()}</div>
              </td>
              <td className="py-2 pr-4 text-right font-mono">{fmtPrice(row.price, 3)}</td>
              <td className="py-2 text-right font-mono text-muted">{row.broker_sid ?? '—'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** 实盘页同步弹窗：持仓一次拉全，账户/基金开关只过滤展示。 */
function WatchlistSyncDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [account, setAccount] = useState('normal')
  const [includeFunds, setIncludeFunds] = useState(false)
  const [candidates, setCandidates] = useState<WatchlistImportCandidate[]>([])
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [liveSelection, setLiveSelection] = useState<string[] | null>(null)
  const [targetGroupIds, setTargetGroupIds] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const reqRef = useRef(0)
  const importer = useImportCandidates()

  const groupsQ = useQuery({
    queryKey: QK.watchlistGroups,
    queryFn: () => api.watchlistGroups(),
    enabled: open,
  })
  const listQ = useQuery({
    queryKey: QK.watchlist,
    queryFn: () => api.watchlistList(),
    enabled: open,
  })
  const groups = groupsQ.data?.groups ?? []
  const membership = useMemo(
    () => new Map((listQ.data?.symbols ?? []).map(entry => [entry.symbol, entry.group_ids ?? []])),
    [listQ.data],
  )
  const groupIdByName = useMemo(() => new Map(groups.map(g => [g.name, g.id])), [groups])

  useEffect(() => {
    if (!open) {
      reqRef.current += 1
      setCandidates([])
      setSelected(new Set())
      setLiveSelection(null)
      setTargetGroupIds([])
      setAccount('normal')
      setIncludeFunds(false)
      setError(null)
      setBusy(false)
      return
    }
    const id = ++reqRef.current
    setBusy(true)
    setError(null)
    liveApi.syncWatchlist({ accounts: ['normal', 'collat'], exclude_funds: false, dry_run: true })
      .then(result => {
        if (id !== reqRef.current) return
        const list = toLiveCandidates(result)
        setCandidates(list)
        setSelected(new Set(
          list
            .filter(c => c.symbol && candidateRowState(c, membership, [], groupIdByName).eligible)
            .map(c => c.symbol!),
        ))
        setLiveSelection(null)
      })
      .catch(err => {
        if (id === reqRef.current) setError(errorMessage(err))
      })
      .finally(() => {
        if (id === reqRef.current) setBusy(false)
      })
    // membership 只用于初次勾选，后续变化不重新请求券商。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])

  const liveAccounts = useMemo(() => {
    const present = new Set(candidates.flatMap(c => c.accounts ?? []))
    return ['normal', 'credit'].filter(value => present.has(value))
  }, [candidates])
  const activeAccount = liveAccounts.includes(account) ? account : liveAccounts[0] ?? account
  const liveGroups = useMemo(
    () => [...new Set(candidates.flatMap(c => c.group_names ?? []))],
    [candidates],
  )
  const existingGroupNames = useMemo(() => new Set(groups.map(g => g.name)), [groups])
  const pickerLiveGroups = visibleLiveGroups(liveGroups, existingGroupNames, activeAccount)
  const currentLiveGroup = LIVE_GROUP_BY_ACCOUNT[activeAccount]
  const defaultLiveGroups = currentLiveGroup && pickerLiveGroups.includes(currentLiveGroup)
    ? [currentLiveGroup]
    : []
  const selectedLiveGroups = liveSelection ?? defaultLiveGroups
  useEffect(() => {
    setLiveSelection(null)
  }, [activeAccount])
  const visibleCandidates = useMemo(() => candidates.filter(c => {
    if (!includeFunds && c.is_fund) return false
    if (liveAccounts.length > 1 && c.accounts?.length && !c.accounts.includes(activeAccount)) return false
    return true
  }), [candidates, includeFunds, liveAccounts.length, activeAccount])
  const visibleSelected = visibleCandidates.filter(c => c.symbol && selected.has(c.symbol)).length

  const toggle = (symbol: string) => {
    setSelected(prev => {
      const next = new Set(prev)
      if (next.has(symbol)) next.delete(symbol)
      else next.add(symbol)
      return next
    })
  }

  const toggleAll = (symbols: string[], allSelected: boolean) => {
    setSelected(prev => {
      const next = new Set(prev)
      for (const symbol of symbols) {
        if (allSelected) next.delete(symbol)
        else next.add(symbol)
      }
      return next
    })
  }

  const confirm = async () => {
    // 账户/基金过滤只影响展示，只导入当前可见且勾选的候选。
    const chosen = visibleCandidates
      .filter(c => c.symbol && selected.has(c.symbol))
      .map(c => c.group_names?.length
        ? { ...c, group_names: c.group_names.filter(name => selectedLiveGroups.includes(name)) }
        : c)
    if (chosen.length === 0) {
      toast('请至少选择一只股票', 'error')
      return
    }
    try {
      const { count, newCount, names } = await importer.run({
        chosen,
        membership,
        targetGroupIds,
        groups,
      })
      const groupNames = [
        ...targetGroupIds.map(id => groups.find(g => g.id === id)?.name).filter((n): n is string => !!n),
        ...names,
      ].join('、')
      toast(`已同步 ${count} 只${groupNames ? `到「${groupNames}」` : '到自选'}（新增 ${newCount}）`, 'success')
      onClose()
    } catch {
      /* 已由 request 弹出 */
    }
  }

  if (!open) return null

  return (
    <Modal
      onClose={onClose}
      labelledBy="live-sync-title"
      panelClassName="w-[92vw] max-w-lg max-h-[85vh] flex flex-col bg-surface border border-border rounded-card shadow-xl"
    >
      <div className="flex items-center justify-between px-4 py-3 border-b border-border shrink-0">
        <div>
          <h2 id="live-sync-title" className="text-sm font-semibold text-foreground">同步到自选</h2>
          <p className="text-[11px] text-muted mt-0.5">
            按账户导入到各自的实盘分组，已有分组会自动创建
          </p>
        </div>
        <button
          type="button"
          onClick={onClose}
          className="h-8 w-8 inline-flex items-center justify-center rounded-btn text-secondary hover:bg-elevated"
          aria-label="关闭"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <div className="px-4 py-3 overflow-y-auto flex-1 space-y-3">
        {busy && (
          <p className="inline-flex items-center gap-1.5 text-[11px] text-muted">
            <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />
            读取实盘持仓…
          </p>
        )}
        {error && <p className="text-[11px] text-danger">{error}</p>}
        {!busy && !error && candidates.length === 0 && (
          <p className="py-6 text-center text-xs text-muted">实盘当前无可同步持仓</p>
        )}

        <WatchlistCandidateList
          candidates={visibleCandidates}
          membership={membership}
          groups={groups}
          targetGroupIds={targetGroupIds}
          selected={selected}
          onToggle={toggle}
          onToggleAll={toggleAll}
          accounts={liveAccounts.length > 1 ? liveAccounts : undefined}
          account={activeAccount}
          onAccountChange={setAccount}
          includeFunds={includeFunds}
          onIncludeFundsChange={setIncludeFunds}
          extra={!includeFunds && candidates.some(c => c.is_fund)
            ? <span className="text-[11px] text-muted">
                已隐藏 {candidates.filter(c => c.is_fund).length} 个基金/ETF（上方开关可重新纳入）
              </span>
            : undefined}
        />

        {candidates.length > 0 && (
          <WatchlistGroupPicker
            groups={groups}
            targetGroupIds={targetGroupIds}
            onTargetGroupIdsChange={setTargetGroupIds}
            liveGroups={pickerLiveGroups}
            selectedLiveGroups={selectedLiveGroups}
            onSelectedLiveGroupsChange={setLiveSelection}
          />
        )}
      </div>

      <div className="flex items-center justify-end gap-2 px-4 py-3 border-t border-border shrink-0">
        <button
          type="button"
          onClick={onClose}
          className="h-8 px-3 rounded-btn text-xs text-secondary hover:bg-elevated"
        >
          取消
        </button>
        <button
          type="button"
          disabled={visibleSelected === 0 || importer.isPending || busy}
          onClick={() => void confirm()}
          className="h-8 px-3 rounded-btn text-xs inline-flex items-center gap-1.5 bg-accent text-white hover:bg-accent/90 disabled:opacity-40"
        >
          {importer.isPending ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <ListPlus className="h-3.5 w-3.5" />
          )}
          导入所选 ({visibleSelected})
        </button>
      </div>
    </Modal>
  )
}

function LivePage() {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [tab, setTab] = useState<'positions' | 'orders'>('positions')
  const [selectedAccounts, setSelectedAccounts] = useState<string[]>(['normal', 'collat'])
  const [syncOpen, setSyncOpen] = useState(false)

  const statusQ = useQuery({
    queryKey: liveKeys.status,
    queryFn: liveApi.status,
    retry: false,
    refetchInterval: false,
    staleTime: Infinity,
  })
  const overviewQ = useQuery({
    queryKey: liveKeys.overview,
    queryFn: liveApi.overview,
    retry: false,
    refetchInterval: false,
    staleTime: Infinity,
  })

  const status = overviewQ.data?.status ?? statusQ.data
  const overview = overviewQ.data
  const phase = phaseOf(status)
  const refresh = () => {
    qc.invalidateQueries({ queryKey: liveKeys.status })
    qc.invalidateQueries({ queryKey: liveKeys.overview })
  }

  const allPositions = useMemo(() => {
    const rows = overview?.positions ?? []
    return [...rows].sort((a, b) => (b.market_value ?? 0) - (a.market_value ?? 0))
  }, [overview?.positions])
  // 只选中一个账户时过滤；两个都选或都不选时显示全部。
  const positions = useMemo(() => {
    const existing = selectedAccounts.filter(account =>
      overview?.accounts.some(item => item.account === account),
    )
    return existing.length === 1 ? allPositions.filter(row => row.account === existing[0]) : allPositions
  }, [allPositions, selectedAccounts, overview?.accounts])
  const toggleAccount = (account: string) => {
    setSelectedAccounts(prev =>
      prev.includes(account) ? prev.filter(item => item !== account) : [...prev, account],
    )
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="实盘"
        subtitle="券商持仓与当日委托"
        titleExtra={<span className={cn('rounded-full px-2 py-0.5 text-[10px]', phase.tone)}>{phase.label}</span>}
        right={
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setSyncOpen(true)}
              title="同步到自选"
              aria-label="同步到自选"
              className="inline-flex h-8 items-center gap-1.5 rounded-btn bg-elevated px-2.5 text-xs text-secondary hover:bg-elevated/80"
            >
              <ListPlus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={refresh}
              title="刷新"
              aria-label="刷新"
              className="inline-flex h-8 items-center gap-1.5 rounded-btn bg-elevated px-2.5 text-xs text-secondary hover:bg-elevated/80"
            >
              <RefreshCw className={cn('h-3.5 w-3.5', (statusQ.isFetching || overviewQ.isFetching) && 'animate-spin')} />
            </button>
            <button
              type="button"
              onClick={() => navigate('/settings?tab=live-broker')}
              title="设置"
              aria-label="设置"
              className="inline-flex h-8 items-center gap-1.5 rounded-btn bg-elevated px-2.5 text-xs text-secondary hover:bg-elevated/80"
            >
              <Settings className="h-3.5 w-3.5" />
            </button>
          </div>
        }
      />

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        <div className="mx-auto max-w-6xl space-y-4">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted">
            <span>连接：{status?.url ?? '—'}</span>
            <span>更新：{overview?.as_of?.replace('T', ' ') ?? status?.as_of?.replace('T', ' ') ?? '—'}</span>
          </div>

          {status && !status.reachable && (
            <div className="flex items-start gap-2 rounded-card border border-danger/30 bg-danger/5 px-4 py-3 text-xs text-danger">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <div className="font-medium">未连接 pyphon</div>
                <div className="mt-1 text-danger/80">{status.error || '请确认 5888 端口已启动，且地址配置正确。'}</div>
              </div>
            </div>
          )}

          {status?.reachable && !status.logged_in && (
            <div className="flex items-start gap-2 rounded-card border border-warning/30 bg-warning/5 px-4 py-3 text-xs text-warning">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <div className="font-medium">pyphon 已连接，但交易系统未登录</div>
                <div className="mt-1 text-warning/80">请先在 pyphon 完成券商登录。</div>
              </div>
            </div>
          )}

          {overviewQ.error && status?.reachable && (
            <div className="flex items-start gap-2 rounded-card border border-danger/30 bg-danger/5 px-4 py-3 text-xs text-danger">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
              <div>
                <div className="font-medium">读取券商快照失败</div>
                <div className="mt-1 text-danger/80">{errorMessage(overviewQ.error)}</div>
              </div>
            </div>
          )}

          {overview && (
            <>
              <div className={cn('grid gap-3', overview.accounts.length > 1 ? 'md:grid-cols-2' : '')}>
                {overview.accounts.map(account => (
                  <AccountCard
                    key={account.account}
                    account={account}
                    selected={selectedAccounts.includes(account.account)}
                    onToggle={() => toggleAccount(account.account)}
                  />
                ))}
              </div>

              <section className="rounded-card border border-border bg-surface">
                <div className="flex items-center gap-1 border-b border-border px-4 pt-3">
                  {([
                    ['positions', `持仓 ${positions.length}`],
                    ['orders', `委托 ${overview.orders.length}`],
                  ] as const).map(([key, label]) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => setTab(key)}
                      className={cn(
                        '-mb-px border-b-2 px-3 pb-2 text-xs transition-colors',
                        tab === key ? 'border-accent text-foreground' : 'border-transparent text-muted hover:text-secondary',
                      )}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                <div className="px-4 py-2">
                  {tab === 'positions' && <PositionTable positions={positions} warnings={overview.warnings} />}
                  {tab === 'orders' && <OrderTable orders={overview.orders} />}
                </div>
              </section>
            </>
          )}
        </div>
      </div>

      <WatchlistSyncDialog
        open={syncOpen}
        onClose={() => setSyncOpen(false)}
      />
    </div>
  )
}

function LiveImportSource({ addCandidates }: { addCandidates: (candidates: WatchlistImportCandidate[]) => void }) {
  const [busy, setBusy] = useState(false)
  const load = async () => {
    setBusy(true)
    try {
      // 账户与基金过滤在候选列表里做，这里一次取全。
      const result = await liveApi.syncWatchlist({
        accounts: ['normal', 'collat'],
        exclude_funds: false,
        dry_run: true,
      })
      addCandidates(toLiveCandidates(result))
    } catch (err) {
      toast(errorMessage(err), 'error')
    } finally {
      setBusy(false)
    }
  }
  return (
    <button
      type="button"
      onClick={() => void load()}
      disabled={busy}
      className="w-full inline-flex items-center justify-center gap-1.5 rounded-btn border border-dashed border-border bg-elevated/40 px-3 py-2 text-xs text-secondary hover:bg-elevated/70 disabled:opacity-50"
    >
      {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" /> : <ListPlus className="h-3.5 w-3.5 text-accent" />}
      从实盘导入
    </button>
  )
}

const extension: FrontendExtension = {
  id: 'official.live',
  apiVersion: 1,
  routes: [
    { id: 'live', path: '/live', component: LivePage },
  ],
  navigation: [
    { id: 'live', routeId: 'live', label: '实盘', icon: Radio, order: 55 },
  ],
  slots: [
    { name: 'watchlist.import.source', id: 'live-watchlist-import', order: 80, component: LiveImportSource as FrontendSlotRegistration['component'] },
  ],
}

export default extension
