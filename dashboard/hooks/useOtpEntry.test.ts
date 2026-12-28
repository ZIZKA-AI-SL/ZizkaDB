import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { cleanOtp, completesCode, useOtpEntry } from './useOtpEntry'

describe('cleanOtp and completesCode', () => {
  it('keeps six digits from typing, pasting and autofill', () => {
    expect(cleanOtp('123 456')).toBe('123456')
    expect(cleanOtp('1234567')).toBe('123456')
    expect(cleanOtp('ab12')).toBe('12')
  })

  it('completes only on the change that reaches six digits', () => {
    expect(completesCode('12345', '123456')).toBe(true)
    expect(completesCode('', '123456')).toBe(true) // paste
    expect(completesCode('123456', '123456')).toBe(false) // re-render, same code
    expect(completesCode('123456', '12345')).toBe(false)
  })
})

describe('useOtpEntry', () => {
  it('sends a refused code once, clears it, and sends the next one once', async () => {
    const verify = vi.fn().mockRejectedValue(new Error('Invalid OTP'))
    const { result } = renderHook(() => useOtpEntry(verify))

    await act(async () => { result.current.onChange('123456') })
    expect(verify).toHaveBeenCalledTimes(1)
    expect(result.current.code).toBe('')
    expect(result.current.busy).toBe(false)

    // Nothing else is sent while the person does nothing (the July loop).
    await act(async () => { await new Promise((r) => setTimeout(r, 50)) })
    expect(verify).toHaveBeenCalledTimes(1)

    await act(async () => { result.current.onChange('654321') })
    expect(verify).toHaveBeenCalledTimes(2)
    expect(verify).toHaveBeenLastCalledWith('654321')
  })

  it('sends one request at a time, whatever is clicked or typed meanwhile', async () => {
    let finish: () => void = () => {}
    const verify = vi.fn(() => new Promise<void>((r) => { finish = r }))
    const { result } = renderHook(() => useOtpEntry(verify))

    await act(async () => { result.current.onChange('123456') })
    expect(result.current.busy).toBe(true)
    await act(async () => {
      void result.current.submitNow()
      void result.current.submitNow()
    })
    expect(verify).toHaveBeenCalledTimes(1)
    await act(async () => { finish() })
    expect(result.current.busy).toBe(false)
    expect(result.current.code).toBe('123456') // accepted: kept while the page navigates
  })

  it('waits for six digits and does not send on its own while typing', async () => {
    const verify = vi.fn().mockResolvedValue(undefined)
    const { result } = renderHook(() => useOtpEntry(verify))
    await act(async () => { result.current.onChange('12345') })
    await act(async () => { await result.current.submitNow() })
    expect(verify).not.toHaveBeenCalled()
  })
})
