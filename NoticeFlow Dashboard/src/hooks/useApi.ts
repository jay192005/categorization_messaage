/**
 * src/hooks/useApi.ts
 * -------------------
 * Lightweight data-fetching hooks with automatic polling.
 * - Polling pauses when document.hidden is true (tab not visible).
 * - Returns { data, loading, error, refresh } for every hook.
 * - Keeps the last known good data while a refresh is in-flight.
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import {
  AdminAnalytics,
  CategorySummary,
  HealthStatus,
  Notice,
  NoticeListResponse,
  NoticesParams,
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
  USER_ID,
} from '../api/client'

// ── Generic polling hook ───────────────────────────────────────────────────
function usePoll<T>(
  fetcher: () => Promise<T>,
  intervalMs: number,
  deps: unknown[],
): { data: T | undefined; loading: boolean; error: string | null; refresh: () => void } {
  const [data,    setData]    = useState<T | undefined>(undefined)
  const [loading, setLoading] = useState(true)
  const [error,   setError]   = useState<string | null>(null)
  const timerRef  = useRef<ReturnType<typeof setTimeout> | null>(null)
  const mountedRef = useRef(true)

  const run = useCallback(async () => {
    if (document.hidden) return   // skip while tab is backgrounded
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

      // Resume polling when tab becomes visible again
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

export function useNotices(params: NoticesParams, intervalMs = 15_000) {
  const key = JSON.stringify(params)
  return usePoll<NoticeListResponse>(() => fetchNotices(params), intervalMs, [key])
}

export function useSearch(q: string, userId?: string, limit = 50) {
  // No auto-poll — triggered only when q changes
  return usePoll<NoticeListResponse>(
    () => q.trim() ? searchNotices(q.trim(), userId, limit) : Promise.resolve({ total: 0, limit, offset: 0, notices: [] }),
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

export function useAdminQueue(intervalMs = 20_000) {
  return usePoll<NoticeListResponse>(() => fetchAdminQueue(100, 0), intervalMs, [])
}

export function useAdminArchive() {
  return usePoll<NoticeListResponse>(() => fetchAdminNotices('REJECTED,ARCHIVED', 200, 0), 0, [])
}

export function useAnalytics() {
  return usePoll<AdminAnalytics>(() => fetchAnalytics(), 0, [])
}

// ── Optimistic read / bookmark mutations ──────────────────────────────────
export function useReadBookmarkState(userId: string) {
  const [reads,     setReads]     = useState<Record<number, boolean>>({})
  const [bookmarks, setBookmarks] = useState<Record<number, boolean>>({})

  const setRead = useCallback(async (noticeId: number, isRead: boolean) => {
    setReads(prev => ({ ...prev, [noticeId]: isRead }))
    try {
      await markRead(noticeId, userId, isRead)
    } catch {
      // Revert on error
      setReads(prev => ({ ...prev, [noticeId]: !isRead }))
    }
  }, [userId])

  const toggleBm = useCallback(async (noticeId: number, currentState: boolean) => {
    const next = !currentState
    setBookmarks(prev => ({ ...prev, [noticeId]: next }))
    try {
      const result = await toggleBookmark(noticeId, userId)
      setBookmarks(prev => ({ ...prev, [noticeId]: result.is_bookmarked }))
    } catch {
      setBookmarks(prev => ({ ...prev, [noticeId]: currentState }))
    }
  }, [userId])

  const bulkMarkRead = useCallback(async (category?: string): Promise<void> => {
    await markAllRead(userId, category)
  }, [userId])

  return { reads, bookmarks, setRead, toggleBm, bulkMarkRead }
}

export { USER_ID }
