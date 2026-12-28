'use client'

import { useCallback, useRef, useState } from 'react'
import { OTP_LENGTH } from '@/lib/constants'

/** Digits only, at most OTP_LENGTH of them (typing, pasting "123 456", autofill). */
export function cleanOtp(raw: string): string {
  return raw.replace(/\D/g, '').slice(0, OTP_LENGTH)
}

/**
 * True when this change is the one that completes the code: the box goes from
 * fewer than OTP_LENGTH digits to exactly OTP_LENGTH. Only a change made by the
 * person (a keystroke, a paste, autofill) can do that, never a re-render, so a
 * code is submitted on its own at most once per time it is entered.
 */
export function completesCode(previous: string, next: string): boolean {
  return previous.length < OTP_LENGTH && next.length === OTP_LENGTH
}

/**
 * The one-time-code box of the login and signup pages (components/auth/OtpForm.tsx).
 *
 * Before (July to December 2026) a useEffect submitted whenever the box held
 * six digits and nothing was in flight. After a rejection nothing was in
 * flight again and the same six digits were still there, so the code was sent
 * again at once, in a loop that ran into the rate limit and left the button on
 * "Signing you in…" without an error. Here nothing submits from rendering:
 *
 * - typing or pasting the sixth digit submits once (``onChange``);
 * - the Sign in button submits by hand (``submitNow``);
 * - only one request is in flight at a time;
 * - a rejected code is cleared from the box, with the error shown, so the
 *   next attempt is a code the person typed again or a new one.
 *
 * ``verify`` resolves when signed in (the page navigates away) and throws
 * when the code was refused; its error is shown by the page.
 */
export function useOtpEntry(verify: (code: string) => Promise<void>) {
  const [code, setCodeState] = useState('')
  const [busy, setBusy] = useState(false)
  // The box's current value, read in event handlers without waiting for a render.
  const current = useRef('')
  const inFlight = useRef(false)

  const setCode = useCallback((value: string) => {
    current.current = value
    setCodeState(value)
  }, [])

  const submit = useCallback(async (value: string) => {
    if (inFlight.current || value.length !== OTP_LENGTH) return
    inFlight.current = true
    setBusy(true)
    try {
      await verify(value)
    } catch {
      setCode('')
    } finally {
      inFlight.current = false
      setBusy(false)
    }
  }, [verify, setCode])

  const onChange = useCallback((raw: string) => {
    const next = cleanOtp(raw)
    const completes = completesCode(current.current, next)
    setCode(next)
    if (completes) void submit(next)
  }, [submit, setCode])

  const submitNow = useCallback(() => submit(current.current), [submit])
  const reset = useCallback(() => setCode(''), [setCode])

  return { code, busy, onChange, submitNow, reset }
}
