/**
 * src/api/client.ts
 * -----------------
 * Typed API client for all FastAPI /api endpoints.
 *
 * Base URL: VITE_API_BASE_URL env var, defaulting to '' so requests go to
 * relative /api/... paths — works behind Vite dev proxy locally and
 * behind Nginx reverse proxy in production.
 *
 * Admin auth: X-Admin-Key header is attached to all /api/admin/* calls.
 * The key is read from VITE_ADMIN_KEY (build-time) or from sessionStorage
 * key "adminKey" (set at runtime when the user switches to Admin View).
 *
 * User identity: a stable user_id is persisted in localStorage so
 * read/unseen badges and bookmarks survive page reloads.
 */

// ── Stable user ID ─────────────────────────────────────────────────────────
function getOrCreateUserId(): string {
  const KEY = 'nf_user_id'
  let id = localStorage.getItem(KEY)
  if (!id) {
    id = `user_${Math.random().toString(36).slice(2, 10)}_${Date.now()}`
    localStorage.setItem(KEY, id)
  }
  return id
}
export const USER_ID = getOrCreateUserId()

// ── Admin key ──────────────────────────────────────────────────────────────
function getAdminKey(): string {
  return (
    sessionStorage.getItem('adminKey') ||
    (import.meta.env.VITE_ADMIN_KEY as string | undefined) ||
    ''
  )
}

export function setAdminKey(key: string): void {
  sessionStorage.setItem('adminKey', key)
}

// ── Base URL ───────────────────────────────────────────────────────────────
const BASE = ((import.meta.env.VITE_API_BASE_URL as string | undefined) ?? '').replace(/\/$/, '')

// ── Low-level fetch wrapper ────────────────────────────────────────────────
async function apiFetch<T>(
  method: string,
  path: string,
  body?: unknown,
  extraHeaders?: Record<string, string>,
): Promise<T> {
  const headers: Record<string, string> = {
    ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}),
    ...(extraHeaders ?? {}),
  }

  // Attach admin key on /api/admin/* requests
  if (path.includes('/api/admin/') && !headers['X-Admin-Key']) {
    const key = getAdminKey()
    if (key) headers['X-Admin-Key'] = key
  }

  const res = await fetch(`${BASE}${path}`, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })

  if (!res.ok) {
    let detail = res.statusText
    try {
      const json = await res.json()
      detail = json?.detail ?? JSON.stringify(json)
    } catch {
      detail = await res.text().catch(() => res.statusText)
    }
    throw new Error(`${res.status} ${detail}`)
  }

  return res.json() as Promise<T>
}

const get  = <T>(path: string, h?: Record<string, string>) => apiFetch<T>('GET',   path, undefined, h)
const post = <T>(path: string, body: unknown)              => apiFetch<T>('POST',  path, body)
const patch = <T>(path: string, body: unknown)             => apiFetch<T>('PATCH', path, body)

// ── Domain types ───────────────────────────────────────────────────────────
export type MessageType  = 'TEXT' | 'IMAGE' | 'DOCUMENT' | 'VIDEO' | 'AUDIO' | 'POLL' | 'MIXED' | 'OTHER'
export type ModelUsed    = 'SEMANTIC_TEXT' | 'OCR_PIPELINE' | 'HYBRID' | 'BYPASSED' | 'SVM_TEXT' | 'VISION_LAYOUTLM' | 'OCR_FALLBACK'
export type NoticeStatus = 'PUBLISHED' | 'PENDING_REVIEW' | 'REJECTED' | 'ARCHIVED'

export interface CategoryTag {
  name:             string
  confidence_score: number
  is_primary:       boolean
  assigned_by:      'AI_MODEL' | 'ADMIN'
  assigned_at:      string | null
}

export interface Notice {
  id:                   number
  whatsapp_message_id:  string
  source_group_id:      string | null
  source_group:         string | null
  sender_name:          string
  received_at:          string
  message_type:         MessageType
  raw_text:             string | null
  quoted_text:          string | null
  extracted_text:       string | null
  media_filename:       string | null
  media_mime_type:      string | null
  media_size_bytes:     number | null
  media_path:           string | null
  media_url:            string | null
  model_used:           ModelUsed
  top_confidence:       number
  routing_action:       string
  model_probabilities:  Record<string, number> | null
  routing_reason:       string | null
  status:               NoticeStatus
  is_edited:            boolean
  edited_at:            string | null
  reviewed_by:          string | null
  reviewed_at:          string | null
  created_at:           string
  categories:           CategoryTag[]
  is_read:              boolean | null
  is_bookmarked:        boolean | null
}

export interface NoticeListResponse {
  total:   number
  limit:   number
  offset:  number
  notices: Notice[]
}

export interface PreviewNotice {
  id:           number
  raw_text:     string | null
  received_at:  string
  message_type: MessageType
  media_url:    string | null
}

export interface CategorySummary {
  id:              number
  name:            string
  description:     string
  total_published: number
  unseen_count:    number
  preview_notices: PreviewNotice[]
}

export interface HealthStatus {
  status:         string
  mysql:          string
  models:         Record<string, unknown>
  bot_online:     boolean
  last_synced_at: string | null
}

export interface AdminAnalytics {
  by_category:     Record<string, number>
  by_pipeline:     Record<string, number>
  auto_published:  number
  admin_reviewed:  number
  total_notices:   number
  published_today: number
}

// ── API functions ──────────────────────────────────────────────────────────

export const fetchHealth = () =>
  get<HealthStatus>('/api/health')

export const fetchCategoriesSummary = (userId: string) =>
  get<CategorySummary[]>(`/api/categories/summary?user_id=${encodeURIComponent(userId)}`)

export interface NoticesParams {
  category?:        string
  message_type?:    string
  status?:          string
  unread_only?:     boolean
  bookmarked_only?: boolean
  dual_only?:       boolean
  sort?:            'newest' | 'confidence'
  user_id?:         string
  limit?:           number
  offset?:          number
}

export const fetchNotices = (params: NoticesParams = {}) => {
  const qs = new URLSearchParams()
  const entries = Object.entries(params) as [string, string | boolean | number | undefined][]
  for (const [k, v] of entries) {
    if (v !== undefined && v !== null && v !== false && v !== '') {
      qs.set(k, String(v))
    }
  }
  return get<NoticeListResponse>(`/api/notices?${qs.toString()}`)
}

export const searchNotices = (q: string, userId?: string, limit = 50, offset = 0) => {
  const qs = new URLSearchParams({ q, limit: String(limit), offset: String(offset) })
  if (userId) qs.set('user_id', userId)
  return get<NoticeListResponse>(`/api/notices/search?${qs.toString()}`)
}

export const fetchNotice = (id: number, userId?: string) => {
  const qs = userId ? `?user_id=${encodeURIComponent(userId)}` : ''
  return get<Notice>(`/api/notices/${id}${qs}`)
}

export const markRead = (noticeId: number, userId: string, isRead = true) =>
  post<{ status: string }>(`/api/notices/${noticeId}/read`, { user_id: userId, is_read: isRead })

export const markAllRead = (userId: string, category?: string) =>
  post<{ status: string; rows_affected: number }>('/api/notices/mark-all-read', {
    user_id: userId,
    ...(category ? { category } : {}),
  })

export const toggleBookmark = (noticeId: number, userId: string) =>
  post<{ status: string; is_bookmarked: boolean }>(`/api/notices/${noticeId}/bookmark`, { user_id: userId })

export const fetchAdminQueue = (limit = 50, offset = 0) =>
  get<NoticeListResponse>(`/api/admin/queue?limit=${limit}&offset=${offset}`)

export const reviewNotice = (
  noticeId: number,
  action: 'approve' | 'reject' | 'archive',
  reviewedBy: string,
  categories?: string[],
) =>
  patch<{ status: string; notice_id: number }>(`/api/admin/notices/${noticeId}/review`, {
    action,
    reviewed_by: reviewedBy,
    ...(categories ? { categories } : {}),
  })

export const fetchAdminNotices = (status = 'REJECTED,ARCHIVED', limit = 50, offset = 0) =>
  get<NoticeListResponse>(`/api/admin/notices?status=${encodeURIComponent(status)}&limit=${limit}&offset=${offset}`)

export const fetchAnalytics = () =>
  get<AdminAnalytics>('/api/admin/analytics')

export const editNotice = (whatsappMessageId: string, newText: string) =>
  patch<{ status: string }>('/api/notices/edit', {
    whatsapp_message_id: whatsappMessageId,
    new_text: newText,
  })
