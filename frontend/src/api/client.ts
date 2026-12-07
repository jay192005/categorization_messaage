/**
 * api/client.ts — Typed API client for all FastAPI /api endpoints.
 *
 * Base URL is read from VITE_API_URL (defaults to '' so the Nginx proxy
 * handles /api and /uploads routing in production, and Vite's dev proxy
 * forwards it in development).
 *
 * Every function throws on non-2xx responses; callers should catch and
 * display appropriate UI state.
 */

const BASE = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '');

// ---------------------------------------------------------------------------
// Low-level fetch wrapper
// ---------------------------------------------------------------------------
async function req<T>(
  method: string,
  path: string,
  body?: unknown,
  headers?: Record<string, string>,
): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(headers ?? {}),
    },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText);
    throw new Error(`${res.status} ${detail}`);
  }
  return res.json() as Promise<T>;
}

const get  = <T>(path: string, headers?: Record<string, string>) => req<T>('GET', path, undefined, headers);
const post = <T>(path: string, body: unknown)                     => req<T>('POST', path, body);
const patch = <T>(path: string, body: unknown)                    => req<T>('PATCH', path, body);

// ---------------------------------------------------------------------------
// Domain types (mirror backend/app/schemas.py)
// ---------------------------------------------------------------------------
export type MessageType = 'TEXT' | 'IMAGE' | 'DOCUMENT' | 'VIDEO' | 'AUDIO' | 'POLL' | 'MIXED' | 'OTHER';
export type ModelUsed   = 'SEMANTIC_TEXT' | 'OCR_PIPELINE' | 'HYBRID' | 'BYPASSED' | 'SVM_TEXT' | 'VISION_LAYOUTLM' | 'OCR_FALLBACK';
export type NoticeStatus = 'PUBLISHED' | 'PENDING_REVIEW' | 'REJECTED' | 'ARCHIVED';

export interface CategoryTag {
  name:             string;
  confidence_score: number;
  is_primary:       boolean;
  assigned_by:      'AI_MODEL' | 'ADMIN';
  assigned_at:      string | null;
}

export interface Notice {
  id:                   number;
  whatsapp_message_id:  string;
  source_group_id:      string | null;
  source_group:         string | null;
  sender_name:          string;
  received_at:          string;
  message_type:         MessageType;
  raw_text:             string | null;
  quoted_text:          string | null;
  extracted_text:       string | null;
  media_filename:       string | null;
  media_mime_type:      string | null;
  media_size_bytes:     number | null;
  media_path:           string | null;
  media_url:            string | null;
  model_used:           ModelUsed;
  top_confidence:       number;
  routing_action:       string;
  model_probabilities:  Record<string, number> | null;
  routing_reason:       string | null;
  status:               NoticeStatus;
  is_edited:            boolean;
  edited_at:            string | null;
  reviewed_by:          string | null;
  reviewed_at:          string | null;
  created_at:           string;
  categories:           CategoryTag[];
  is_read:              boolean | null;
  is_bookmarked:        boolean | null;
}

export interface NoticeListResponse {
  total:   number;
  limit:   number;
  offset:  number;
  notices: Notice[];
}

export interface CategorySummary {
  id:              number;
  name:            string;
  description:     string;
  total_published: number;
  unseen_count:    number;
  preview_notices: Array<{
    id:           number;
    raw_text:     string | null;
    received_at:  string;
    message_type: MessageType;
    media_url:    string | null;
  }>;
}

export interface HealthStatus {
  status:         string;
  mysql:          string;
  models:         Record<string, unknown>;
  bot_online:     boolean;
  last_synced_at: string | null;
}

export interface AdminAnalytics {
  by_category:     Record<string, number>;
  by_pipeline:     Record<string, number>;
  auto_published:  number;
  admin_reviewed:  number;
  total_notices:   number;
  published_today: number;
}

// ---------------------------------------------------------------------------
// API functions
// ---------------------------------------------------------------------------

/** GET /api/health */
export const fetchHealth = () => get<HealthStatus>('/api/health');

/** GET /api/categories/summary */
export const fetchCategoriesSummary = (userId: string) =>
  get<CategorySummary[]>(`/api/categories/summary?user_id=${encodeURIComponent(userId)}`);

/** GET /api/notices */
export const fetchNotices = (params: {
  category?:        string;
  message_type?:    string;
  status?:          string;
  unread_only?:     boolean;
  bookmarked_only?: boolean;
  dual_only?:       boolean;
  sort?:            'newest' | 'confidence';
  user_id?:         string;
  limit?:           number;
  offset?:          number;
}) => {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== false && v !== '') {
      qs.set(k, String(v));
    }
  }
  return get<NoticeListResponse>(`/api/notices?${qs}`);
};

/** GET /api/notices/search */
export const searchNotices = (q: string, userId?: string, limit = 50, offset = 0) => {
  const qs = new URLSearchParams({ q, limit: String(limit), offset: String(offset) });
  if (userId) qs.set('user_id', userId);
  return get<NoticeListResponse>(`/api/notices/search?${qs}`);
};

/** GET /api/notices/{id} */
export const fetchNotice = (id: number, userId?: string) => {
  const qs = userId ? `?user_id=${encodeURIComponent(userId)}` : '';
  return get<Notice>(`/api/notices/${id}${qs}`);
};

/** POST /api/notices/{id}/read */
export const markRead = (noticeId: number, userId: string, isRead = true) =>
  post<{ status: string }>(`/api/notices/${noticeId}/read`, { user_id: userId, is_read: isRead });

/** POST /api/notices/mark-all-read */
export const markAllRead = (userId: string, category?: string) =>
  post<{ status: string; rows_affected: number }>('/api/notices/mark-all-read', {
    user_id: userId,
    ...(category ? { category } : {}),
  });

/** POST /api/notices/{id}/bookmark */
export const toggleBookmark = (noticeId: number, userId: string) =>
  post<{ status: string; is_bookmarked: boolean }>(`/api/notices/${noticeId}/bookmark`, { user_id: userId });

/** GET /api/admin/queue */
export const fetchAdminQueue = (limit = 50, offset = 0, adminKey?: string) =>
  get<NoticeListResponse>(`/api/admin/queue?limit=${limit}&offset=${offset}`,
    adminKey ? { 'X-Admin-Key': adminKey } : undefined);

/** PATCH /api/admin/notices/{id}/review */
export const reviewNotice = (
  noticeId: number,
  action: 'approve' | 'reject' | 'archive',
  reviewedBy: string,
  categories?: string[],
  adminKey?: string,
) =>
  patch<{ status: string }>(`/api/admin/notices/${noticeId}/review`, {
    action, reviewed_by: reviewedBy,
    ...(categories ? { categories } : {}),
  });

/** GET /api/admin/notices */
export const fetchAdminNotices = (status = 'REJECTED,ARCHIVED', limit = 50, offset = 0, adminKey?: string) =>
  get<NoticeListResponse>(`/api/admin/notices?status=${status}&limit=${limit}&offset=${offset}`,
    adminKey ? { 'X-Admin-Key': adminKey } : undefined);

/** GET /api/admin/analytics */
export const fetchAnalytics = (adminKey?: string) =>
  get<AdminAnalytics>('/api/admin/analytics',
    adminKey ? { 'X-Admin-Key': adminKey } : undefined);

/** PATCH /api/notices/edit */
export const editNotice = (whatsappMessageId: string, newText: string) =>
  patch<{ status: string }>('/api/notices/edit', {
    whatsapp_message_id: whatsappMessageId,
    new_text: newText,
  });
