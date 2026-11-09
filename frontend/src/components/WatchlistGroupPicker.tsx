import { Plus } from 'lucide-react'
import type { WatchlistGroup } from '@/lib/api'
import { resolveWatchlistGroupColor } from '@/lib/watchlist-group-colors'

export const LIVE_GROUP_BY_ACCOUNT: Record<string, string> = {
  normal: '实盘·普通',
  credit: '实盘·信用',
}

/** 已创建的实盘分组始终展示；未创建的只展示当前账户对应的那一个。 */
export function visibleLiveGroups(names: string[], existingNames: Set<string>, account: string): string[] {
  const current = LIVE_GROUP_BY_ACCOUNT[account]
  const all = new Set(names)
  for (const name of Object.values(LIVE_GROUP_BY_ACCOUNT)) {
    if (existingNames.has(name)) all.add(name)
  }
  return [...all].filter(name => existingNames.has(name) || name === current)
}

export function WatchlistGroupPicker({
  groups,
  targetGroupIds,
  onTargetGroupIdsChange,
  liveGroups = [],
  selectedLiveGroups = [],
  onSelectedLiveGroupsChange,
  onCreateNew,
}: {
  groups: WatchlistGroup[]
  targetGroupIds: string[]
  onTargetGroupIdsChange: (ids: string[]) => void
  liveGroups?: string[]
  selectedLiveGroups?: string[]
  onSelectedLiveGroupsChange?: (names: string[]) => void
  onCreateNew?: () => void
}) {
  const liveNames = new Set(liveGroups)
  const listed = groups.filter(g => !liveNames.has(g.name))
  const empty = targetGroupIds.length === 0 && selectedLiveGroups.length === 0

  const clear = () => {
    onTargetGroupIdsChange([])
    onSelectedLiveGroupsChange?.([])
  }

  const chipClass = (active: boolean, color: { border: string; background: string; text: string }) =>
    active
      ? `${color.border} ${color.background} ${color.text}`
      : 'border-border bg-elevated text-secondary hover:bg-elevated/80 hover:text-foreground'

  return (
    <div className="flex items-start gap-2">
      <span className="text-[11px] text-secondary pt-1.5 shrink-0">导入到分组</span>
      <div className="flex flex-wrap items-center gap-1.5 min-w-0">
        <button
          type="button"
          onClick={clear}
          aria-pressed={empty}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[11px] transition-colors ${
            empty
              ? 'border-accent/40 bg-accent/10 text-accent'
              : 'border-border bg-elevated text-secondary hover:text-foreground'
          }`}
          title="不加到任何分组，仅新增标的到自选"
        >
          未分组
        </button>
        <span className="mx-1 h-3 w-px shrink-0 self-center bg-border/60" aria-hidden="true" />

        {listed.map(g => {
          const active = targetGroupIds.includes(g.id)
          const c = resolveWatchlistGroupColor(g.color)
          return (
            <button
              key={g.id}
              type="button"
              onClick={() => onTargetGroupIdsChange(
                active ? targetGroupIds.filter(id => id !== g.id) : [...targetGroupIds, g.id],
              )}
              aria-pressed={active}
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[11px] transition-colors ${chipClass(active, c)}`}
              title={`${active ? '移出' : '加入'}目标分组「${g.name}」`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${active ? c.dot : 'bg-border'}`} />
              {g.name}
            </button>
          )
        })}

        {liveGroups.map(name => {
          const existing = groups.find(g => g.name === name)
          const active = selectedLiveGroups.includes(name)
          const c = resolveWatchlistGroupColor(existing?.color)
          return (
            <button
              key={`live-${name}`}
              type="button"
              onClick={() => onSelectedLiveGroupsChange?.(
                active
                  ? selectedLiveGroups.filter(item => item !== name)
                  : [...selectedLiveGroups, name],
              )}
              aria-pressed={active}
              className={`inline-flex items-center gap-1 rounded-full border px-2 py-1 text-[11px] transition-colors ${
                active
                  ? chipClass(true, c)
                  : 'border-dashed border-border bg-elevated/40 text-secondary hover:bg-elevated/80 hover:text-foreground'
              }`}
              title={existing
                ? `${active ? '移出' : '加入'}分组「${name}」`
                : `「${name}」不存在，确认导入时创建`}
            >
              <span className={`h-1.5 w-1.5 rounded-full ${active ? c.dot : 'bg-border'}`} />
              {name}
              {!existing && <span className="text-[9px] opacity-60">新建</span>}
            </button>
          )
        })}

        {onCreateNew && (
          <button
            type="button"
            onClick={onCreateNew}
            className="inline-flex items-center gap-1 rounded-full border border-dashed border-border bg-elevated/40 px-2 py-1 text-[11px] text-accent hover:bg-elevated/70"
            title="新建分组接收这批导入"
          >
            <Plus className="h-3 w-3" />
            新建
          </button>
        )}
      </div>
    </div>
  )
}
