import { useEffect, useRef } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from './api'
import { DAILY_DATA_QUERY_PREFIXES, MINUTE_DATA_QUERY_PREFIXES, QK } from './queryKeys'

/** SSE 通知与低频只读版本校准共用出口，行情关闭时仍接收补齐结果。 */
export function useDataVersions() {
  const client = useQueryClient()
  const query = useQuery({
    queryKey: QK.dataVersions,
    queryFn: api.dataVersions,
    staleTime: 10_000,
    refetchInterval: 30_000,
    retry: false,
  })
  const previous = useRef<Record<string, string> | undefined>(undefined)
  useEffect(() => {
    const versions = query.data?.versions
    if (!versions) return
    // 首次挂载仅建立版本基线, 避免首屏无条件失效并双拉全部日线/分钟查询前缀
    if (previous.current === undefined) {
      previous.current = versions
      return
    }
    for (const [kind, prefixes] of [['daily', DAILY_DATA_QUERY_PREFIXES], ['minute', MINUTE_DATA_QUERY_PREFIXES]] as const) {
      if (versions[kind] && previous.current[kind] !== versions[kind]) {
        void client.invalidateQueries({
          predicate: q => prefixes.has(String(q.queryKey[0])),
          refetchType: 'active',
        })
      }
    }
    previous.current = versions
  }, [query.data, client])
}
