import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, Loader2 } from 'lucide-react'
import { api, type Preferences } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'

type PullKey = 'pipeline_pull_a_share' | 'pipeline_pull_index'
type ScopeKey = PullKey | 'pipeline_pull_etf'
type EtfScope = Preferences['pipeline_pull_etf']

interface ScopeItem {
  key: PullKey
  label: string
  desc: string
  defaultOn: boolean
}

const ITEMS: ScopeItem[] = [
  { key: 'pipeline_pull_a_share', label: 'A股', desc: '沪深京 A 股日K(约 5500 只)', defaultOn: true },
  { key: 'pipeline_pull_index', label: '指数', desc: '主要市场指数(默认全量约 600 只)', defaultOn: true },
]

const ETF_SCOPES: { value: EtfScope; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'watchlist_national', label: '自选+国家队' },
  { value: 'none', label: '不更新' },
]

export function PipelineScopeConfig() {
  const qc = useQueryClient()
  const prefs = useQuery({ queryKey: QK.preferences, queryFn: api.preferences })

  const updateToggle = useMutation({
    mutationFn: (cfg: Partial<Record<ScopeKey, boolean | EtfScope>>) =>
      api.updatePipelinePullTypes(cfg as Partial<Preferences>),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: QK.preferences })
      qc.invalidateQueries({ queryKey: QK.dataStatus })
    },
  })

  const getValue = (key: PullKey, def: boolean) => prefs.data?.[key] ?? def
  const etfScope: EtfScope = prefs.data?.pipeline_pull_etf ?? 'none'

  return (
    <div className="space-y-2.5">
      <p className="text-xs text-secondary leading-relaxed">
        勾选盘后管道每次自动拉取的数据类型。仅影响后续同步,已存储的历史数据不受影响。
      </p>
      <div className="space-y-1.5">
        {ITEMS.map((item) => {
          const on = getValue(item.key, item.defaultOn)
          return (
            <div key={item.key}>
              <label
                className={`flex items-start gap-2.5 rounded-card border px-3 py-2.5 cursor-pointer transition-colors ${
                  on ? 'border-accent/40 bg-accent/[0.05]' : 'border-border bg-base/30 hover:border-border/70'
                }`}
              >
                <button
                  type="button"
                  onClick={() => updateToggle.mutate({ [item.key]: !on } as never)}
                  disabled={updateToggle.isPending}
                  className={`mt-0.5 flex h-4 w-4 shrink-0 items-center justify-center rounded border transition-colors ${
                    on ? 'bg-accent border-accent' : 'bg-base border-border'
                  }`}
                  role="checkbox"
                  aria-checked={on}
                >
                  {on && <Check className="h-3 w-3 text-white" strokeWidth={3} />}
                </button>
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className="text-xs font-medium text-foreground">{item.label}</span>
                  </div>
                  <div className="text-[10px] text-muted leading-snug mt-0.5">{item.desc}</div>
                </div>
              </label>
            </div>
          )
        })}
        <div className="rounded-card border px-3 py-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-foreground">ETF</span>
            <span className="text-[10px] text-muted">场内交易基金 · 约 1500 只</span>
          </div>
          <div className="mt-2 flex gap-1.5">
            {ETF_SCOPES.map(option => (
              <button
                key={option.value}
                type="button"
                disabled={updateToggle.isPending}
                onClick={() => updateToggle.mutate({ pipeline_pull_etf: option.value })}
                className={cn(
                  'flex-1 rounded border px-2 py-1 text-[11px] transition-colors disabled:opacity-50',
                  etfScope === option.value
                    ? 'border-accent/40 bg-accent/10 text-accent'
                    : 'border-border bg-base/30 text-muted hover:border-border/70 hover:text-foreground',
                )}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      {updateToggle.isPending && (
        <div className="flex items-center gap-1.5 text-[10px] text-muted">
          <Loader2 className="h-3 w-3 animate-spin" />保存中…
        </div>
      )}
      <div className="text-[10px] text-muted leading-relaxed pt-1">
        数据通道基于免费接口,所有档位均可拉取。自选里的标的始终会同步,不受勾选影响。
      </div>
    </div>
  )
}
