// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import type { WideBaseOverview } from '@/lib/api'
import { kpiView } from './Page'

function ov(o: {
  today: string
  trading: boolean
  current: { date: string | null; value: number | null }
  previous?: { date: string | null; value: number | null }
  estimate?: { status: string; value: number | null; confidence: string | null; as_of: string }
}): WideBaseOverview {
  return {
    today: o.today,
    session: { state: o.trading ? 'closed' : 'holiday', is_trading_day: o.trading },
    kpi: {
      current: { ...o.current, covered: o.current.value == null ? 0 : 1, total: 1 },
      previous: o.previous ?? { date: null, value: null, covered: 0, total: 1 },
    },
    estimate: o.estimate ?? { status: 'not_implemented', value: null, confidence: null, as_of: '' },
  } as unknown as WideBaseOverview
}

const est = { status: 'ok', value: 566e8, confidence: 'medium', as_of: '2026-11-20T14:00:00+08:00' }

describe('wide-base KPI 卡片', () => {
  it('交易日当日已算出 → 估算卡无值, 最新交易日卡显示当日值', () => {
    const v = kpiView(ov({
      today: '2026-11-20', trading: true,
      current: { date: '2026-11-20', value: 677e8 },
      previous: { date: '2026-11-19', value: 487e8 },
      estimate: est,
    }))
    expect(v.showEstimate).toBe(false) // 估算卡隐藏
    expect(v.latestValue).toBe(677e8)
    expect(v.latestDate).toBe('2026-11-20')
  })

  it('交易日当日未算出 → 估算卡显示估算值, 最新交易日卡显示上一交易日值', () => {
    const v = kpiView(ov({
      today: '2026-11-20', trading: true,
      current: { date: '2026-11-20', value: null },
      previous: { date: '2026-11-19', value: 487e8 },
      estimate: est,
    }))
    expect(v.showEstimate).toBe(true)
    expect(v.estimateValue).toBe(566e8)
    expect(v.estimateSub).toContain('二级估算')
    expect(v.latestValue).toBe(487e8)
    expect(v.latestDate).toBe('2026-11-19')
  })

  it('交易日未达门槛 → 估算卡仍显示, 金额为「—」并说明原因', () => {
    const v = kpiView(ov({
      today: '2026-11-20', trading: true,
      current: { date: '2026-11-20', value: null },
      previous: { date: '2026-11-19', value: 487e8 },
      estimate: { status: 'normal', value: null, confidence: null, as_of: '2026-11-20T14:00:00+08:00' },
    }))
    expect(v.showEstimate).toBe(true)
    expect(v.estimateValue).toBeNull()
    expect(v.estimateSub).toBe('正常波动')
  })

  it('非交易日 → 估算卡隐藏, 最新交易日卡显示最后交易日值', () => {
    const v = kpiView(ov({
      today: '2026-11-21', trading: false,
      current: { date: '2026-11-20', value: 677e8 },
      previous: { date: '2026-11-19', value: 487e8 },
      estimate: est,
    }))
    expect(v.showEstimate).toBe(false)
    expect(v.latestValue).toBe(677e8)
    expect(v.latestDate).toBe('2026-11-20')
  })

  it('末日份额待更新 → 最新交易日卡回退到上一个已算出日', () => {
    const v = kpiView(ov({
      today: '2026-11-21', trading: false,
      current: { date: '2026-11-20', value: null },
      previous: { date: '2026-11-19', value: 487e8 },
    }))
    expect(v.latestValue).toBe(487e8)
    expect(v.latestDate).toBe('2026-11-19')
  })
})
