import { useQueryClient } from '@tanstack/react-query'
import { api, type WatchlistGroup, type WatchlistImportCandidate } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { useWatchlistBatchAdd } from '@/lib/useSharedMutations'
import { DEFAULT_WATCHLIST_GROUP_COLOR } from '@/lib/watchlist-group-colors'

/** 落库导入候选：按候选自带分组（实盘）或弹窗目标分组写入，缺失分组自动创建。 */
export function useImportCandidates() {
  const qc = useQueryClient()
  const batchAdd = useWatchlistBatchAdd()

  const run = async ({
    chosen,
    membership,
    targetGroupIds,
    groups,
  }: {
    chosen: WatchlistImportCandidate[]
    membership: ReadonlyMap<string, string[]>
    targetGroupIds: string[]
    groups: WatchlistGroup[]
  }) => {
    const byGroupName = new Map<string, string[]>()
    const plain: string[] = []
    for (const c of chosen) {
      if (!c.group_names?.length) {
        plain.push(c.symbol!)
        continue
      }
      for (const name of c.group_names) {
        byGroupName.set(name, [...(byGroupName.get(name) ?? []), c.symbol!])
      }
    }
    const ids = new Map(groups.map(g => [g.name, g.id]))
    const grouped: Array<{ groupIds: string[]; symbols: string[] }> = []
    for (const [name, symbols] of byGroupName) {
      let id = ids.get(name)
      if (!id) {
        const data = await api.watchlistGroupCreate(name, DEFAULT_WATCHLIST_GROUP_COLOR)
        id = data.group.id
        ids.set(name, id)
      }
      grouped.push({ groupIds: [id], symbols })
    }

    // 已在自选的标的只补分组，避免 batchAdd 覆盖用户备注与添加时间。
    const known = new Set(membership.keys())
    const add = async (symbols: string[], groupIds: string[]) => {
      const fresh = symbols.filter(symbol => !known.has(symbol))
      if (fresh.length > 0) {
        await batchAdd.mutateAsync({ symbols: fresh, groupIds })
        for (const symbol of fresh) known.add(symbol)
      }
      for (const symbol of symbols) {
        if (fresh.includes(symbol)) continue
        for (const gid of groupIds) await api.watchlistGroupAddMember(gid, symbol)
      }
    }

    if (plain.length > 0) await add(plain, targetGroupIds)
    for (const target of grouped) {
      await add(target.symbols, target.groupIds)
      if (targetGroupIds.length > 0) await add(target.symbols, targetGroupIds)
    }
    qc.invalidateQueries({ queryKey: QK.watchlist })
    qc.invalidateQueries({ queryKey: QK.watchlistGroups })
    return {
      count: chosen.length,
      newCount: chosen.filter(c => !membership.has(c.symbol!)).length,
      names: [...byGroupName.keys()],
    }
  }

  return { run, isPending: batchAdd.isPending }
}
