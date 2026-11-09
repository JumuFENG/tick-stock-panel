import { useMemo, useState, type ReactNode } from 'react'
import type { WatchlistGroup, WatchlistImportCandidate } from '@/lib/api'

export const NO_MATCH_MSG = '未能匹配证券主数据，已跳过'

const ACCOUNT_LABEL: Record<string, string> = {
  normal: '普通账户',
  credit: '信用账户',
  collat: '信用账户',
}

export interface CandidateRowState {
  eligible: boolean
  inWatchlist: boolean
  inAllSelected: boolean
}

/**
 * 未分组目标（空数组）只收新增；选定分组时，同时属于全部所选分组的标的不再可加。
 * 实盘候选自带 group_names，分组不存在时视为可加并在导入时创建。
 */
export function candidateRowState(
  c: WatchlistImportCandidate,
  membership: ReadonlyMap<string, string[]>,
  targetIds: string[],
  groupIdByName: ReadonlyMap<string, string>,
): CandidateRowState {
  if (!c.matched || !c.symbol) return { eligible: false, inWatchlist: false, inAllSelected: false }
  const gids = membership.get(c.symbol)
  const inWatchlist = gids !== undefined
  if (c.group_names?.length) {
    const known = c.group_names
      .map(name => groupIdByName.get(name))
      .filter((id): id is string => !!id)
    const inAllSelected = known.length === c.group_names.length && known.every(id => gids?.includes(id))
    return { eligible: !inAllSelected, inWatchlist, inAllSelected }
  }
  const inAllSelected = targetIds.length > 0
    && gids !== undefined && targetIds.every(gid => gids.includes(gid))
  const eligible = targetIds.length === 0 ? !inWatchlist : !inAllSelected
  return { eligible, inWatchlist, inAllSelected }
}

export function WatchlistCandidateList({
  candidates,
  membership,
  groups,
  targetGroupIds,
  selected,
  onToggle,
  onToggleAll,
  accounts,
  account,
  onAccountChange,
  includeFunds,
  onIncludeFundsChange,
  extra,
}: {
  candidates: WatchlistImportCandidate[]
  membership: ReadonlyMap<string, string[]>
  groups: WatchlistGroup[]
  targetGroupIds: string[]
  selected: ReadonlySet<string>
  onToggle: (symbol: string) => void
  onToggleAll: (symbols: string[], allSelected: boolean) => void
  /** 超过一个账户时才显示单选行；只在信用账户启用时传两个。 */
  accounts?: string[]
  account?: string
  onAccountChange?: (account: string) => void
  includeFunds?: boolean
  onIncludeFundsChange?: (include: boolean) => void
  extra?: ReactNode
}) {
  const [showSkipped, setShowSkipped] = useState(false)
  const groupIdByName = useMemo(
    () => new Map(groups.map(g => [g.name, g.id])),
    [groups],
  )
  const { eligible, skipped } = useMemo(() => {
    const eligible: Array<{ c: WatchlistImportCandidate; state: CandidateRowState }> = []
    const skipped: Array<{ c: WatchlistImportCandidate; state: CandidateRowState }> = []
    for (const c of candidates) {
      const state = candidateRowState(c, membership, targetGroupIds, groupIdByName)
      ;(state.eligible ? eligible : skipped).push({ c, state })
    }
    return { eligible, skipped }
  }, [candidates, membership, targetGroupIds, groupIdByName])

  if (candidates.length === 0) return null

  const matchedCount = candidates.filter(c => c.matched && c.symbol).length
  const allSelected = eligible.length > 0 && eligible.every(row => selected.has(row.c.symbol!))

  const renderRow = (c: WatchlistImportCandidate, state: CandidateRowState, disabled: boolean) => {
    const sym = c.symbol
    let status: ReactNode = null
    if (!c.matched || !sym) {
      status = <span className="text-[10px] text-warning/90">{c.reason ?? NO_MATCH_MSG}</span>
    } else if (state.inAllSelected) {
      status = <span className="text-[10px] text-muted">已在所选分组</span>
    } else if (state.inWatchlist) {
      status = <span className="text-[10px] text-muted">已在自选</span>
    }
    return (
      <li key={`${disabled ? 'skipped-' : ''}${sym ?? c.code}`}>
        <label
          className={`flex items-center gap-3 px-3 py-2.5 text-sm ${
            disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer hover:bg-elevated/50'
          }`}
        >
          <input
            type="checkbox"
            disabled={disabled}
            checked={!disabled && !!sym && selected.has(sym)}
            onChange={() => sym && onToggle(sym)}
            className="rounded border-border"
          />
          <div className="flex-1 min-w-0">
            <div className="flex items-baseline gap-2">
              <span className="font-medium text-foreground truncate">
                {c.name || (c.matched && sym ? sym : '未匹配')}
              </span>
              <span className="text-[11px] text-muted tabular-nums shrink-0">
                {c.code}
                {sym ? ` · ${sym}` : ''}
              </span>
            </div>
            {status}
          </div>
        </label>
      </li>
    )
  }

  return (
    <div className="space-y-2">
      {accounts && accounts.length > 1 && (
        <div className="flex items-center gap-4 text-xs text-secondary">
          {accounts.map(value => (
            <label key={value} className="inline-flex items-center gap-1.5">
              <input
                type="radio"
                name="watchlist-import-account"
                checked={account === value}
                onChange={() => onAccountChange?.(value)}
                className="border-border"
              />
              {ACCOUNT_LABEL[value] ?? value}
            </label>
          ))}
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs text-secondary">
          {candidates.length} 个代码 · 匹配 {matchedCount} · 可添加 {eligible.length}
        </span>
        <div className="flex items-center gap-3 shrink-0">
          {onIncludeFundsChange && (
            <label className="inline-flex items-center gap-1.5 text-[11px] text-secondary">
              <input
                type="checkbox"
                checked={!!includeFunds}
                onChange={e => onIncludeFundsChange(e.target.checked)}
                className="rounded border-border"
              />
              导入基金/ETF
            </label>
          )}
          {eligible.length > 0 ? (
            <button
              type="button"
              onClick={() => onToggleAll(eligible.map(row => row.c.symbol!), allSelected)}
              className="text-[11px] text-accent hover:underline shrink-0"
            >
              {allSelected ? '取消全选' : '全选可添加'}
            </button>
          ) : matchedCount > 0 ? (
            <span className="text-[11px] text-muted shrink-0">所选目标分组已包含这些标的，无需导入</span>
          ) : null}
        </div>
      </div>

      {extra}

      {skipped.length > 0 && (
        <button
          type="button"
          onClick={() => setShowSkipped(v => !v)}
          className="flex items-center gap-1 text-[11px] text-muted hover:text-secondary"
        >
          <span className="transition-transform" style={{ transform: showSkipped ? 'rotate(90deg)' : undefined }}>▸</span>
          已略过 {skipped.length} 个（已在自选/所选分组，或主数据未匹配）
        </button>
      )}

      <ul className="divide-y divide-border/60 rounded-btn border border-border overflow-hidden">
        {eligible.map(({ c, state }) => renderRow(c, state, false))}
        {showSkipped && skipped.map(({ c, state }) => renderRow(c, state, true))}
      </ul>
    </div>
  )
}
