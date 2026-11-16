// @vitest-environment jsdom
import { describe, expect, it } from 'vitest'
import { tierBaseName, tierStyle } from '@/lib/capability-labels'

describe('capability-labels 档位空值', () => {
  // 回归: 能力表里 tf_tier=null (TickFlow 结构性不提供, 如分时) 曾让设置页整页白屏
  it('tf_tier=null 不抛错, 回落基础档位样式', () => {
    expect(tierBaseName(null)).toBe('')
    expect(tierBaseName(undefined)).toBe('')
    expect(tierStyle(null).tagBg).toBeTruthy()
  })
})
