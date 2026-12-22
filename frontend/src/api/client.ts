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

const get   = <T>(path: string, headers?: Record<string, string>) => req<T>('GET',   path, undefined, headers);
const post  = <T>(path: string, body: unknown, headers?: Record<string, string>) => req<T>('POST',  path, body, headers);
const patch = <T>(path: string, body: unknown, headers?: Record<string, string>) => req<T>('PATCH', path, body, headers);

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
  is_urgent:            boolean;
  review_status:        string;
  pending_verification: boolean | null;
  verification_reason:  string | null;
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
export const fetchAdminQueue = (limit = 50, offset = 0, token?: string) =>
  get<NoticeListResponse>(`/api/admin/queue?limit=${limit}&offset=${offset}`,
    token ? { Authorization: `Bearer ${token}` } : undefined);

/** PATCH /api/admin/notices/{id}/review */
export const reviewNotice = (
  noticeId: number,
  action: 'approve' | 'reject' | 'archive',
  reviewedBy: string,
  categories?: string[],
  token?: string,
) =>
  patch<{ status: string }>(`/api/admin/notices/${noticeId}/review`, {
    action, reviewed_by: reviewedBy,
    ...(categories ? { categories } : {}),
  }, token ? { Authorization: `Bearer ${token}` } : undefined);

/** DELETE /api/admin/notices/{id} — permanently removes a notice. */
export const deleteNotice = (noticeId: number, token?: string) =>
  req<{ status: string; notice_id: number; media_deleted: boolean }>(
    'DELETE',
    `/api/admin/notices/${noticeId}`,
    undefined,
    token ? { Authorization: `Bearer ${token}` } : undefined,
  );

/** GET /api/admin/notices */
export const fetchAdminNotices = (status = 'REJECTED,ARCHIVED', limit = 50, offset = 0, token?: string) =>
  get<NoticeListResponse>(`/api/admin/notices?status=${status}&limit=${limit}&offset=${offset}`,
    token ? { Authorization: `Bearer ${token}` } : undefined);

/** GET /api/admin/analytics */
export const fetchAnalytics = (token?: string) =>
  get<AdminAnalytics>('/api/admin/analytics',
    token ? { Authorization: `Bearer ${token}` } : undefined);

/** PATCH /api/notices/edit */
export const editNotice = (whatsappMessageId: string, newText: string) =>
  patch<{ status: string }>('/api/notices/edit', {
    whatsapp_message_id: whatsappMessageId,
    new_text: newText,
  });

// ---------------------------------------------------------------------------
// Auth types
// ---------------------------------------------------------------------------
export interface AuthUser {
  id:              number
  email:           string
  full_name:       string
  role:            'ADMIN' | 'STUDENT'
  group_id:        number
  group_name:      string | null
  source_group_id: string | null
  department:      string | null
  join_code:       string | null   // only present for ADMIN
  roll_number:     string | null
  academic_year:   string | null
  division:        string | null
  phone:           string | null
}

export interface AuthToken {
  access_token: string
  token_type:   string
  user:         AuthUser
}

export interface StudentRecord {
  id:            number
  full_name:     string
  roll_number:   string | null
  academic_year: string | null
  division:      string | null
  email:         string
  phone:         string | null
  is_active:     boolean
  created_at:    string | null
  last_login_at: string | null
}

export interface StudentListResp {
  total:    number
  students: StudentRecord[]
}

export interface RotateCodeResp {
  join_code:  string
  group_name: string
}

// ---------------------------------------------------------------------------
// Auth API
// ---------------------------------------------------------------------------

/** POST /api/auth/login */
export const login = (email: string, password: string) =>
  req<AuthToken>('POST', '/api/auth/login', { email, password })

/** POST /api/auth/student/signup */
export const studentSignup = (body: {
  join_code:     string
  full_name:     string
  email:         string
  password:      string
  roll_number?:  string
  academic_year?: string
  division?:     string
  phone?:        string
}) => req<AuthToken>('POST', '/api/auth/student/signup', body)

/** GET /api/auth/me */
export const fetchMe = (token: string) =>
  req<AuthUser>('GET', '/api/auth/me', undefined, { Authorization: `Bearer ${token}` })

/** GET /api/admin/students */
export const fetchStudents = (token: string, params?: {
  search?: string; academic_year?: string; division?: string; is_active?: boolean
}) => {
  const qs = new URLSearchParams()
  if (params?.search)        qs.set('search',        params.search)
  if (params?.academic_year) qs.set('academic_year', params.academic_year)
  if (params?.division)      qs.set('division',      params.division)
  if (params?.is_active !== undefined) qs.set('is_active', String(params.is_active))
  const q = qs.toString()
  return req<StudentListResp>('GET', `/api/admin/students${q ? '?' + q : ''}`,
    undefined, { Authorization: `Bearer ${token}` })
}

/** PATCH /api/admin/students/{id}/status */
export const setStudentStatus = (token: string, studentId: number, is_active: boolean) =>
  req<{ status: string; student_id: number; is_active: boolean }>(
    'PATCH', `/api/admin/students/${studentId}/status`, { is_active },
    { Authorization: `Bearer ${token}` })

/** POST /api/admin/group/rotate-code */
export const rotateJoinCode = (token: string) =>
  req<RotateCodeResp>('POST', '/api/admin/group/rotate-code', {},
    { Authorization: `Bearer ${token}` })

// ---------------------------------------------------------------------------
// SLA auto-publish verification actions (admin)
// ---------------------------------------------------------------------------

/** PATCH /api/admin/notices/{id}/verify — Confirm an SLA auto-published notice */
export const verifyNotice = (token: string, noticeId: number) =>
  patch<{ status: string; notice_id: number; pending_verification: boolean }>(
    `/api/admin/notices/${noticeId}/verify`, {},
    { Authorization: `Bearer ${token}` })

/** PATCH /api/admin/notices/{id}/recategorize — re-route + confirm in one call */
export const recategorizeNotice = (token: string, noticeId: number, categories: string[]) =>
  patch<{ status: string; notice_id: number; categories: string[] }>(
    `/api/admin/notices/${noticeId}/recategorize`, { categories },
    { Authorization: `Bearer ${token}` })
