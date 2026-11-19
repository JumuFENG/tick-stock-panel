// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import { EChartsIntraday } from './EChartsIntraday'
import { EChartsMultiDayIntraday } from './EChartsMultiDayIntraday'

const chart = vi.hoisted(() => ({
  handlers: {} as Record<string, (event?: any) => void>,
  on: vi.fn(), off: vi.fn(), setOption: vi.fn(), clear: vi.fn(), resize: vi.fn(), dispose: vi.fn(),
  getZr: () => ({ on: vi.fn(), off: vi.fn() }),
}))
vi.mock('echarts', () => ({ init: () => chart }))
vi.mock('@/lib/theme', () => ({ useChartTheme: () => ({}) }))
const rows = [
  { datetime: '2026-09-09 09:30:00', open: 119.77, high: 119.77, low: 119, close: 119.1, volume: 100, amount: 1191000 },
  { datetime: '2026-09-09 11:20:00', open: 118.25, high: 118.28, low: 118.24, close: 118.25, volume: 55, amount: 650375 },
]
const daily = { date: '2026-09-09', open: 119.77, high: 119.77, low: 118.16, close: 118.25 }
const etfRows = [
  { datetime: '2026-11-05 09:30:00', open: 0.751, high: 0.755, low: 0.747, close: 0.752, volume: 100, amount: 7520 },
  { datetime: '2026-11-05 15:00:00', open: 0.825, high: 0.827, low: 0.824, close: 0.827, volume: 100, amount: 8270 },
]
let cleanup = async () => {}
afterEach(async () => { await cleanup(); vi.unstubAllGlobals() })

it('ETF 单日分时读数、轴及涨跌停兜底保留千分位', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(<EChartsIntraday assetType="etf" data={etfRows} prevClose={0.752} />))
  expect(host.textContent).toContain('0.827')
  const axis = lastYAxis()
  expect(axis.axisLabel.formatter(0.827)).toBe('0.827')
  expect(axis.axisPointer.label.formatter({ value: 0.827 })).toBe('0.827')
  expect(axis.max).toBeCloseTo(0.827, 6)
})

it('ETF 多日分时读数和轴保持三位', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(<EChartsMultiDayIntraday assetType="etf" sessions={[
    { date: '2026-11-05', prev_close: 0.752, rows: etfRows },
  ]} />))
  expect(host.textContent).toContain('0.827')
  expect(lastYAxis().axisLabel.formatter(0.827)).toBe('0.827')
})

it('shows daily OHLC by default, labels hovered minute, restores on exit and date switch', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  chart.on.mockImplementation((name, callback) => { chart.handlers[name] = callback })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  const render = async (date = daily.date) => {
    await act(async () => root.render(<EChartsIntraday data={rows.map(row => ({ ...row, datetime: row.datetime.replace(daily.date, date) }))}
      date={date} dailySummary={{ ...daily, date }} />))
  }
  await render()
  expect(host.textContent).toContain('日K')
  expect(host.textContent).toContain('118.16')
  await act(async () => chart.handlers.updateAxisPointer({ axesInfo: [{ axisDim: 'x', value: 110 }] }))
  expect(host.textContent).toContain('11:20')
  expect(host.textContent).toContain('118.28')
  await act(async () => chart.handlers.globalout())
  expect(host.textContent).toContain('118.16')
  expect(host.textContent).not.toContain('11:20')
  await act(async () => chart.handlers.updateAxisPointer({ axesInfo: [{ axisDim: 'x', value: 110 }] }))
  await render('2026-09-10')
  expect(host.textContent).toContain('118.16')
  expect(host.textContent).not.toContain('11:20')
})


it('分时行缺成交量时 hover 显示 — 而不是崩溃', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  chart.on.mockImplementation((name, callback) => { chart.handlers[name] = callback })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(<EChartsIntraday data={[{ ...rows[0], volume: null as unknown as number }]} />))
  await act(async () => chart.handlers.updateAxisPointer({ axesInfo: [{ axisDim: 'x', value: 0 }] }))
  expect(host.textContent).toContain('09:30')
  expect(host.textContent).toContain('量—')
})
it('aggregates available minutes without inventing a missing opening price', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(<EChartsIntraday data={rows.map(row => ({ ...row, open: null }))} date={daily.date} />))
  expect(host.textContent).toContain('分时汇总')
  expect(host.textContent).toContain('119.77')
  expect(host.textContent).toContain('—')
  expect(host.textContent).toContain('155')
})

// ================================================================
// y 轴范围: 无涨跌幅新股不被钳制到 ±10% 涨跌停带内 (C沈鼓场景)
// ================================================================
const wideRows = (day: string) => [
  { datetime: `${day} 09:30:00`, open: 15, high: 15, low: 15, close: 15, volume: 100, amount: 150000 },
  { datetime: `${day} 11:20:00`, open: 57.7, high: 57.8, low: 57.7, close: 57.77, volume: 55, amount: 318000 },
]

function lastYAxis(): any {
  const call = chart.setOption.mock.calls.at(-1)
  return call?.[0]?.yAxis?.[0]
}

it('single and multi-day index charts ignore stock VWAP and limit metadata when switching assets', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  const indexRows = [{ datetime: '2026-11-06 09:30:00', open: 5059.65, high: 5160.75, low: 5059.65,
    close: 5128.90, volume: 567329187, amount: 906563120224 }]
  for (const multi of [false, true]) {
    const render = async (assetType: 'stock' | 'index') => act(async () => root.render(multi
      ? <EChartsMultiDayIntraday assetType={assetType} sessions={[{ date: '2026-11-06', prev_close: 5211.79, rows: indexRows }]} />
      : <EChartsIntraday assetType={assetType} data={indexRows} date="2026-11-06" prevClose={5211.79}
        priceLimit={{ rate: 0.1, limit_up: 5732.97, limit_down: 4690.61, source: 'rule' }} />))
    await render('stock')
    await render('index')
    expect(host.textContent).not.toContain('15.98')
    expect(host.textContent).not.toContain('均价')
    expect(host.textContent).not.toContain('涨跌停')
    const option = chart.setOption.mock.calls.at(-1)![0]
    expect(option.series.some((series: any) => series.name?.includes('均价'))).toBe(false)
    if (multi) {
      expect(option.yAxis[0].min).toBeGreaterThan(5050)
      expect(option.yAxis[0].max).toBeLessThan(5170)
    } else {
      // 指数 Y 轴不按昨收对称展开: 框住 min(low, 昨收) .. max(high, 昨收) 再上下各加跨度 0.5%
      const pad = (5211.79 - 5059.65) * 0.005
      expect(option.yAxis[0].min).toBeCloseTo(5059.65 - pad)
      expect(option.yAxis[0].max).toBeCloseTo(5211.79 + pad)
    }
    if (!multi) expect(option.series[0].markLine.data.map((line: any) => line.yAxis)).toEqual([5211.79])
  }
})

it('index with provider avg_price draws the average line; without it stays hidden', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  const base = { datetime: '2026-11-13 09:31:00', open: 3659.712, high: 3659.712, low: 3659.712,
    close: 3659.712, volume: 211376, amount: 77381783068 }
  await act(async () => root.render(
    <EChartsIntraday assetType="index" data={[base]} date="2026-11-13" prevClose={3660.0} />))
  expect(host.textContent).not.toContain('均价')
  expect(chart.setOption.mock.calls.at(-1)![0].series.some((s: any) => s.name?.includes('均价'))).toBe(false)

  await act(async () => root.render(
    <EChartsIntraday assetType="index" data={[{ ...base, avg_price: 3660.85 }]} date="2026-11-13" prevClose={3660.0} />))
  // 均价来自 provider, 不是 7.7e10/2.1e5 的伪值
  expect(host.textContent).toContain('3660.85')
  const option = chart.setOption.mock.calls.at(-1)![0]
  expect(option.series.some((s: any) => s.name?.includes('均价'))).toBe(true)
  // 均价高于昨收时, 指数 Y 轴上界须覆盖 avg_high + 跨度 0.5% padding
  expect(option.yAxis[0].max).toBeCloseTo(3660.85 + (3660.85 - 3659.712) * 0.005)
})

it('no_limit day: adaptive y-axis covers data far beyond the ±10% band', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(
    <EChartsIntraday
      data={wideRows('2026-09-18')}
      date="2026-09-18"
      prevClose={20.8}
      priceLimit={{ rate: 0.1, limit_up: null, limit_down: null, no_limit: true, source: 'rule' }}
    />,
  ))
  const axis = lastYAxis()
  // 旧钳制行为会把 y 轴夹到 18.72~22.88, 曲线全部出界; 现在必须覆盖 15~57.77
  expect(axis.min).toBeLessThanOrEqual(15)
  expect(axis.max).toBeGreaterThanOrEqual(57.77)
})

it('regular stock: adaptive centers yesterday close and limit mode retains the full limit band', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(
    <EChartsIntraday
      data={[
        { datetime: '2026-09-18 09:30:00', open: 20, high: 20, low: 20, close: 20, volume: 100, amount: 200000 },
        { datetime: '2026-09-18 15:00:00', open: 22, high: 22, low: 22, close: 22, volume: 55, amount: 121000 },
      ]}
      date="2026-09-18"
      prevClose={20}
      priceLimit={{ rate: 0.1, limit_up: 22, limit_down: 18, no_limit: false, source: 'rule' }}
    />,
  ))
  const axis = lastYAxis()
  expect(axis.min).toBeCloseTo(18, 6)
  expect(axis.max).toBeCloseTo(22, 6)
  await act(async () => [...host.querySelectorAll('button')].find(button => button.textContent === '涨跌停')!.click())
  expect(lastYAxis().min).toBeCloseTo(18, 6)
  expect(lastYAxis().max).toBeCloseTo(22, 6)
})

it('listing day without prevClose anchors y-axis with scale, not zero', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(
    <EChartsIntraday data={wideRows('2026-09-17')} date="2026-09-17" />,
  ))
  const axis = lastYAxis()
  expect(axis.min).toBeGreaterThan(0)
  expect(axis.min).toBeLessThan(15)
  expect(axis.max).toBeGreaterThan(57.8)
  expect(axis.scale).toBe(true)
})

it('fitWidth: 网格左右撑满且两侧刻度画进图内', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(
    <EChartsIntraday data={rows} assetType="index" prevClose={120} fitWidth />,
  ))
  const option = chart.setOption.mock.calls.at(-1)![0] as any
  expect(option.grid.map((g: any) => [g.left, g.right])).toEqual([[0, 0], [0, 0]])
  const [leftAxis, , rightAxis] = option.yAxis
  expect(leftAxis.axisLabel.inside).toBe(true)
  expect(leftAxis.axisLabel.align).toBe('left')
  expect(rightAxis.axisLabel.inside).toBe(true)
  expect(rightAxis.axisLabel.align).toBe('right')
})

it('横轴竖向网格线每半小时一条', async () => {
  Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true })
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} })
  const host = document.createElement('div')
  const root = createRoot(host)
  cleanup = async () => { await act(async () => root.unmount()) }
  await act(async () => root.render(<EChartsIntraday data={rows} assetType="index" prevClose={120} />))
  const option = chart.setOption.mock.calls.at(-1)![0] as any
  const interval = option.xAxis[0].splitLine.interval
  expect(interval(30, '10:00')).toBe(true)
  expect(interval(31, '10:01')).toBe(false)
  expect(interval(121, '13:00')).toBe(false)
})
