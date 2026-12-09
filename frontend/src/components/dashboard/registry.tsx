/**
 * 看板组件注册表 — 每个可摆放组件的类型、标签、图标、尺寸约束与渲染。
 *
 * render(ctx, item?) 输出该组件的完整卡片(自带边框/标题, 与抽离前视觉一致);
 * DashboardGrid 负责定位/拖拽/缩放壳, 不感知具体组件内部。
 */
import type { CSSProperties } from 'react'
import type { ReactNode } from 'react'
import { lazy, Suspense, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { BarChart3, BellRing, Flame, Gauge, Layers, LineChart, Link2, Sparkles, Target, TrendingUp, TrendingDown, Coins, Repeat } from 'lucide-react'
import { api, type AlertEvent, type OverviewMarket, type TimelineCompareResponse } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { fmtBigNum, priceColorClass } from '@/lib/format'
import { toNavItems, type NavItem } from '@/lib/listNav'
import type { DimensionMembersTarget } from '@/components/DimensionMembersDialog'
import { CORE_INDEXES } from '@/components/Layout'
import { SealedBadge } from '@/components/SealedBadge'
import { scoreColor, fmtPrice, fmtStockPct, pctClass, compactCount, SectionTitle, MiniMetric, KpiCell, StockNameButton } from './shared'
import { EmotionScoreConfigDialog } from './EmotionScoreConfigDialog'
import {
  IndexTicker, BreadthBar, DistributionBars, EmotionRadar, LadderMini, StockList, HotRankCard, MonitorWidget,
  stockListNav, rankNav,
} from './widgets'
import type { DashboardItem, WidgetType } from './layout'
import { GRID_MARGIN, GRID_ROW_HEIGHT } from './layout'
import { ExternalLinkWidget } from './ExternalLinkWidget'
import { StockTimelineWidget } from './StockTimelineWidget'

/** 分时图按需加载: echarts 体积大, 只在真的摆了这块卡片时才拉取 */
const EChartsIntraday = lazy(() => import('@/components/EChartsIntraday').then(m => ({ default: m.EChartsIntraday })))

/** 看板分时图选中的指数 (核心四只之一), 记住上次选择 */
const INTRADAY_LS_KEY = 'dashboard_index_minute_symbol'

/** 渲染上下文: 数据切片与交互回调(由 Dashboard 页提供, 组件不自取数据) */
export interface WidgetCtx {
  data: OverviewMarket
  score: number
  hasDepth: boolean
  sealedReady: boolean
  isSealedDegrade: boolean
  hasExtensionRoute: (path: string) => boolean
  /** 来源榜当前选中的 symbol (StockPreviewDialog 高亮), source 如 'gain' | 'concept' | 'alert' */
  activeSymbol: (source: DashboardPreviewSource) => string | undefined
  openStock: (source: DashboardPreviewSource, symbol: string, name?: string, navList?: NavItem[]) => void
  openDimension: (t: DimensionMembersTarget) => void
  openAlert: (ev: AlertEvent, navList?: NavItem[]) => void
  /** 更新布局项(如多实例 widget 的 p 配置) */
  patchItem: (id: string, patch: Partial<Pick<DashboardItem, 'p'>>) => void
  /** 多股分时统一数据(所有 stock-timeline 实例共用一次请求) */
  timelineCompare?: TimelineCompareResponse
  timelineCompareLoading?: boolean
}

export type DashboardPreviewSource = 'gain' | 'loss' | 'amount' | 'active' | 'concept' | 'industry' | 'alert' | 'highest-streak' | 'ladder'

export interface WidgetDef {
  id: WidgetType
  label: string
  icon: typeof Flame
  minW: number
  minH: number
  /** 默认尺寸(添加新实例时), 布局默认坐标在 DEFAULT_LAYOUT */
  defW: number
  defH: number
  render: (ctx: WidgetCtx, item: DashboardItem) => ReactNode
}

function sectionCard(children: ReactNode, opts: { className?: string; style?: CSSProperties } = {}): ReactNode {
  return (
    <section
      style={opts.style}
      className={`h-full overflow-hidden rounded-card border border-border bg-surface/80 p-1.5 ${opts.className ?? ''}`}
    >
      {children}
    </section>
  )
}

/** 情绪雷达卡片 — 自带评分口径配置入口 (齿轮 → 对话框)。
 *  单独成组件是因为对话框开关是卡片级状态, 不放进全局 WidgetCtx。 */
function EmotionRadarCard({ ctx }: { ctx: WidgetCtx }) {
  const [configOpen, setConfigOpen] = useState(false)
  return (
    <>
      {sectionCard(
        <>
          <SectionTitle
            icon={Sparkles}
            title="情绪雷达"
            hint={`情绪评分 ${ctx.score}`}
            onConfig={() => setConfigOpen(true)}
            configTitle="配置情绪评分的计算方式"
          />
          <EmotionRadar radar={ctx.data.radar} score={ctx.score} />
        </>,
        { style: { borderColor: `${scoreColor(ctx.score)}40` } },
      )}
      {configOpen && <EmotionScoreConfigDialog onClose={() => setConfigOpen(false)} />}
    </>
  )
}

function ladderHref(ctx: WidgetCtx, direction: 'up' | 'down' = 'up'): string | undefined {
  if (!ctx.hasExtensionRoute('/limit-ladder')) return undefined
  const params = new URLSearchParams({ direction })
  if (ctx.data.as_of) params.set('date', ctx.data.as_of)
  return `/limit-ladder?${params}`
}

function LadderMetric({ to, label, className, children }: {
  to?: string
  label: string
  className: string
  children: ReactNode
}) {
  if (!to) return <span className={className}>{children}</span>
  return (
    <Link to={to} aria-label={label}
      className={`${className} rounded-sm underline decoration-current/30 underline-offset-2 hover:decoration-current focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-accent`}
    >
      {children}
    </Link>
  )
}

/** 指数分时 — 数据走 /api/index/minute(实时接口, 后端仅当日有效), 昨收取自看板指数行情 */
function IndexIntradayWidget({ ctx, height }: { ctx: WidgetCtx; height: number }) {
  const [symbol, setSymbol] = useState(
    () => localStorage.getItem(INTRADAY_LS_KEY) ?? CORE_INDEXES[0].symbol,
  )
  const day = ctx.data.as_of?.slice(0, 10) ?? ''
  const prevClose = ctx.data.indices.find(i => i.symbol === symbol)?.prev_close ?? undefined
  const minute = useQuery({
    queryKey: QK.indexMinute(symbol, day),
    queryFn: () => api.indexMinute(symbol),
    refetchInterval: 60_000,
    staleTime: 55_000,
  })
  const rows = minute.data?.rows ?? []
  const onSymbolChange = (value: string) => {
    setSymbol(value)
    localStorage.setItem(INTRADAY_LS_KEY, value)
  }
  return (
    <div className="flex h-full flex-col">
      <SectionTitle
        icon={LineChart}
        title="指数分时"
        hint={
          <select
            aria-label="选择分时指数"
            className="cursor-pointer rounded bg-transparent text-[10px] text-muted outline-none hover:text-accent focus-visible:text-accent"
            value={symbol}
            onChange={event => onSymbolChange(event.target.value)}
          >
            {CORE_INDEXES.map(item => <option key={item.symbol} value={item.symbol}>{item.name}</option>)}
          </select>
        }
      />
      {rows.length > 0 ? (
        <Suspense fallback={<div className="flex flex-1 items-center justify-center text-xs text-muted">图表加载中…</div>}>
          <EChartsIntraday data={rows} assetType="index" prevClose={prevClose} height={height} fitWidth />
        </Suspense>
      ) : (
        <div className="flex flex-1 items-center justify-center text-xs text-muted">
          {minute.isLoading ? '加载中…' : '暂无分时数据'}
        </div>
      )}
    </div>
  )
}

/** 成交额卡片副行: 均额 + 较昨日同一时刻的增量 (昨日同时刻没采到就不显示第二行) */
function AmountDelta({ amount }: { amount: OverviewMarket['amount'] }) {
  const prev = amount.prev_same_time
  if (prev == null || prev <= 0) return null
  const delta = amount.total - prev
  const pct = (delta / prev) * 100
  return (
    <span className={delta >= 0 ? 'ml-1 text-[10px] font-normal text-bull' : 'ml-1 text-[10px] font-normal text-bear'}>
      {delta >= 0 ? '+' : '-'}{fmtBigNum(Math.abs(delta))} ({pct >= 0 ? '+' : ''}{pct.toFixed(1)}%)
    </span>
  )
}

function AmountKpiSub({ amount }: { amount: OverviewMarket['amount'] }) {
  const prev = amount.prev_same_time
  if (prev == null || prev <= 0) return <>均额 {fmtBigNum(amount.avg)}</>
  const delta = amount.total - prev
  const pct = (delta / prev) * 100
  return (
    <>
      均额 {fmtBigNum(amount.avg)}
      <br />
      <span className={delta >= 0 ? 'text-bull' : 'text-bear'}>
        较昨同刻 {delta >= 0 ? '+' : '-'}{fmtBigNum(Math.abs(delta))} ({pct >= 0 ? '+' : ''}{pct.toFixed(1)}%)
      </span>
    </>
  )
}

/** 资金流 — 成交额(含东财预测值) + 主力净流入 (东财轮询快照; 无数据显示 --) */
function FundFlowWidget({ ctx }: { ctx: WidgetCtx }) {
  const { amount, main_net_inflow: net, amount_prediction: pred } = ctx.data
  return (
    <div className="grid h-full grid-cols-2 gap-1">
      <KpiCell
        label="成交额"
        value={<>
          {fmtBigNum(amount.total)}
          <AmountDelta amount={amount} />
          <span title="东财预测全天成交额 (沪深京, 不落盘)" className="ml-1 whitespace-nowrap text-[10px] font-normal text-muted">
            预测 {pred == null ? '--' : fmtBigNum(pred)}
          </span>
        </>}
        sub={`均额 ${fmtBigNum(amount.avg)}`}
      />
      <KpiCell
        label="主力净流入"
        value={net == null ? '--' : <span className={priceColorClass(net)}>{net >= 0 ? '+' : '-'}{fmtBigNum(Math.abs(net))}</span>}
        sub={net == null ? '暂无数据' : '沪深 · 东财'}
      />
    </div>
  )
}

function KpiWidget({ ctx }: { ctx: WidgetCtx }) {
  const { data, hasDepth, isSealedDegrade, sealedReady } = ctx
  const strongUp = data.breadth.strong_up ?? 0
  const strongDown = data.breadth.strong_down ?? 0
  const upLadder = ladderHref(ctx)
  const downLadder = ladderHref(ctx, 'down')
  const highestTier = data.limit.tiers.find(t => t.boards === data.limit.max_boards)
  const topStocks = (highestTier?.stocks ?? []).filter(stock => stock.symbol).slice(0, 3)
  const highestBoards = `${data.limit.max_boards || 0}板`
  return (
    <div className="grid h-full grid-cols-3 gap-1 xl:grid-cols-4">
      <KpiCell label="强势 / 弱势" value={<><span className="text-bull">{strongUp}</span><span className="text-muted">/</span><span className="text-bear">{strongDown}</span></>} sub="涨跌 ≥3%" />
      <KpiCell
        label={<span className="inline-flex items-center gap-1">涨停 / 跌停<SealedBadge degraded={isSealedDegrade} hasDepth={hasDepth} isHistorical={false} sealedReady={sealedReady} sealedCountsUp={{ real: data.limit.limit_up, fake: data.limit.fake_up ?? 0, pending: 0 }} sealedCountsDown={{ real: data.limit.limit_down, fake: data.limit.fake_down ?? 0, pending: 0 }} rawUp={data.limit.limit_up + (data.limit.fake_up ?? 0)} rawDown={data.limit.limit_down + (data.limit.fake_down ?? 0)} invalidateKeys={['overview-market', 'limit-ladder']} /></span>}
        value={<>
          <LadderMetric to={upLadder} label={`查看涨停梯队，${data.limit.limit_up}只`} className="text-bull">{data.limit.limit_up}</LadderMetric>
          <span className="text-muted">/</span>
          <LadderMetric to={downLadder} label={`查看跌停梯队，${data.limit.limit_down}只`} className="text-bear">{data.limit.limit_down}</LadderMetric>
        </>}
        sub={`封板率 ${(data.limit.seal_rate ?? 0).toFixed(0)}%`}
      />
      <KpiCell
        label="最高连板"
        value={<LadderMetric to={upLadder} label={`查看连板梯队，最高${highestBoards}`} className="text-accent">{highestBoards}</LadderMetric>}
        sub={topStocks.length ? (
          <span className="flex gap-1.5">
            {topStocks.map(stock => (
              <StockNameButton key={stock.symbol} symbol={stock.symbol} name={stock.name}
                onClick={(symbol, name) => ctx.openStock('highest-streak', symbol, name, toNavItems(topStocks))}
                className={ctx.activeSymbol('highest-streak') === stock.symbol ? 'text-accent' : 'text-secondary'}
              />
            ))}
          </span>
        ) : `梯队 ${data.limit.tiers.length}`}
      />
      <KpiCell label="成交额" value={fmtBigNum(data.amount.total)} sub={<AmountKpiSub amount={data.amount} />} />
      <KpiCell label="换手 / 量比" value={`${fmtPrice(data.activity.avg_turnover, 1)}% / ${fmtPrice(data.activity.vol_ratio, 2)}`} sub={`高换手 ${data.activity.high_turnover} · 放量占比 ${fmtPrice(data.activity.high_vol_ratio, 1)}%`} tone="accent" />
    </div>
  )
}

function TrendWidget({ ctx }: { ctx: WidgetCtx }) {
  const { data } = ctx
  return (
    <div className="flex h-full flex-col">
      <div>
        <SectionTitle icon={LineChart} title="趋势强度"
          action={ctx.hasExtensionRoute('/regime') ? { to: '/regime', label: '市场环境' } : undefined} />
        <div className="grid grid-cols-3 gap-1.5">
          <MiniMetric label="站上MA5" value={`${data.trend.above_ma5_pct.toFixed(0)}%`} cls="text-accent" />
          <MiniMetric label="站上MA20" value={`${data.trend.above_ma20_pct.toFixed(0)}%`} cls="text-accent" />
          <MiniMetric label="站上MA60" value={`${data.trend.above_ma60_pct.toFixed(0)}%`} cls="text-accent" />
          <MiniMetric label="60日新高" value={`${compactCount(data.trend.new_high)}`} cls="text-bull" />
          <MiniMetric label="60日新低" value={`${compactCount(data.trend.new_low)}`} cls="text-bear" />
          <MiniMetric label="高低比" value={`${data.trend.new_high + data.trend.new_low > 0 ? Math.round(data.trend.new_high / (data.trend.new_high + data.trend.new_low) * 100) : 50}%`} cls={data.trend.new_high >= data.trend.new_low ? 'text-bull' : 'text-bear'} />
        </div>
      </div>
      <div className="mt-1.5 border-t border-border pt-1.5">
        <SectionTitle icon={Target} title="实用监控" hint="盘中观察" />
        <div className="grid grid-cols-3 gap-1.5">
          <MiniMetric label="炸板" value={`${data.limit.broken ?? 0}`} cls="text-warning" />
          <MiniMetric label="跌停" value={`${data.limit.limit_down ?? 0}`} cls="text-bear" />
          <MiniMetric label="站上MA60" value={`${data.trend.above_ma60_pct.toFixed(0)}%`} cls="text-accent" />
          <MiniMetric label="新高/新低" value={`${compactCount(data.trend.new_high)}/${compactCount(data.trend.new_low)}`} cls={data.trend.new_high >= data.trend.new_low ? 'text-bull' : 'text-bear'} />
          <MiniMetric label="高换手数" value={`${data.activity.high_turnover}`} cls="text-accent" />
          <MiniMetric label="放量占比" value={`${fmtPrice(data.activity.high_vol_ratio, 1)}%`} cls="text-accent" />
        </div>
      </div>
    </div>
  )
}

function MonitorSection({ ctx }: { ctx: WidgetCtx }) {
  const monitorHref = ctx.hasExtensionRoute('/monitor') ? '/monitor' : undefined
  return (
    <section className="flex h-full min-h-0 flex-col overflow-hidden rounded-card border border-border bg-surface/80 p-1.5">
      <SectionTitle icon={BellRing} title="监控中心" action={monitorHref ? { to: monitorHref, label: '触发记录' } : undefined} />
      <div className="min-h-0 flex-1 overflow-y-auto">
        <MonitorWidget
          monitorHref={monitorHref}
          activeSymbol={ctx.activeSymbol('alert')}
          onStockClick={ctx.openAlert}
        />
      </div>
    </section>
  )
}

/** 外链渲染见 ExternalLinkWidget (registry ext-link 项) */

export const WIDGET_DEFS: WidgetDef[] = [
  {
    id: 'indices', label: '指数行情', icon: Gauge, minW: 4, minH: 2, defW: 12, defH: 2,
    render: ctx => (
      <div className="grid h-full grid-cols-2 gap-1 md:grid-cols-5">
        {ctx.data.indices.map(item => <IndexTicker key={item.symbol} item={item} />)}
      </div>
    ),
  },
  {
    id: 'fund-flow', label: '资金流', icon: Coins, minW: 2, minH: 2, defW: 4, defH: 2,
    render: ctx => <FundFlowWidget ctx={ctx} />,
  },
  {
    id: 'kpi', label: '大盘指标', icon: BarChart3, minW: 6, minH: 2, defW: 12, defH: 2,
    render: ctx => <KpiWidget ctx={ctx} />,
  },
  {
    id: 'distribution', label: '涨跌分布 / 广度', icon: BarChart3, minW: 3, minH: 6, defW: 4, defH: 8,
    render: ctx => sectionCard(
      <>
        <SectionTitle icon={BarChart3} title="涨跌分布 / 广度" hint={`${ctx.data.breadth.total}只`} />
        <DistributionBars rows={ctx.data.distribution} />
        <div className="mt-2">
          <BreadthBar data={ctx.data.breadth} />
        </div>
        <div className="mt-2 grid grid-cols-2 gap-1.5">
          <MiniMetric label="平均涨跌" value={fmtStockPct(ctx.data.breadth.avg_pct)} cls={`${pctClass(ctx.data.breadth.avg_pct)} !text-lg`} />
          <MiniMetric label="中位涨跌" value={fmtStockPct(ctx.data.breadth.median_pct)} cls={`${pctClass(ctx.data.breadth.median_pct)} !text-lg`} />
        </div>
      </>,
    ),
  },
  {
    id: 'radar', label: '情绪雷达', icon: Sparkles, minW: 3, minH: 7, defW: 4, defH: 8,
    render: ctx => <EmotionRadarCard ctx={ctx} />,
  },
  {
    id: 'trend', label: '趋势强度 / 实用监控', icon: LineChart, minW: 3, minH: 6, defW: 4, defH: 8,
    render: ctx => sectionCard(<TrendWidget ctx={ctx} />),
  },
  {
    id: 'concept-rank', label: '概念热度', icon: Flame, minW: 3, minH: 6, defW: 6, defH: 8,
    render: ctx => (
      <HotRankCard title="概念热度" rank={ctx.data.concept_rank}
        configUrl={ctx.hasExtensionRoute('/concept-analysis') ? '/concept-analysis' : undefined}
        activeSymbol={ctx.activeSymbol('concept')}
        onStockClick={(symbol, name) => ctx.openStock('concept', symbol, name, rankNav(ctx.data.concept_rank))}
        onDimensionClick={ctx.openDimension} />
    ),
  },
  {
    id: 'index-minute', label: '指数分时', icon: LineChart, minW: 3, minH: 6, defW: 4, defH: 9,
    render: (ctx, item) => sectionCard(
      <IndexIntradayWidget ctx={ctx} height={Math.max(120, item.h * (GRID_ROW_HEIGHT + GRID_MARGIN) - 56)} />,
    ),
  },
  {
    id: 'industry-rank', label: '行业热度', icon: Flame, minW: 3, minH: 6, defW: 6, defH: 8,
    render: ctx => (
      <HotRankCard title="行业热度" rank={ctx.data.industry_rank}
        configUrl={ctx.hasExtensionRoute('/industry-analysis') ? '/industry-analysis' : undefined}
        activeSymbol={ctx.activeSymbol('industry')}
        onStockClick={(symbol, name) => ctx.openStock('industry', symbol, name, rankNav(ctx.data.industry_rank))}
        onDimensionClick={ctx.openDimension} />
    ),
  },
  {
    id: 'gainers', label: '涨幅榜', icon: TrendingUp, minW: 2, minH: 7, defW: 3, defH: 10,
    render: ctx => (
      <StockList title="涨幅榜" rows={ctx.data.top_gainers} mode="gain"
        activeSymbol={ctx.activeSymbol('gain')}
        onStockClick={(symbol, name) => ctx.openStock('gain', symbol, name, stockListNav(ctx.data.top_gainers))} />
    ),
  },
  {
    id: 'losers', label: '跌幅榜', icon: TrendingDown, minW: 2, minH: 7, defW: 3, defH: 10,
    render: ctx => (
      <StockList title="跌幅榜" rows={ctx.data.top_losers} mode="loss"
        activeSymbol={ctx.activeSymbol('loss')}
        onStockClick={(symbol, name) => ctx.openStock('loss', symbol, name, stockListNav(ctx.data.top_losers))} />
    ),
  },
  {
    id: 'turnover', label: '成交额榜', icon: Coins, minW: 2, minH: 7, defW: 3, defH: 10,
    render: ctx => (
      <StockList title="成交额榜" rows={ctx.data.turnover_leaders} mode="amount"
        activeSymbol={ctx.activeSymbol('amount')}
        onStockClick={(symbol, name) => ctx.openStock('amount', symbol, name, stockListNav(ctx.data.turnover_leaders))} />
    ),
  },
  {
    id: 'activity', label: '活跃换手', icon: Repeat, minW: 2, minH: 7, defW: 3, defH: 10,
    render: ctx => (
      <StockList title="活跃换手" rows={ctx.data.active_leaders} mode="active"
        activeSymbol={ctx.activeSymbol('active')}
        onStockClick={(symbol, name) => ctx.openStock('active', symbol, name, stockListNav(ctx.data.active_leaders))} />
    ),
  },
  {
    id: 'ladder', label: '涨停梯队', icon: Flame, minW: 3, minH: 6, defW: 4, defH: 8,
    render: ctx => {
      const to = ladderHref(ctx)
      return sectionCard(
        <>
          <SectionTitle icon={Flame} title="涨停梯队"
            action={to ? { to, label: '完整梯队' } : undefined}
            hint={<span className="inline-flex items-center gap-1">{`涨停 ${ctx.data.limit.limit_up}`}{ctx.isSealedDegrade && <span className="text-[9px] px-1 rounded bg-yellow-500/10 text-yellow-600 dark:text-yellow-500">{ctx.hasDepth ? '未修正' : '降级'}</span>}</span>}
          />
          <LadderMini limit={ctx.data.limit} activeSymbol={ctx.activeSymbol('ladder')}
            onStockClick={(symbol, name, navList) => ctx.openStock('ladder', symbol, name, navList)}
          />
        </>,
        { className: 'flex min-h-0 flex-col' },
      )
    },
  },
  {
    id: 'monitor', label: '监控中心', icon: BellRing, minW: 2, minH: 6, defW: 4, defH: 10,
    render: ctx => <MonitorSection ctx={ctx} />,
  },
  {
    id: 'stock-timeline', label: '多股分时', icon: Layers, minW: 4, minH: 6, defW: 6, defH: 9,
    render: (ctx, item) => sectionCard(
      <StockTimelineWidget
        ctx={ctx}
        item={item}
        height={Math.max(140, item.h * (GRID_ROW_HEIGHT + GRID_MARGIN) - 12)}
      />,
    ),
  },
  {
    id: 'ext-link', label: '外部链接', icon: Link2, minW: 2, minH: 5, defW: 6, defH: 10,
    render: (_ctx, item) => <ExternalLinkWidget title={item.p?.title ?? '外部链接'} url={item.p?.url ?? 'about:blank'} />,
  },
]

const _DEF_INDEX = new Map(WIDGET_DEFS.map(d => [d.id, d]))

export function widgetDef(id: WidgetType): WidgetDef | undefined {
  return _DEF_INDEX.get(id)
}

export function isKnownWidgetType(t: string): boolean {
  return _DEF_INDEX.has(t as WidgetType)
}

export function minSizeOf(t: WidgetType): { w: number; h: number } {
  const d = _DEF_INDEX.get(t)
  return { w: d?.minW ?? 2, h: d?.minH ?? 4 }
}

/** 默认布局 — 用户定稿 v2(2026-09-27): 顶部通栏 → 中段四列等高(分布/雷达/趋势/梯队 各8行) → 双热度+右侧监控高栏 → 四榜单。
 * 坐标必须是竖直压实后的稳定形态(列内不留空隙), 否则 RGL 渲染时会自动上提,
 * 导致「恢复默认」的 JSON 等值判断永不成立、每次都落 blob 而非 null。 */
export const DEFAULT_LAYOUT: DashboardItem[] = [
  { i: 'indices', t: 'indices', x: 0, y: 0, w: 12, h: 2 },
  { i: 'fund-flow', t: 'fund-flow', x: 0, y: 2, w: 4, h: 2 },
  { i: 'kpi', t: 'kpi', x: 4, y: 2, w: 8, h: 2 },
  { i: 'distribution', t: 'distribution', x: 0, y: 4, w: 3, h: 8 },
  { i: 'radar', t: 'radar', x: 3, y: 4, w: 3, h: 8 },
  { i: 'trend', t: 'trend', x: 6, y: 4, w: 3, h: 8 },
  { i: 'ladder', t: 'ladder', x: 9, y: 4, w: 3, h: 8 },
  { i: 'concept-rank', t: 'concept-rank', x: 0, y: 12, w: 4, h: 9 },
  { i: 'index-minute', t: 'index-minute', x: 4, y: 12, w: 4, h: 9 },
  { i: 'industry-rank', t: 'industry-rank', x: 8, y: 12, w: 4, h: 9 },
  { i: 'monitor', t: 'monitor', x: 8, y: 21, w: 4, h: 13 },
  { i: 'gainers', t: 'gainers', x: 0, y: 21, w: 2, h: 13 },
  { i: 'losers', t: 'losers', x: 2, y: 21, w: 2, h: 13 },
  { i: 'turnover', t: 'turnover', x: 4, y: 21, w: 2, h: 13 },
  { i: 'activity', t: 'activity', x: 6, y: 21, w: 2, h: 13 },
]
