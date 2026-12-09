import { describe, expect, it } from 'vitest'
import { emptyStickyEastmoney, nextStickyEastmoney } from './sticky'

describe('nextStickyEastmoney', () => {
  it('非 null 值覆盖', () => {
    const s = nextStickyEastmoney(emptyStickyEastmoney, '2026-11-19', -260e8, 1.37e12)
    expect(s).toEqual({ day: '2026-11-19', net: -260e8, pred: 1.37e12 })
  })

  it('同日请求失败返回 null 时沿用上次有效值, 不用 -- 覆盖', () => {
    const prev = { day: '2026-11-19', net: -260e8, pred: 1.37e12 }
    expect(nextStickyEastmoney(prev, '2026-11-19', null, null)).toEqual(prev)
    // 一个失败一个成功: 只沿用失败的字段
    expect(nextStickyEastmoney(prev, '2026-11-19', null, 1.4e12)).toEqual({
      day: '2026-11-19', net: -260e8, pred: 1.4e12,
    })
  })

  it('跨日清空, 不把昨天的数值带到今天', () => {
    const prev = { day: '2026-11-18', net: -260e8, pred: 1.37e12 }
    expect(nextStickyEastmoney(prev, '2026-11-19', null, null)).toEqual({
      day: '2026-11-19', net: null, pred: null,
    })
    // 跨日来了新值则正常落位
    expect(nextStickyEastmoney(prev, '2026-11-19', -100e8, 1.5e12)).toEqual({
      day: '2026-11-19', net: -100e8, pred: 1.5e12,
    })
  })

  it('as_of 为 null 时按 null 桶处理', () => {
    expect(nextStickyEastmoney(emptyStickyEastmoney, null, 5, 6)).toEqual({
      day: null, net: 5, pred: 6,
    })
  })
})
