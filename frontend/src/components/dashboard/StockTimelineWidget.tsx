import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useQuery } from '@tanstack/react-query'
import * as echarts from 'echarts'
import type { ECharts, EChartsOption } from 'echarts'
import { Check, Copy, Plus, X } from 'lucide-react'
import { api } from '@/lib/api'
import { FULL_DAY_TIMES } from '@/lib/intraday-chart'
import { useChartTheme } from '@/lib/theme'
import { cn } from '@/lib/cn'
import type { WidgetCtx } from './registry'
import type { DashboardItem } from './layout'

const COLORS = [
  '#3B82F6', '#EF4444', '#10B981', '#F59E0B', '#8B5CF6',
  '#EC4899', '#14B8A6', '#F97316', '#6366F1', '#84CC16',
  '#06B6D4', '#E11D48',
]

/** 多股同图时按涨跌停幅度归一: 创业板/科创板 /2, 北交所 /3, 其余 /1。tooltip 显示真实值。 */
function chgScale(symbol: string): number {
  const [code, mkt] = symbol.split('.')
  if (mkt === 'BJ') return 3
  if (mkt === 'SZ' && (code.startsWith('300') || code.startsWith('301'))) return 2
  if (mkt === 'SH' && (code.startsWith('688') || code.startsWith('689'))) return 2
  return 1
}

function parseSymbols(p?: Record<string, string>): string[] {
  if (!p?.symbols) return []
  return p.symbols.split(',').map(s => s.trim().toUpperCase()).filter(Boolean)
}

function normalizeSymbolInput(raw: string): string | null {
  const s = raw.trim().replace(/^["'`\[\(]+|["'`\]\),;，；]+$/g, '').toUpperCase()
  if (/^[0-9]{6}\.(SH|SZ|BJ)$/.test(s)) return s
  if (/^[0-9]{6}$/.test(s)) {
    if (s.startsWith('6') || s.startsWith('9')) return `${s}.SH`
    if (s.startsWith('4') || s.startsWith('8')) return `${s}.BJ`
    return `${s}.SZ`
  }
  if (/^(SH|SZ|BJ)[0-9]{6}$/.test(s)) {
    const mkt = s.slice(0, 2)
    const code = s.slice(2)
    return `${code}.${mkt}`
  }
  return null
}

interface SearchResult { symbol: string; name: string; code: string; asset_type?: string }

export function StockTimelineWidget({ ctx, item, height }: { ctx: WidgetCtx; item: DashboardItem; height: number }) {
  const symbols = useMemo(() => parseSymbols(item.p), [item.p])
  const limitRange = item.p?.yAxis !== 'auto'
  const [input, setInput] = useState('')
  const [searchQ, setSearchQ] = useState('')
  const [openSearch, setOpenSearch] = useState(false)
  const [copied, setCopied] = useState(false)
  const [anchor, setAnchor] = useState<{ left: number; top: number; width: number } | null>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const searchWrapRef = useRef<HTMLDivElement>(null)
  const dropdownRef = useRef<HTMLDivElement>(null)

  useLayoutEffect(() => {
    if (!openSearch) return
    const place = () => {
      const r = inputRef.current?.getBoundingClientRect()
      if (!r) return
      setAnchor({ left: r.left, top: r.bottom + 4, width: r.width })
    }
    place()
    window.addEventListener('resize', place)
    window.addEventListener('scroll', place, true)
    return () => { window.removeEventListener('resize', place); window.removeEventListener('scroll', place, true) }
  }, [openSearch, searchQ])

  useEffect(() => {
    const t = window.setTimeout(() => setSearchQ(input.trim()), 250)
    return () => window.clearTimeout(t)
  }, [input])

  useEffect(() => {
    if (!openSearch) return
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node
      if (searchWrapRef.current?.contains(t) || dropdownRef.current?.contains(t)) return
      setOpenSearch(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [openSearch])

  const searchTokens = searchQ.split(/[\s,，;；]+/).filter(Boolean)
  const isMultiCodeInput = searchTokens.length > 1
  const search = useQuery({
    queryKey: ['instrument-search', searchQ],
    queryFn: () => api.instrumentSearch(searchQ, 8, 'stock,etf,index'),
    enabled: openSearch && searchQ.length >= 2 && searchQ.length <= 50 && !isMultiCodeInput,
    staleTime: 30_000,
  })

  const data = ctx.timelineCompare?.data ?? {}
  const loading = ctx.timelineCompareLoading ?? false

  const patchSymbols = (next: string[]) => {
    const nextP: Record<string, string> = { ...(item.p ?? {}) }
    if (next.length > 0) nextP.symbols = next.join(',')
    else delete nextP.symbols
    ctx.patchItem(item.i, { p: Object.keys(nextP).length > 0 ? nextP : undefined })
  }

  const toggleLimitRange = () => {
    const nextP: Record<string, string> = { ...(item.p ?? {}) }
    if (limitRange) nextP.yAxis = 'auto'
    else delete nextP.yAxis
    ctx.patchItem(item.i, { p: Object.keys(nextP).length > 0 ? nextP : undefined })
  }

  const addSymbols = (raw: string): boolean => {
    const tokens = raw.split(/[\s,，;；]+/).map(t => t.trim()).filter(Boolean)
    const seen = new Set(symbols)
    const next = [...symbols]
    for (const t of tokens) {
      const n = normalizeSymbolInput(t)
      if (!n || seen.has(n)) continue
      seen.add(n)
      next.push(n)
    }
    if (next.length === symbols.length) return false
    patchSymbols(next)
    setInput('')
    setSearchQ('')
    setOpenSearch(false)
    return true
  }

  const removeSymbol = (sym: string) => {
    patchSymbols(symbols.filter(s => s !== sym))
  }

  const copySymbols = async () => {
    await navigator.clipboard.writeText(JSON.stringify(symbols))
    setCopied(true)
    window.setTimeout(() => setCopied(false), 1500)
  }

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      e.preventDefault()
      if (addSymbols(input)) return
      const first = search.data?.results?.[0]
      if (first) addSymbols(first.symbol)
    } else if (e.key === 'Escape') {
      setOpenSearch(false)
    }
  }

  const chartHeight = Math.max(120, height - 52)

  return (
    <div className="flex h-full flex-col">
      <div className="mb-1 flex items-center gap-1.5">
        <span className="shrink-0 text-xs font-semibold text-foreground">分时叠加</span>
        <div ref={searchWrapRef} className="relative min-w-0 flex-1">
          <div className="flex items-center gap-1">
            <button
              type="button"
              onClick={toggleLimitRange}
              className={cn(
                'h-6 shrink-0 rounded px-1.5 text-[10px] ring-1 transition-colors',
                limitRange
                  ? 'bg-accent/15 text-accent ring-accent/30'
                  : 'bg-elevated text-secondary ring-border/40 hover:text-foreground',
              )}
              title={limitRange ? '纵轴：涨跌停范围（点击切换自动）' : '纵轴：自动（点击切换涨跌停范围）'}
            >
              {limitRange ? '限幅' : '自动'}
            </button>
            <input
              ref={inputRef}
              value={input}
              onChange={e => { setInput(e.target.value); setOpenSearch(true) }}
              onFocus={() => setOpenSearch(true)}
              onKeyDown={onInputKeyDown}
              placeholder="添加代码/名称，逗号或空格分隔"
              className="h-6 min-w-0 flex-1 rounded bg-base px-1.5 text-[11px] text-foreground ring-1 ring-border/40 placeholder:text-muted/50 focus:outline-none focus:ring-accent/40"
            />
            <button
              type="button"
              onClick={() => {
                if (addSymbols(input)) return
                if (search.data?.results?.[0]) addSymbols(search.data.results[0].symbol)
              }}
              className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded bg-accent/15 text-accent hover:bg-accent/25"
              title="添加"
            >
              <Plus className="h-3.5 w-3.5" />
            </button>
            <button
              type="button"
              onClick={() => { void copySymbols() }}
              disabled={symbols.length === 0}
              className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded bg-elevated text-secondary hover:text-foreground disabled:opacity-40"
              title={copied ? '已复制' : '复制股票代码JSON'}
            >
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
            </button>
          </div>
          {openSearch && searchQ.length >= 2 && (search.data?.results?.length ?? 0) > 0 && anchor && createPortal(
            <div
              ref={dropdownRef}
              style={{ left: anchor.left, top: anchor.top, width: Math.max(anchor.width, 180) }}
              className="fixed z-[9999] max-h-48 overflow-y-auto rounded-card border border-border bg-surface shadow-xl"
            >
              {search.data!.results.map((r: SearchResult) => {
                const exists = symbols.includes(r.symbol)
                return (
                  <button
                    key={r.symbol}
                    type="button"
                    disabled={exists}
                    onClick={() => addSymbols(r.symbol)}
                    className={cn(
                      'flex w-full items-center justify-between px-2 py-1.5 text-left text-[11px]',
                      exists ? 'text-muted/50' : 'text-secondary hover:bg-elevated hover:text-foreground',
                    )}
                  >
                    <span className="truncate">{r.name} <span className="font-mono text-muted">{r.code}</span></span>
                    {exists && <span className="text-[9px]">已添加</span>}
                  </button>
                )
              })}
            </div>,
            document.body,
          )}
        </div>
      </div>

      {symbols.length > 0 && (
        <div className="mb-1 flex flex-wrap gap-1">
          {symbols.map((sym, idx) => {
            const name = data[sym]?.name || sym.slice(0, 6)
            return (
              <span
                key={sym}
                className="inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[10px]"
                style={{ background: `${COLORS[idx % COLORS.length]}18`, color: COLORS[idx % COLORS.length] }}
              >
                <span className="max-w-[72px] truncate">{name}</span>
                <button type="button" onClick={() => removeSymbol(sym)} className="hover:opacity-70" title={`移除 ${name}`}>
                  <X className="h-2.5 w-2.5" />
                </button>
              </span>
            )
          })}
        </div>
      )}

      <div className="min-h-0 flex-1">
        {symbols.length === 0 ? (
          <div className="flex h-full items-center justify-center text-xs text-muted">添加股票后显示分时对比</div>
        ) : (
          <TimelineCompareChart
            symbols={symbols}
            data={data}
            height={chartHeight}
            loading={loading}
            limitRange={limitRange}
          />
        )}
      </div>
    </div>
  )
}

interface ChartProps {
  symbols: string[]
  data: Record<string, { points: Array<{ time: string; price: number; change?: number }>; prev_close?: number | null; name?: string | null; source: string }>
  height: number
  loading: boolean
  limitRange: boolean
}

function TimelineCompareChart({ symbols, data, height, loading, limitRange }: ChartProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<ECharts | null>(null)
  const roRef = useRef<ResizeObserver | null>(null)
  const ct = useChartTheme()

  useEffect(() => {
    const el = containerRef.current
    if (!el) return
    if (!chartRef.current) {
      chartRef.current = echarts.init(el, undefined, { renderer: 'canvas' })
      roRef.current = new ResizeObserver(() => chartRef.current?.resize())
      roRef.current.observe(el)
    }
    const chart = chartRef.current
    const hasData = symbols.some(s => (data[s]?.points?.length ?? 0) > 0)
    if (!hasData) {
      chart.clear()
      chart.setOption({
        graphic: { type: 'text', left: 'center', top: 'middle', style: { text: loading ? '加载中…' : '暂无分时数据', fill: ct.text, fontSize: 12 } },
      } as EChartsOption, true)
      return
    }

    const series = symbols.map((sym, idx) => {
      const item = data[sym]
      const points = item?.points ?? []
      const byTime = new Map(points.map(p => [p.time, p]))
      const prevClose = item?.prev_close
      const scale = chgScale(sym)
      const values = FULL_DAY_TIMES.map(t => {
        const p = byTime.get(t)
        if (!p) return null
        const chg = typeof p.change === 'number' ? p.change : (prevClose && prevClose > 0 ? (p.price - prevClose) / prevClose : null)
        if (chg == null) return null
        return +((chg * 100) / scale).toFixed(4)
      })
      const name = item?.name || sym.slice(0, 6)
      const color = COLORS[idx % COLORS.length]
      return {
        name,
        type: 'line' as const,
        data: values,
        symbol: 'none',
        smooth: false,
        connectNulls: true,
        lineStyle: { width: 1.2, color },
        itemStyle: { color },
        endLabel: { show: true, formatter: name, fontSize: 10, color },
        labelLayout: { moveOverlap: 'shiftY' as const },
        emphasis: { focus: 'series' as const },
      }
    })

    let yMin: number | undefined
    let yMax: number | undefined
    if (limitRange) {
      const allVals = series.flatMap(s => s.data.filter((v): v is number => v != null))
      const maxAbs = allVals.reduce((m, v) => Math.max(m, Math.abs(v)), 0)
      const bound = Math.max(10, maxAbs * 1.08)
      yMin = -bound
      yMax = bound
    }

    const HALF_HOUR_LINES = new Set([
      '10:00', '10:30', '11:00', '11:30', '13:30', '14:00', '14:30',
    ])

    const option: EChartsOption = {
      animation: false,
      backgroundColor: 'transparent',
      grid: { left: 4, right: 56, top: 8, bottom: 20, containLabel: true },
      tooltip: {
        trigger: 'axis',
        backgroundColor: ct.tooltipBg,
        borderColor: ct.tooltipBorder,
        borderWidth: 1,
        textStyle: { color: ct.tooltipText, fontSize: 11 },
        formatter: (params: any) => {
          const list = Array.isArray(params) ? params : [params]
          const idx = list[0]?.dataIndex ?? 0
          const time = FULL_DAY_TIMES[idx] ?? ''
          let html = `<div style="font-family:monospace;font-size:11px"><div style="color:${ct.text};margin-bottom:2px">${time}</div>`
          for (const p of list) {
            if (p.value == null) continue
            const sym = symbols[p.seriesIndex]
            const item = data[sym]
            const point = item?.points?.find(pt => pt.time === time)
            const price = point?.price
            const prevClose = item?.prev_close
            const realChg = typeof point?.change === 'number'
              ? point.change
              : (prevClose && prevClose > 0 && typeof price === 'number' ? (price - prevClose) / prevClose : null)
            const realPct = realChg == null ? Number(p.value) : realChg * 100
            const sign = realPct > 0 ? '+' : ''
            const priceTxt = typeof price === 'number' ? ` ${price.toFixed(2)}` : ''
            html += `<div><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${p.color};margin-right:4px"></span>${p.seriesName}${priceTxt} <span style="color:${realPct >= 0 ? '#C74040' : '#2D9B65'}">${sign}${realPct.toFixed(2)}%</span></div>`
          }
          html += '</div>'
          return html
        },
      },
      xAxis: {
        type: 'category',
        data: FULL_DAY_TIMES,
        boundaryGap: false,
        axisLine: { lineStyle: { color: ct.grid } },
        axisTick: { show: false },
        axisLabel: {
          color: ct.text, fontSize: 10,
          interval: (_i: number, v: string) => ['09:30', '10:30', '11:30', '14:00', '15:00'].includes(v),
          formatter: (v: string) => v === '11:30' ? '11:30/13:00' : v,
        },
        splitLine: {
          show: true,
          interval: (_idx: number, value: string) => HALF_HOUR_LINES.has(value),
          lineStyle: { color: ct.grid, type: 'dashed' },
        },
      },
      yAxis: {
        type: 'value',
        min: yMin,
        max: yMax,
        axisLabel: {
          color: ct.text, fontSize: 10,
          formatter: (v: number) => `${v > 0 ? '+' : ''}${v.toFixed(2)}%`,
        },
        splitLine: { lineStyle: { color: ct.grid, type: 'dashed' } },
        axisPointer: { label: { formatter: (p: any) => `${Number(p.value) > 0 ? '+' : ''}${Number(p.value).toFixed(2)}%` } },
      },
      axisPointer: { link: [{ xAxisIndex: 'all' }] },
      series,
    }
    chart.setOption(option, true)
  }, [symbols, data, height, loading, ct, limitRange])

  useEffect(() => {
    return () => { roRef.current?.disconnect(); chartRef.current?.dispose(); chartRef.current = null }
  }, [])

  return <div ref={containerRef} style={{ height }} className="w-full" />
}
