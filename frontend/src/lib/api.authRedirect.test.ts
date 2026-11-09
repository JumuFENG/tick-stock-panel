import { describe, expect, it } from 'vitest'
import { ApiError, isAuthRedirectError } from './api'

describe('isAuthRedirectError', () => {
  it('treats 401 as an auth error', () => {
    expect(isAuthRedirectError(new ApiError('未登录或会话已过期', 401))).toBe(true)
  })

  it('treats 403 NOT_INITIALIZED as an auth error', () => {
    expect(isAuthRedirectError(new ApiError('面板尚未初始化访问密码', 403))).toBe(true)
    expect(isAuthRedirectError(new ApiError('NOT_INITIALIZED', 403))).toBe(true)
  })

  it('ignores business errors that merely mention 未登录', () => {
    expect(isAuthRedirectError(new ApiError('pyphon 交易系统未启动，请先登录券商', 503))).toBe(false)
  })
})
