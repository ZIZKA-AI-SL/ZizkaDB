'use client'

import { useCallback, useEffect, useState } from 'react'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { getBehaviorChange, type BehaviorChange, type BehaviorWindow } from '@/lib/api'
import { getToken } from '@/lib/auth'

export const BEHAVIOR_WINDOWS: BehaviorWindow[] = ['24h', '7d', '30d', '90d']
const DEFAULT_WINDOW: BehaviorWindow = '7d'

function isWindow(v: string | null): v is BehaviorWindow {
  return v !== null && (BEHAVIOR_WINDOWS as string[]).includes(v)
}

/**
 * Behavior change for one agent: the selected period against the period of
 * the same length before it.
 *
 * Window and end live in the URL (`?window=7d&to=…`), so a result can be
 * shared and opened again with the same numbers. Without `to` the period
 * ends at the current whole hour (the server rounds down).
 */
export function useBehaviorChange(agentId: string | null) {
  const router = useRouter()
  const pathname = usePathname()
  const searchParams = useSearchParams()

  const requested = searchParams.get('window')
  const window: BehaviorWindow = isWindow(requested) ? requested : DEFAULT_WINDOW
  const to = searchParams.get('to') ?? undefined

  const [data, setData] = useState<BehaviorChange | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [nonce, setNonce] = useState(0)

  useEffect(() => {
    if (!agentId) {
      setData(null)
      setLoading(false)
      return
    }
    const token = getToken()
    if (!token) return
    let cancelled = false
    setLoading(true)
    setError(null)
    getBehaviorChange(token, agentId, window, to)
      .then((res) => {
        if (!cancelled) setData(res)
      })
      .catch((e: unknown) => {
        if (cancelled) return
        setData(null)
        setError(e instanceof Error ? e.message : 'Failed to load behavior change')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [agentId, window, to, nonce])

  const setParams = useCallback(
    (changes: Record<string, string | null>) => {
      const params = new URLSearchParams(searchParams.toString())
      for (const [k, v] of Object.entries(changes)) {
        if (v === null) params.delete(k)
        else params.set(k, v)
      }
      router.replace(`${pathname}?${params.toString()}`)
    },
    [pathname, router, searchParams],
  )

  /** Switch window; keeps a pinned end if there is one. */
  const setWindow = useCallback((w: BehaviorWindow) => setParams({ window: w }), [setParams])
  /** Back to "ends now" (the current whole hour). */
  const unpin = useCallback(() => setParams({ to: null }), [setParams])
  const reload = useCallback(() => setNonce((n) => n + 1), [])

  /** Link that always reopens exactly these two periods. */
  let permalink: string | null = null
  if (data && typeof globalThis.location !== 'undefined') {
    const params = new URLSearchParams(searchParams.toString())
    params.set('window', window)
    params.set('to', data.current.to)
    permalink = `${globalThis.location.origin}${pathname}?${params.toString()}`
  }

  return { data, loading, error, window, pinned: Boolean(to), setWindow, unpin, reload, permalink }
}
