/**
 * 东财字段的展示层粘性缓存。
 *
 * 东财是单后台线程轮询, 进程重启或取数失败会让后端字段短暂为 null;
 * 此时不该把已经显示过的读数打回 '--'。同一交易日内沿用上次有效值,
 * 跨日(as_of 变化)才清空, 避免把昨天的数值带到今天。
 */
export interface StickyEastmoneyState {
  day: string | null
  net: number | null
  pred: number | null
}

export const emptyStickyEastmoney: StickyEastmoneyState = { day: null, net: null, pred: null }

/** 用本轮值更新粘性状态: 非 null 覆盖, null 沿用同日旧值, 跨日重置。 */
export function nextStickyEastmoney(
  prev: StickyEastmoneyState,
  day: string | null,
  net: number | null | undefined,
  pred: number | null | undefined,
): StickyEastmoneyState {
  const sameDay = prev.day === day
  return {
    day,
    net: net ?? (sameDay ? prev.net : null),
    pred: pred ?? (sameDay ? prev.pred : null),
  }
}
