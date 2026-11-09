/** 实盘设置：连接地址、信用开关、普通/信用两套费率。 */
import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { toast } from '@/components/Toast'
import { cn } from '@/lib/cn'
import {
  liveApi,
  liveKeys,
  type FeeFields,
  type LiveFees,
  type LiveFeesInput,
} from './api'

const ACCOUNTS = [
  { key: 'normal', label: '普通账户' },
  { key: 'credit', label: '信用账户' },
] as const

const FEE_FIELDS: Array<{ key: keyof FeeFields; label: string; hint: string }> = [
  { key: 'commission_rate', label: '佣金费率', hint: '小数，如 0.00025' },
  { key: 'min_commission', label: '最低佣金', hint: '元，如 5' },
  { key: 'stamp_tax_rate', label: '印花税率', hint: '卖出，如 0.0005' },
  { key: 'transfer_fee_rate', label: '过户费率', hint: '如 0.00001' },
]

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function toInput(fees: LiveFees): LiveFeesInput {
  const pick = (fields: FeeFields): FeeFields => ({
    commission_rate: fields.commission_rate,
    min_commission: fields.min_commission,
    stamp_tax_rate: fields.stamp_tax_rate,
    transfer_fee_rate: fields.transfer_fee_rate,
  })
  return {
    credit_enabled: fees.credit_enabled,
    normal: pick(fees.normal),
    credit: pick(fees.credit),
  }
}

function ConnectionSettings({ url }: { url: string }) {
  const qc = useQueryClient()
  const [draft, setDraft] = useState(url)
  const save = useMutation({
    mutationFn: () => liveApi.saveUrl(draft),
    onSuccess: (data) => {
      qc.invalidateQueries({ queryKey: liveKeys.status })
      qc.invalidateQueries({ queryKey: liveKeys.overview })
      toast(
        data.reachable ? '连接成功' : `已保存，但暂不可达${data.error ? `：${data.error}` : ''}`,
        data.reachable ? 'success' : 'error',
      )
    },
  })
  return (
    <div className="space-y-2">
      <label className="text-xs text-muted" htmlFor="live-url">pyphon 地址</label>
      <div className="flex gap-2">
        <input
          id="live-url"
          value={draft}
          onChange={event => setDraft(event.target.value)}
          className="h-8 min-w-0 flex-1 rounded-btn border border-border bg-base px-2 font-mono text-xs outline-none focus:border-accent"
          placeholder="http://127.0.0.1:5888"
        />
        <button
          type="button"
          onClick={() => save.mutate()}
          disabled={save.isPending || !draft.trim()}
          className="inline-flex h-8 shrink-0 items-center gap-1.5 rounded-btn bg-accent px-3 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50"
        >
          {save.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          保存并测试
        </button>
      </div>
      {save.error && <div className="text-xs text-danger">{errorMessage(save.error)}</div>}
    </div>
  )
}

function FeesForm({ fees }: { fees: LiveFees }) {
  const qc = useQueryClient()
  const [draft, setDraft] = useState<LiveFeesInput>(() => toInput(fees))
  const save = useMutation({
    mutationFn: () => liveApi.saveFees(draft),
    onSuccess: (data) => {
      qc.setQueryData(liveKeys.fees, data)
      qc.invalidateQueries({ queryKey: liveKeys.status })
      qc.invalidateQueries({ queryKey: liveKeys.overview })
      setDraft(toInput(data))
      toast('实盘设置已保存，费率只用于下单预估', 'success')
    },
  })
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      liveApi.saveFees({ ...toInput(fees), credit_enabled: enabled }),
    onSuccess: (data) => {
      qc.setQueryData(liveKeys.fees, data)
      qc.invalidateQueries({ queryKey: liveKeys.status })
      qc.invalidateQueries({ queryKey: liveKeys.overview })
      setDraft(prev => ({ ...prev, credit_enabled: data.credit_enabled }))
      toast(data.credit_enabled ? '已启用信用账户' : '已停用信用账户', 'success')
    },
  })

  const setField = (account: 'normal' | 'credit', key: keyof FeeFields, raw: string) => {
    setDraft(prev => ({
      ...prev,
      [account]: { ...prev[account], [key]: raw === '' ? null : Number(raw) },
    }))
  }
  const filled = (account: 'normal' | 'credit') =>
    FEE_FIELDS.every(field => draft[account][field.key] != null)

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-4 rounded-card border border-border bg-base/40 px-3 py-3">
        <div>
          <div className="text-xs font-medium">启用信用账户</div>
          <div className="mt-1 text-[11px] text-muted">
            关闭后不读取信用账户持仓，自选同步也会跳过信用账户。
          </div>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={draft.credit_enabled}
          aria-label="启用信用账户"
          disabled={toggle.isPending}
          onClick={() => toggle.mutate(!draft.credit_enabled)}
          className={cn(
            'relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-50',
            draft.credit_enabled ? 'bg-accent' : 'bg-elevated',
          )}
        >
          <span
            className={cn(
              'absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white transition-transform',
              draft.credit_enabled ? 'translate-x-4' : 'translate-x-0',
            )}
          />
        </button>
      </div>

      <div className="text-[11px] text-muted">费率只用于下单预估，实际费用以券商为准；未填齐时按 0 预估。</div>

      <div className="grid gap-3 md:grid-cols-2">
        {ACCOUNTS.map(account => (
          <div key={account.key} className="rounded-card border border-border bg-base/40 p-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium">{account.label}</span>
              <span className={cn('text-[10px]', filled(account.key) ? 'text-success' : 'text-warning')}>
                {filled(account.key) ? '已填齐' : '未填齐'}
              </span>
            </div>
            <div className="mt-3 grid grid-cols-2 gap-2">
              {FEE_FIELDS.map(field => (
                <label key={field.key} className="flex flex-col gap-1 text-xs">
                  <span className="text-muted">{field.label}</span>
                  <input
                    type="number"
                    min="0"
                    step="any"
                    value={draft[account.key][field.key] ?? ''}
                    onChange={event => setField(account.key, field.key, event.target.value)}
                    placeholder="未配置"
                    className="h-8 w-full rounded-btn border border-border bg-base px-2 font-mono text-xs outline-none focus:border-accent"
                  />
                  <span className="text-[10px] text-muted">{field.hint}</span>
                </label>
              ))}
            </div>
          </div>
        ))}
      </div>

      <div className="flex items-center justify-end">
        <button
          type="button"
          onClick={() => save.mutate()}
          disabled={save.isPending}
          className="inline-flex h-8 items-center gap-1.5 rounded-btn bg-accent px-3 text-xs font-medium text-white hover:bg-accent/90 disabled:opacity-50"
        >
          {save.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
          保存设置
        </button>
      </div>
      {save.error && <div className="text-xs text-danger">{errorMessage(save.error)}</div>}
      {toggle.error && <div className="text-xs text-danger">{errorMessage(toggle.error)}</div>}
    </div>
  )
}

export function LiveBrokerSettings() {
  const statusQ = useQuery({
    queryKey: liveKeys.status,
    queryFn: liveApi.status,
    staleTime: Infinity,
    refetchInterval: false,
  })
  const feesQ = useQuery({
    queryKey: liveKeys.fees,
    queryFn: liveApi.fees,
    staleTime: Infinity,
    refetchInterval: false,
  })

  return (
    <div className="space-y-5">
      <section className="space-y-2">
        <h3 className="text-xs font-semibold">pyphon 连接</h3>
        {statusQ.data
          ? <ConnectionSettings url={statusQ.data.url} />
          : <div className="text-xs text-muted">{statusQ.error ? errorMessage(statusQ.error) : '读取中…'}</div>}
      </section>

      <div className="border-t border-border/60 pt-4">
        <h3 className="mb-3 text-xs font-semibold">费率与账户</h3>
        {feesQ.data
          ? <FeesForm fees={feesQ.data} />
          : <div className="text-xs text-muted">{feesQ.error ? errorMessage(feesQ.error) : '读取中…'}</div>}
      </div>
    </div>
  )
}

export function LiveSettingsPanel() {
  return (
    <div className="max-w-3xl space-y-4">
      <div>
        <h2 className="text-base font-semibold">实盘交易</h2>
        <p className="mt-1 text-xs text-muted">
          连接 pyphon，设置普通/信用账户的下单预估费率。面板只读取券商数据，不代理登录。
        </p>
      </div>
      <section className="rounded-card border border-border bg-surface p-4">
        <LiveBrokerSettings />
      </section>
    </div>
  )
}
