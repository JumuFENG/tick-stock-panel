import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import * as echarts from 'echarts'
import { Activity, AlertTriangle, BarChart3, Database, LineChart, RefreshCw } from 'lucide-react'
import {
  api,
  type WideBaseCategory,
  type WideBaseEstimate,
  type WideBaseEtf,
  type WideBaseFlowSeries,
  type WideBaseOverview,
  type WideBaseWindow,
  type WideBaseWindows,
} from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { fmtBigNum, fmtPct, fmtPrice, priceColorClass } from '@/lib/format'
import { cnToday } from '@/lib/kline'
import { useChartTheme } from '@/lib/theme'
import { openStockPreview } from '@/extensions/stockPreview'
import { PageHeader } from '@/components/PageHeader'
import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/data/Skeleton'
import { KpiCell, SectionTitle } from '@/components/dashboard/shared'

const WINDOWS = ['5', '20', '60'] as const
const KPI_WINDOWS = [
  { key: '5', label: '近一周' },
  { key: '21', label: '近一月' },
  { key: '120', label: '近半年' },
  { key: '242', label: '近一年' },
] as const
const FIRST_VISIT_KEY = 'wide-base:refreshed:'

// 上游 13 个指数里 MSCI中国A50 在本项目无本地日K, 故只列有数的 12 个;
// 另加项目核心指数(CORE_INDEX_NAMES)中未覆盖的 4 个。核心指数无对应 ETF 分类,
// 净买入按全市场口径显示。
const INDEX_CHOICES: { label: string; symbol: string; category?: string }[] = [
  { label: '中证全指', symbol: '000985.SH' },
  { label: '上证指数', symbol: '000001.SH' },
  { label: '深证成指', symbol: '399001.SZ' },
  { label: '科创综指', symbol: '000680.SH' },
  { label: '北证50', symbol: '899050.BJ' },
  { label: '沪深300', symbol: '000300.SH', category: '沪深300' },
  { label: '上证50', symbol: '000016.SH', category: '上证50' },
  { label: '中证500', symbol: '000905.SH', category: '中证500' },
  { label: '中证1000', symbol: '000852.SH', category: '中证1000' },
  { label: '创业板', symbol: '399006.SZ', category: '创业板' },
  { label: '科创板50', symbol: '000688.SH', category: '科创板50' },
  { label: '上证180', symbol: '000010.SH', category: '上证180' },
  { label: '上证180金融', symbol: '000018.SH', category: '上证180金融' },
  { label: '深证100', symbol: '399330.SZ', category: '深证100' },
  { label: '中证800', symbol: '000906.SH', category: '中证800' },
  { label: '中证A500', symbol: '000510.SH', category: '中证A500' },
]
const RANGES = [
  { n: 60, label: '60日' },
  { n: 120, label: '120日' },
  { n: 250, label: '250日' },
  { n: 0, label: '全部' },
] as const
// A 股语义色 (与 EChartsCandlestick 一致)
const BULL = '#C74040'
const BEAR = '#2D9B65'

const QUALITY: Record<string, { label: string; cls: string }> = {
  ok: { label: '正常', cls: 'bg-emerald-400/10 text-emerald-400' },
  share_pending: { label: '份额待更新', cls: 'bg-warning/10 text-warning' },
  nav_pending: { label: '净值待更新', cls: 'bg-warning/10 text-warning' },
  split_merge: { label: '折算/合并', cls: 'bg-accent/10 text-accent' },
  no_baseline: { label: '无基期', cls: 'bg-muted/10 text-muted' },
  missing: { label: '缺失', cls: 'bg-muted/10 text-muted' },
}

const SESSION: Record<string, { label: string; cls: string }> = {
  open: { label: '交易中', cls: 'bg-emerald-400/10 text-emerald-400' },
  closed: { label: '已收盘', cls: 'bg-muted/10 text-muted' },
  holiday: { label: '休市', cls: 'bg-muted/10 text-muted' },
}

interface Stats {
  shareLatest: string | null
}

function fmtYi(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '-' : ''
  return `${sign}${(Math.abs(v) / 1e8).toFixed(2)} 亿`
}

function fmtSigned(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const abs = Math.abs(v)
  const sign = v > 0 ? '+' : v < 0 ? '-' : ''
  if (abs >= 1e8) return `${sign}${(abs / 1e8).toFixed(2)}亿`
  if (abs >= 1e4) return `${sign}${(abs / 1e4).toFixed(2)}万`
  return `${sign}${abs.toFixed(0)}`
}

function fmtTime(iso: string | null | undefined): string {
  if (!iso) return '—'
  return iso.slice(0, 16).replace('T', ' ')
}

function win(windows: WideBaseWindows | undefined, n: string): WideBaseWindow {
  return windows?.[n as keyof WideBaseWindows] ?? { value: null, covered: 0, total: 0 }
}

/**
 * 把当日估算填进序列末位 (单位已换算成亿元)。末日已入库实际值时不覆盖;
 * 末日只是日历占位 (份额未披露, 实际值为 null) 时替换该占位, 否则追加新点。
 */
export function appendEstimate(
  dates: string[],
  values: (number | null)[],
  estimate: WideBaseEstimate | undefined,
  cat?: string,
): { dates: string[]; values: (number | null)[]; estimatedLast: boolean; addedPoint: boolean } {
  const est = cat ? estimate?.categories?.[cat] : estimate
  if (est?.value == null || !est.as_of) return { dates, values, estimatedLast: false, addedPoint: false }
  const day = est.as_of.slice(0, 10)
  const last = dates.length - 1
  if (last >= 0 && dates[last] >= day) {
    if (dates[last] > day || values[last] != null) {
      return { dates, values, estimatedLast: false, addedPoint: false }
    }
    const filled = [...values]
    filled[last] = est.value / 1e8
    return { dates, values: filled, estimatedLast: true, addedPoint: false }
  }
  return {
    dates: [...dates, day],
    values: [...values, est.value / 1e8],
    estimatedLast: true,
    addedPoint: true,
  }
}

function qualityOf(code: string) {
  return QUALITY[code] ?? QUALITY.missing
}

function readFirstVisitDone(): boolean {
  try {
    return sessionStorage.getItem(FIRST_VISIT_KEY + cnToday()) === '1'
  } catch {
    return true // 隐私模式禁用 sessionStorage: 只 GET, 不阻塞
  }
}

function markFirstVisitDone(): void {
  try {
    sessionStorage.setItem(FIRST_VISIT_KEY + cnToday(), '1')
  } catch { /* ignore */ }
}

export function WideBase() {
  const qc = useQueryClient()
  const started = useRef(false)

  const refresh = useMutation({
    mutationFn: api.wideBaseRefresh,
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: QK.wideBaseOverview })
    },
  })

  // 首进当天只自动采集一次; 采集在后台跑, 页面先读已有快照, 完成后失效重取。
  useEffect(() => {
    if (readFirstVisitDone() || started.current) return
    started.current = true
    markFirstVisitDone()
    refresh.mutate()
  }, [refresh])

  const overview = useQuery({
    queryKey: QK.wideBaseOverview,
    queryFn: api.wideBaseOverview,
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  })

  const data = overview.data
  const etfs = data?.etfs ?? []
  const busy = overview.isLoading

  const navList = useMemo(
    () => etfs.filter(e => e.symbol).map(e => ({ symbol: e.symbol, name: e.name })),
    [etfs],
  )

  const stats = useMemo<Stats>(() => {
    // 最近份额日 = 最近一个净买入可算出的交易日 (份额+净值齐备), 推算日不算
    const ser = data?.series
    let shareLatest: string | null = null
    if (ser) {
      for (let i = ser.total.length - 1; i >= 0; i--) {
        if (ser.total[i] != null) {
          shareLatest = ser.dates[i]
          break
        }
      }
    }
    return { shareLatest }
  }, [data])

  const lastErrors = data?.refresh_state.last_result?.errors ?? []
  const session = data ? (SESSION[data.session.state] ?? SESSION.closed) : null

  const manualRefresh = () => {
    markFirstVisitDone()
    refresh.mutate()
  }

  return (
    <div className="flex h-full flex-col">
      <PageHeader
        title="宽基动向"
        subtitle={
          data
            ? `数据时刻 ${fmtTime(data.as_of)} · 最近份额日 ${stats.shareLatest ?? '—'} · ${data.etfs.length} 只宽基 ETF`
            : '35 只宽基 ETF 的份额 / 净值 / 一级净申购'
        }
        titleExtra={
          <span className="rounded bg-accent/10 px-1.5 py-0.5 text-[10px] text-accent">国家队ETF</span>
        }
        right={
          <div className="flex items-center gap-2">
            {session && (
              <span className={cn('rounded px-1.5 py-0.5 text-[10px]', session.cls)}>{session.label}</span>
            )}
            <button
              type="button"
              onClick={manualRefresh}
              disabled={refresh.isPending}
              className="inline-flex h-8 items-center gap-1.5 rounded-btn border border-border px-3 text-xs text-accent transition-colors hover:bg-elevated disabled:opacity-50"
            >
              <RefreshCw className={cn('h-3.5 w-3.5', refresh.isPending && 'animate-spin')} />
              {refresh.isPending ? '更新中…' : '更新'}
            </button>
          </div>
        }
      />

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
        <div className="mx-auto max-w-6xl space-y-3">
          {(refresh.isError || lastErrors.length > 0) && (
            <div className="flex items-start gap-2 rounded-card border border-danger/30 bg-danger/5 px-3 py-2 text-[11px] text-danger">
              <AlertTriangle className="mt-px h-3.5 w-3.5 shrink-0" />
              <span className="min-w-0 break-words">
                {refresh.isError
                  ? `更新失败：${refresh.error?.message ?? '未知错误'}`
                  : `最近一次更新有告警：${lastErrors.slice(0, 3).join('；')}`}
              </span>
            </div>
          )}

          {overview.isError ? (
            <ErrorState
              hint={overview.error?.message}
              retrying={overview.isFetching}
              onRetry={() => { void overview.refetch() }}
            />
          ) : busy ? (
            <LoadingBlock />
          ) : !data ? null : data.upstream.state === 'uninitialized' ? (
            <EmptyState
              icon={Database}
              title="尚未初始化份额"
              hint="把上游的 _etf_shares_cache.json 放到 data/user_data/extensions/wide_base_flow/import/，或设置 WIDE_BASE_UPSTREAM_DIR，然后点「更新」。只需导入一次。"
            />
          ) : data.calendar.state === 'empty' ? (
            <EmptyState
              icon={Database}
              title="本地无 ETF 日线"
              hint="先在数据页同步 ETF 日线，宽基动向的窗口与涨跌幅都依赖本地定版日线。"
            />
          ) : etfs.length === 0 ? (
            <EmptyState title="标的池为空" hint="ETF 维表里没有命中这 35 只宽基 ETF，请先同步 ETF 维表。" />
          ) : (
            <>
              <KpiRow data={data} />
              <DailyNetBar series={data.series} estimate={data.estimate} />
              <LinkageChart series={data.series} estimate={data.estimate} />
              <CategoryTable categories={data.categories} estimate={data.estimate} />
              <EtfTable etfs={etfs} navList={navList} />
              <ScheduleCard data={data} />
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function LoadingBlock() {
  return (
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
      {Array.from({ length: 4 }).map((_, i) => (
        <div key={i} className="space-y-2 rounded-card border border-border bg-surface p-4">
          <Skeleton w="w-1/3" h="h-3" />
          <Skeleton w="w-2/3" h="h-5" />
        </div>
      ))}
    </div>
  )
}

function kpiTone(v: number | null): 'bull' | 'bear' | 'neutral' {
  return v == null ? 'neutral' : v > 0 ? 'bull' : v < 0 ? 'bear' : 'neutral'
}

const EST_STATUS: Record<string, string> = {
  warmup: '开盘预热中',
  no_session: '非交易时段',
  no_today: '当日无成交',
  no_baseline: '基线不足',
  degenerate: '数据异常',
  normal: '正常波动',
  no_direction: '方向不明',
  error: '估算失败',
  not_implemented: '点更新',
}
const EST_CONF: Record<string, string> = { high: '高置信', medium: '中置信', low: '低置信' }

export function kpiView(data: WideBaseOverview) {
  const { kpi, session } = data
  const est = data.estimate
  const currentReady = kpi.current.value != null && kpi.current.covered > 0
  const isTradingDay = session.is_trading_day
  const computedToday = isTradingDay && currentReady && kpi.current.date === data.today
  // 不适用才隐藏 (非交易日 / 当日已算出); 适用但未达门槛时仍显示卡片, 金额为「—」
  const showEstimate = isTradingDay && !computedToday
  const hasValue = showEstimate && est?.value != null
  const latest = kpi.current.value != null ? kpi.current : kpi.previous
  return {
    showEstimate,
    estimateValue: hasValue ? est.value : null,
    estimateSub: hasValue
      ? `二级估算 · ${EST_CONF[est.confidence ?? ''] ?? '估算'}`
      : EST_STATUS[est?.status ?? ''] ?? '估算中',
    latestValue: latest.value,
    latestDate: latest.date ?? '—',
  }
}

function KpiRow({ data }: { data: WideBaseOverview }) {
  const { kpi } = data
  const { showEstimate, estimateValue, estimateSub, latestValue, latestDate } = kpiView(data)
  const cells = [
    ...(showEstimate
      ? [<KpiCell key="estimate" label="当日估算" value={fmtYi(estimateValue)} sub={estimateSub} tone={kpiTone(estimateValue)} />]
      : []),
    <KpiCell
      key="latest"
      label="最新交易日"
      value={fmtYi(latestValue)}
      sub={latestDate}
      tone={kpiTone(latestValue)}
    />,
  ]
  KPI_WINDOWS.forEach(w => {
    const cell = kpi.windows[w.key]
    cells.push(
      <KpiCell
        key={w.key}
        label={`${w.label}累计`}
        value={fmtYi(cell.value)}
        sub={`共${cell.covered}/${cell.total}个交易日`}
        tone={kpiTone(cell.value)}
      />,
    )
  })
  return (
    <section className="space-y-2">
      <SectionTitle icon={Activity} title="净买卖概览" hint="一级申购 · 亿元" hintInline />
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">{cells}</div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-card border border-border bg-surface px-4 py-2 text-[11px] text-muted">
        <span>正常 <b className="text-emerald-400">{data.quality.ok}</b></span>
        <span>待更新 <b className="text-warning">{data.quality.pending}</b></span>
        <span>缺失 <b className="text-muted">{data.quality.missing}</b></span>
        <span>折算/合并 <b className="text-accent">{data.quality.split_merge}</b></span>
        <span>交易日历 {data.calendar.days} 天 · 最新 {data.calendar.latest ?? '—'}</span>
      </div>
    </section>
  )
}

/** 项目内共用的最小 ECharts 挂载: 主题/切换由 option 重建驱动, 卸载即 dispose。 */
function useEChart(option: echarts.EChartsOption) {
  const ref = useRef<HTMLDivElement>(null)
  const instRef = useRef<echarts.ECharts | null>(null)
  useEffect(() => {
    if (!ref.current) return
    const inst = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    instRef.current = inst
    const onResize = () => inst.resize()
    window.addEventListener('resize', onResize)
    return () => {
      window.removeEventListener('resize', onResize)
      inst.dispose()
      instRef.current = null
    }
  }, [])
  useEffect(() => {
    const inst = instRef.current
    if (inst && !inst.isDisposed()) {
      inst.setOption(option, { notMerge: true })
      inst.resize()
    }
  }, [option])
  return ref
}

function DailyNetBar({ series, estimate }: { series: WideBaseFlowSeries; estimate: WideBaseEstimate }) {
  const ct = useChartTheme()
  const option = useMemo<echarts.EChartsOption>(() => {
    const withEst = appendEstimate(series.dates.slice(-21), series.total.slice(-21).map(v => (v == null ? null : v / 1e8)), estimate)
    const dates = withEst.dates
    const values = withEst.values
    return {
      animation: false,
      grid: { left: 52, right: 16, top: 12, bottom: 28 },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        textStyle: { color: ct.tooltipText, fontSize: 11 },
        formatter: (params: any) => {
          const p = Array.isArray(params) ? params[0] : null
          if (!p) return ''
          const v = values[p.dataIndex]
          const shown = v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(2)}`
          const tag = withEst.estimatedLast && p.dataIndex === dates.length - 1 ? ' · 二级估算' : ''
          return `${dates[p.dataIndex] ?? ''}<br/>净买卖 <b style="color:${v == null ? ct.text : v >= 0 ? BULL : BEAR}">${shown}</b> 亿元${tag}`
        },
      },
      xAxis: {
        type: 'category',
        data: dates.map(d => d.slice(5)),
        axisLine: { lineStyle: { color: ct.border } },
        axisTick: { show: false },
        axisLabel: { color: ct.text, fontSize: 10 },
      },
      yAxis: {
        type: 'value',
        splitLine: { lineStyle: { color: ct.grid } },
        axisLabel: { color: ct.text, fontSize: 10 },
      },
      series: [{
        type: 'bar',
        barMaxWidth: 20,
        data: values.map((v, i) => ({
          value: v,
          itemStyle: {
            color: v == null ? ct.border : v >= 0 ? BULL : BEAR,
            opacity: withEst.estimatedLast && i === values.length - 1 ? 0.55 : 1,
          },
        })),
      }],
    } as unknown as echarts.EChartsOption
  }, [series, estimate, ct])
  const ref = useEChart(option)
  return (
    <section className="rounded-card border border-border bg-surface p-3">
      <SectionTitle icon={BarChart3} title="全部品种 · 每日净买卖合计（近21个交易日，亿元，末柱为当日估算）" />
      <div ref={ref} className="h-[220px] w-full" />
    </section>
  )
}

function LinkageChart({ series, estimate }: { series: WideBaseFlowSeries; estimate: WideBaseEstimate }) {
  const ct = useChartTheme()
  const [choiceIdx, setChoiceIdx] = useState(0)
  const [range, setRange] = useState<number>(120)
  const choice = INDEX_CHOICES[choiceIdx]

  const kline = useQuery({
    queryKey: QK.kline(choice.symbol, 'wide-base-days', '400', undefined),
    queryFn: () => api.klineDaily(choice.symbol, 400),
    enabled: !!choice.symbol,
    staleTime: 5 * 60_000,
    refetchOnWindowFocus: false,
  })
  const klineByDate = useMemo(
    () => new Map((kline.data?.rows ?? []).map(r => [r.date.slice(0, 10), r])),
    [kline.data],
  )

  const option = useMemo<echarts.EChartsOption>(() => {
    const flowCol = choice.category ? series.categories[choice.category] ?? [] : series.total
    const dates = series.dates
    const start = range > 0 ? Math.max(0, dates.length - range) : 0
    const shown = dates.slice(start)
    const ks = shown.map(d => {
      const r = klineByDate.get(d)
      return r ? [r.open, r.close, r.low, r.high] : [null, null, null, null]
    })
    const qs = shown.map((_, i) => {
      const v = flowCol[start + i]
      return v == null ? null : v / 1e8
    })
    const hs = shown.map((_, i) => {
      const v = series.holdings[start + i]
      return v == null ? null : v / 1e8
    })
    const withEst = appendEstimate([...shown], [...qs], estimate, choice.category)
    const axis = withEst.dates
    const flow = withEst.values
    const candle = withEst.addedPoint ? [...ks, [null, null, null, null]] : ks
    const hold = withEst.addedPoint ? [...hs, null] : hs
    return {
      animation: false,
      axisPointer: { link: [{ xAxisIndex: [0, 1] }], lineStyle: { color: ct.crosshair } },
      grid: [
        { left: 58, right: 62, top: 14, height: 270 },
        { left: 58, right: 62, top: 306, height: 120 },
      ],
      xAxis: [
        {
          type: 'category', data: axis, gridIndex: 0, boundaryGap: true,
          axisLine: { lineStyle: { color: ct.border } }, axisTick: { show: false },
          axisLabel: { color: ct.text, fontSize: 10 },
        },
        {
          type: 'category', data: axis, gridIndex: 1,
          axisLine: { lineStyle: { color: ct.border } }, axisTick: { show: false },
          axisLabel: { show: false },
        },
      ],
      yAxis: [
        {
          scale: true, gridIndex: 0, position: 'right',
          splitLine: { lineStyle: { color: ct.grid } }, axisLabel: { color: ct.text, fontSize: 10 },
        },
        {
          scale: true, gridIndex: 1, position: 'left', name: '净买入(亿)',
          nameTextStyle: { color: ct.text, fontSize: 9 }, splitLine: { show: false },
          axisLabel: { color: ct.text, fontSize: 10 },
        },
        {
          scale: true, gridIndex: 1, position: 'right', name: '持仓(亿)',
          nameTextStyle: { color: ct.text, fontSize: 9 }, splitLine: { show: false },
          axisLabel: { color: ct.text, fontSize: 10, formatter: (v: number) => v.toFixed(0) },
        },
      ],
      dataZoom: [
        { type: 'inside', xAxisIndex: [0, 1] },
        {
          type: 'slider', xAxisIndex: [0, 1], height: 16, bottom: 0,
          borderColor: ct.border, fillerColor: ct.zoomFill,
          textStyle: { color: ct.text, fontSize: 9 },
          dataBackground: { lineStyle: { color: ct.border }, areaStyle: { color: ct.fillSubtle } },
          handleStyle: { color: ct.text },
        },
      ],
      series: [
        {
          name: '指数K线', type: 'candlestick', xAxisIndex: 0, yAxisIndex: 0, data: candle,
          itemStyle: { color: BULL, color0: BEAR, borderColor: BULL, borderColor0: BEAR },
        },
        {
          name: '净买入', type: 'bar', xAxisIndex: 1, yAxisIndex: 1, barMaxWidth: 12,
          data: flow.map((v, i) => ({
            value: v,
            itemStyle: {
              color: v == null ? ct.border : v >= 0 ? BULL : BEAR,
              opacity: withEst.estimatedLast && i === flow.length - 1 ? 0.55 : 1,
            },
          })),
        },
        {
          name: '累计持仓', type: 'line', xAxisIndex: 1, yAxisIndex: 2, data: hold,
          showSymbol: false, lineStyle: { color: '#3B82F6', width: 1.5 }, itemStyle: { color: '#3B82F6' },
        },
      ],
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'cross' }, confine: true,
        backgroundColor: ct.tooltipBg, borderColor: ct.tooltipBorder,
        textStyle: { color: ct.tooltipText, fontSize: 11 },
        formatter: (params: any) => {
          const i = Array.isArray(params) ? (params[0]?.dataIndex ?? 0) : 0
          const k = candle[i]
          const ohlc = k && k[0] != null ? `开${k[0]} 高${k[3]} 低${k[2]} 收${k[1]}` : ''
          const q = flow[i]
          const h = hold[i]
          const qShown = q == null ? '—' : `${q >= 0 ? '+' : ''}${q.toFixed(2)}`
          const tag = withEst.estimatedLast && i === axis.length - 1 ? ' · 二级估算' : ''
          return `<div style="font-size:11px"><b>${axis[i] ?? ''}</b>${ohlc ? ` &nbsp;${ohlc}` : ''}`
            + `<br/>净买入 <b style="color:${q == null ? ct.text : q >= 0 ? BULL : BEAR}">${qShown}</b> 亿元${tag}`
            + `<br/>累计持仓 <b>${h == null ? '—' : h.toFixed(0)}</b> 亿元</div>`
        },
      },
    } as unknown as echarts.EChartsOption
  }, [series, klineByDate, choice.category, range, estimate, ct])
  const ref = useEChart(option)

  return (
    <section className="space-y-2 rounded-card border border-border bg-surface p-3">
      <SectionTitle icon={LineChart} title="指数K线 × 每日净买入 × 累计持仓" />
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[11px] text-muted">指数</span>
        <select
          value={choiceIdx}
          onChange={e => setChoiceIdx(Number(e.target.value))}
          className="rounded border border-border bg-elevated px-2 py-1 text-xs text-foreground outline-none focus:border-accent"
        >
          {INDEX_CHOICES.map((c, i) => <option key={c.symbol} value={i}>{c.label}</option>)}
        </select>
        <span className="ml-2 text-[11px] text-muted">显示范围</span>
        {RANGES.map(r => (
          <button
            key={r.n}
            type="button"
            onClick={() => setRange(r.n)}
            className={cn(
              'rounded border px-2 py-1 text-[11px] transition-colors',
              range === r.n
                ? 'border-accent bg-accent/10 text-accent'
                : 'border-border text-muted hover:border-accent/40 hover:text-foreground',
            )}
          >
            {r.label}
          </button>
        ))}
        {kline.isFetching && <span className="text-[10px] text-muted">K线加载中…</span>}
      </div>
      <div ref={ref} className="h-[520px] w-full" />
    </section>
  )
}

function CategoryTable({ categories, estimate }: { categories: WideBaseCategory[]; estimate: WideBaseEstimate }) {
  return (
    <section className="rounded-card border border-border bg-surface">
      <header className="border-b border-border px-4 py-2 text-xs font-medium text-foreground">分类汇总</header>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[720px] text-[11px]">
          <thead className="text-muted">
            <tr className="border-b border-border">
              <th className="px-3 py-1.5 text-left font-normal">分类</th>
              <th className="px-3 py-1.5 text-right font-normal" title="当日二级估算净买卖；无估算显示 —">当日净买卖(估)</th>
              <th className="px-3 py-1.5 text-right font-normal">有效/只数</th>
              {WINDOWS.map(n => (
                <th key={n} className="px-3 py-1.5 text-right font-normal">近{n}日</th>
              ))}
              <th className="px-3 py-1.5 text-right font-normal">涨跌幅中位数</th>
            </tr>
          </thead>
          <tbody>
            {categories.map(cat => {
              const est = estimate.categories?.[cat.name]
              const estValue = est?.value ?? null
              return (
              <tr key={cat.name} className="border-b border-border/60 last:border-0">
                <td className="px-3 py-1.5 text-foreground">{cat.name}</td>
                <td
                  className={cn('px-3 py-1.5 text-right font-mono', priceColorClass(estValue))}
                  title={estValue == null ? (EST_STATUS[est?.status ?? ''] ?? '估算中') : `${EST_CONF[est?.confidence ?? ''] ?? ''} · 二级估算`}
                >
                  {fmtYi(estValue)}
                </td>
                <td className="px-3 py-1.5 text-right font-mono text-muted">
                  {cat.valid}/{cat.codes}{cat.pending ? ` · 待更新 ${cat.pending}` : ''}
                </td>
                {WINDOWS.map(n => (
                  <td key={n} className="px-3 py-1.5 text-right font-mono text-secondary">{fmtYi(win(cat.windows, n).value)}</td>
                ))}
                <td className={cn('px-3 py-1.5 text-right font-mono', priceColorClass(cat.median_change_pct))}>{fmtPct(cat.median_change_pct)}</td>
              </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function EtfTable({ etfs, navList }: { etfs: WideBaseEtf[]; navList: { symbol: string; name: string }[] }) {
  return (
    <section className="rounded-card border border-border bg-surface">
      <header className="border-b border-border px-4 py-2 text-xs font-medium text-foreground">ETF 明细</header>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[980px] text-[11px]">
          <thead className="text-muted">
            <tr className="border-b border-border">
              {['代码', '名称', '分类', '收盘', '涨跌幅', '成交额', '份额', '份额变化', '净值', '净申购', '质量'].map(h => (
                <th
                  key={h}
                  className={cn(
                    'px-3 py-1.5 font-normal',
                    h === '代码' || h === '名称' || h === '分类' || h === '质量' ? 'text-left' : 'text-right',
                  )}
                >
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {etfs.map(etf => {
              const quality = qualityOf(etf.quality)
              return (
                <tr key={etf.code} className="border-b border-border/60 last:border-0 hover:bg-elevated/40">
                  <td className="px-3 py-1.5">
                    <button
                      type="button"
                      disabled={!etf.symbol}
                      onClick={() => etf.symbol && openStockPreview({ symbol: etf.symbol, name: etf.name, navList })}
                      className="font-mono text-accent hover:underline disabled:text-muted disabled:no-underline"
                    >
                      {etf.code}
                    </button>
                  </td>
                  <td className="max-w-[140px] truncate px-3 py-1.5 text-foreground" title={etf.name}>{etf.name}</td>
                  <td className="px-3 py-1.5 text-muted">{etf.category}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-secondary">{fmtPrice(etf.close, 3)}</td>
                  <td className={cn('px-3 py-1.5 text-right font-mono', priceColorClass(etf.change_pct))}>{fmtPct(etf.change_pct)}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-secondary">{fmtBigNum(etf.amount)}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-secondary">
                    {fmtBigNum(etf.shares)}
                    {etf.share_gap && (
                      <span className="ml-1 rounded bg-warning/10 px-1 text-[9px] text-warning" title="份额日期由最近收盘日推算，中间缺失不止一个交易日">推算</span>
                    )}
                  </td>
                  <td className={cn('px-3 py-1.5 text-right font-mono', priceColorClass(etf.share_change))}>{fmtSigned(etf.share_change)}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-secondary">{fmtPrice(etf.nav, 4)}</td>
                  <td className={cn('px-3 py-1.5 text-right font-mono font-medium', priceColorClass(etf.primary_flow))}>{fmtYi(etf.primary_flow)}</td>
                  <td className="px-3 py-1.5">
                    <span className={cn('rounded px-1.5 py-0.5 text-[10px]', quality.cls)}>{quality.label}</span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </section>
  )
}

function ScheduleCard({ data }: { data: WideBaseOverview }) {
  const schedule = data.refresh_state.schedule
  const postClose = schedule.post_close_day === data.today
  const preOpen = schedule.pre_open_day === data.today
  const last = data.refresh_state.last_result
  return (
    <section className="rounded-card border border-border bg-surface p-4">
      <div className="text-xs font-medium text-foreground">定时任务</div>
      <div className="mt-2 grid gap-2 text-[11px] sm:grid-cols-2">
        <div className="flex items-center gap-2">
          <span className={cn('h-1.5 w-1.5 rounded-full', postClose ? 'bg-emerald-400' : 'bg-muted/40')} />
          <span className="text-secondary">盘后更新</span>
          <span className="text-muted">{postClose ? `今日已更新 · ${fmtTime(data.refresh_state.last_at)}` : '待 15:10 后自动更新'}</span>
        </div>
        <div className="flex items-center gap-2">
          <span className={cn('h-1.5 w-1.5 rounded-full', preOpen ? 'bg-emerald-400' : 'bg-muted/40')} />
          <span className="text-secondary">盘前补漏</span>
          <span className="text-muted">{preOpen ? '今日已检查' : '08:30–09:10 检查上一交易日缺口'}</span>
        </div>
      </div>
      <div className="mt-1.5 text-[10px] text-muted">
        最近刷新 {fmtTime(data.refresh_state.last_at)}
        {last?.trigger ? ` · 触发 ${last.trigger}` : ''}
        {last?.status ? ` · 状态 ${last.status}` : ''}
        {data.refresh_state.running ? ' · 正在更新…' : ''}
      </div>
    </section>
  )
}
