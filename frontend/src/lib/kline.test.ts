import { afterEach, expect, it, vi } from 'vitest'
import { minuteRefetchInterval } from './kline'

const query = (data: any) => ({ state: { data } })
const closeBar = { datetime: '2026-11-17 15:00:00' }

/** 北京时间该时刻: 08:00Z = 16:00, 06:50Z = 14:50 (同一北京日期)。 */
function at(iso: string) {
  vi.useFakeTimers()
  vi.setSystemTime(new Date(iso))
}

afterEach(() => vi.useRealTimers())

it('stops after the close bar when rows arrive in rows', () => {
  at('2026-11-17T08:00:00Z')
  expect(minuteRefetchInterval(60_000)(query({ date: '2026-11-17', rows: [closeBar] }))).toBe(false)
})

it('stops after the close bar when rows arrive in data[symbol]', () => {
  at('2026-11-17T08:00:00Z')
  expect(minuteRefetchInterval(60_000)(query({ date: '2026-11-17', data: { '600519.SH': [closeBar] } }))).toBe(false)
})

it('keeps polling before 15:30 even after the close bar', () => {
  at('2026-11-17T06:50:00Z')
  expect(minuteRefetchInterval(60_000)(query({ date: '2026-11-17', rows: [closeBar] }))).toBe(60_000)
})
