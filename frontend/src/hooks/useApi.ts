/**
 * hooks/useApi.ts
 * ---------------
 * Lightweight data-fetching & polling hooks.
 * - Polls at the given interval; pauses when document.hidden is true.
 * - Each hook returns { data, loading, error, refresh }.
 * - Keeps the last known good data while a re-fetch is in-flight.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  type AdminAnalytics,
  type CategorySummary,
  type HealthStatus,
  type Notice,
  type NoticeListResponse,
  fetchAdminNotices,
  fetchAdminQueue,
  fetchAnalytics,
  fetchCategoriesSummary,
  fetchHealth,
  fetchNotice,
  fetchNotices,
  markAllRead,
  markRead,
  searchNotices,
  toggleBookmark,
} from '../api/client'

// ── Generic polling hook ───────────────────────────────────────────────────
function usePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  deps: any[],
): { data: T | undefined; loading: boolean; error: string | null; refresh: () => void } {
  const [data,    setData]    = useState<T | undefined>(undefined)
  const [loading, setLoading] = useState(true)
  const [error,   setError]   = useState<string | null>(null)
  const timerRef   = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const run = useCallback(async () => {
    if (document.hidden) return
    try {
      const result = await fetcher()
      if (mountedRef.current) { setData(result); setError(null) }
    } catch (e) {
      if (mountedRef.current) setError(e instanceof Error ? e.message : String(e))
    } finally {
      if (mountedRef.current) setLoading(false)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  useEffect(() => {
    mountedRef.current = true
    setLoading(true)
    run()

    if (intervalMs > 0) {
      const schedule = () => {
        timerRef.current = setTimeout(async () => {
          await run()
          if (mountedRef.current) schedule()
        }, intervalMs)
      }
      schedule()
      const onVisible = () => { if (!document.hidden) run() }
      document.addEventListener('visibilitychange', onVisible)
      return () => {
        mountedRef.current = false
        if (timerRef.current) clearTimeout(timerRef.current)
        document.removeEventListener('visibilitychange', onVisible)
      }
    }
    return () => { mountedRef.current = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [run, intervalMs])

  return { data, loading, error, refresh: run }
}

// ── Exported hooks ─────────────────────────────────────────────────────────
export function useHealth(intervalMs = 30_000) {
  return usePoll<HealthStatus>(() => fetchHealth(), intervalMs, [])
}

export function useCategoriesSummary(userId: string, intervalMs = 15_000) {
  return usePoll<CategorySummary[]>(() => fetchCategoriesSummary(userId), intervalMs, [userId])
}

export function useNotices(
  params: Parameters<typeof fetchNotices>[0],
  intervalMs = 15_000,
) {
  const key = JSON.stringify(params)
  return usePoll<NoticeListResponse>(() => fetchNotices(params), intervalMs, [key])
}

export function useSearch(q: string, userId?: string, limit = 50) {
  return usePoll<NoticeListResponse>(
    () => q.trim()
      ? searchNotices(q.trim(), userId, limit)
      : Promise.resolve({ total: 0, limit, offset: 0, notices: [] }),
    0,
    [q, userId, limit],
  )
}

export function useNoticeDetail(noticeId: number | undefined, userId?: string) {
  return usePoll<Notice>(
    () => noticeId !== undefined
      ? fetchNotice(noticeId, userId)
      : Promise.reject(new Error('no id')),
    0,
    [noticeId, userId],
  )
}

export function useAdminQueue(intervalMs = 20_000, token?: string) {
  return usePoll<NoticeListResponse>(
    () => fetchAdminQueue(100, 0, token),
    intervalMs,
    [token],
  )
}

export function useAdminArchive(intervalMs = 0, token?: string) {
  return usePoll<NoticeListResponse>(
    () => fetchAdminNotices('REJECTED,ARCHIVED', 200, 0, token),
    intervalMs,
    [token],
  )
}

export function useAnalytics(token?: string) {
  return usePoll<AdminAnalytics>(() => fetchAnalytics(token), 0, [token])
}

// ── Optimistic read / bookmark mutations ──────────────────────────────────
export function useReadBookmarkState(userId: string) {
  const [reads, setReads] = useState<Record<number, boolean>>({})
  const [bms,   setBms]   = useState<Record<number, boolean>>({})

  const setRead = useCallback(async (noticeId: number, isRead: boolean) => {
    setReads(prev => ({ ...prev, [noticeId]: isRead }))
    try {
      await markRead(noticeId, userId, isRead)
    } catch {
      setReads(prev => ({ ...prev, [noticeId]: !isRead }))
    }
  }, [userId])

  const toggleBm = useCallback(async (noticeId: number, currentState: boolean) => {
    const next = !currentState
    setBms(prev => ({ ...prev, [noticeId]: next }))
    try {
      const result = await toggleBookmark(noticeId, userId)
      setBms(prev => ({ ...prev, [noticeId]: result.is_bookmarked }))
    } catch {
      setBms(prev => ({ ...prev, [noticeId]: currentState }))
    }
  }, [userId])

  const bulkRead = useCallback(async (category?: string): Promise<void> => {
    await markAllRead(userId, category)
  }, [userId])

  return { reads, bms, setRead, toggleBm, bulkRead }
}
