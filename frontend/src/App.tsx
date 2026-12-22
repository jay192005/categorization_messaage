/**
 * NoticeFlow — Live Frontend
 * ===========================
 * All data comes from the FastAPI backend via src/api/client.ts.
 * Polls every 15 s (paused when tab hidden).  Mutations are optimistic.
 *
 * Sections:
 *   Dashboard     — 6 category cards, KPI pills, urgent banner, bot status
 *   Feed / Cat    — filterable paginated notice list with 300 ms debounced search
 *   Detail drawer — full media, quoted-reply, OCR text, read/bookmark/admin actions
 *   Admin queue   — PENDING_REVIEW list with AI diagnostics, category picker, review actions
 *   Archive       — REJECTED + ARCHIVED with restore
 *   Analytics     — bar charts from /api/admin/analytics
 */

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import {
  useAdminArchive,
  useAdminQueue,
  useAnalytics,
  useCategoriesSummary,
  useHealth,
  useNotices,
  useReadBookmarkState,
} from './hooks/useApi'
import {
  fetchStudents,
  deleteNotice as deleteNoticeApi,
  login as apiLogin,
  markAllRead,
  recategorizeNotice,
  reviewNotice,
  rotateJoinCode,
  setStudentStatus,
  studentSignup,
  verifyNotice,
} from './api/client'
import type {
  AdminAnalytics,
  AuthUser,
  CategorySummary,
  ModelUsed,
  Notice,
  StudentRecord,
} from './api/client'
import { searchNotices } from './api/client'

// ─── auth persistence ────────────────────────────────────────────────────────
const TOKEN_KEY = 'nf_token'
const USER_KEY  = 'nf_user'

function loadAuth(): { token: string; user: AuthUser } | null {
  try {
    const t = localStorage.getItem(TOKEN_KEY)
    const u = localStorage.getItem(USER_KEY)
    if (t && u) return { token: t, user: JSON.parse(u) }
  } catch { /* ignore */ }
  return null
}

function saveAuth(token: string, user: AuthUser) {
  localStorage.setItem(TOKEN_KEY, token)
  localStorage.setItem(USER_KEY, JSON.stringify(user))
}

function clearAuth() {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

// legacy anonymous uid kept for backward-compat with un-scoped API calls
function getOrCreateUserId(): string {
  const KEY = 'nf_uid'
  let id = localStorage.getItem(KEY)
  if (!id) {
    id = `u_${Math.random().toString(36).slice(2, 10)}_${Date.now()}`
    localStorage.setItem(KEY, id)
  }
  return id
}
const ANON_UID = getOrCreateUserId()

// ─── icon atlas ─────────────────────────────────────────────────────────────
const PATHS: Record<string, string> = {
  grid:     'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  feed:     'M4 5h16M4 12h16M4 19h16',
  save:     'M6 3h12v18l-6-4-6 4z',
  book:     'M12 6v15M3 4c4-1 7 0 9 2 2-2 5-3 9-2v14c-4-1-7 0-9 3-2-3-5-4-9-3z',
  case:     'M3 7h18v13H3z M8 7V4h8v3M3 12l9 2 9-2',
  calendar: 'M3 5h18v16H3z M7 3v4m10-4v4M3 10h18m-9 2v6m-3-3h6',
  building: 'M3 8l9-5 9 5M4 20h16M6 10v7m6-7v7m6-7v7',
  alert:    'M12 3 2 21h20z M12 9v5m0 3v.2',
  chat:     'M3 4h18v13H9l-6 4z M7 9h10m-10 4h7',
  search:   'M16 16l5 5M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0',
  bell:     'M5 17h14l-2-4V9a5 5 0 0 0-10 0v4z M10 20h4',
  arrow:    'M4 12h15m-6-6 6 6-6 6',
  check:    'm3 12 4 4 8-8',
  bolt:     'm13 2-9 12h7l-1 8 10-12h-7z',
  clock:    'M12 7v5l3 2M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0',
  chart:    'M4 3v17h17M8 16v-4m5 4V7m5 9V4',
  archive:  'M3 4h18v5H3z M5 9v11h14V9m-9 4h4',
  close:    'm5 5 14 14m0-14L5 19',
  shield:   'M12 2l8 4v6c0 4-5 8-8 10-3-2-8-6-8-10V6z m-4 10 3 3 5-6',
  image:    'M3 3h18v18H3z M3 17l6-6 4 4 3-3 5 5',
  file:     'M5 3h9l5 5v13H5z M14 3v6h5m-11 4h8m-8 4h8',
  refresh:  'M4 4v5h5M20 20v-5h-5M4 9a9 9 0 0 1 15-3M20 15a9 9 0 0 1-15 3',
  mic:      'M9 2h6v13H9zM5 10v2a7 7 0 0 0 14 0v-2M12 19v4m-4 0h8',
  play:     'm8 4 13 8-13 8z',
  zoom:     'M11 3a8 8 0 1 0 0 16 8 8 0 0 0 0-16zm0 5v3m0 2v.1M21 21l-4.35-4.35',
  users:    'M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2M23 21v-2a4 4 0 0 1-3-3.87M16 3.13a4 4 0 0 1 0 7.75M9 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0',
  copy:     'M8 4H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8l-4-4h-6M14 3v5h5M10 11h4M10 15h4',
  logout:   'M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9',
}
function Icon({ name, size = 18, cls = '' }: { name: string; size?: number; cls?: string }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none"
      stroke="currentColor" strokeWidth="1.75" strokeLinecap="round"
      strokeLinejoin="round" aria-hidden="true" className={`shrink-0 ${cls}`}>
      <path d={PATHS[name] ?? PATHS.file} />
    </svg>
  )
}

// ─── category metadata ───────────────────────────────────────────────────────
const CATS = [
  { name: 'Academics',      desc: 'Exams, classes & coursework',         icon: 'book',     color: '#1e3a8a', tint: '#eff6ff', key: 'ACADEMICS' },
  { name: 'Careers',        desc: 'Internships, placements & drives',    icon: 'case',     color: '#047857', tint: '#ecfdf5', key: 'CAREERS' },
  { name: 'Events',         desc: 'Hackathons, workshops & campus life', icon: 'calendar', color: '#c2410c', tint: '#fff7ed', key: 'EVENTS' },
  { name: 'Administration', desc: 'Fees, forms & official circulars',    icon: 'building', color: '#0e7490', tint: '#ecfeff', key: 'ADMINISTRATION' },
  { name: 'Urgent Action',  desc: 'Time-sensitive notices & deadlines',  icon: 'alert',    color: '#be123c', tint: '#fff1f2', key: 'URGENT_ACTION' },
  { name: 'Other',          desc: 'General updates & announcements',     icon: 'chat',     color: '#78716c', tint: '#fafaf9', key: 'OTHER' },
] as const
type CatKey = typeof CATS[number]['key']
const CAT_IDX: Record<CatKey, number> = { ACADEMICS: 0, CAREERS: 1, EVENTS: 2, ADMINISTRATION: 3, URGENT_ACTION: 4, OTHER: 5 }
const MODEL_LABEL: Partial<Record<ModelUsed, string>> = {
  SEMANTIC_TEXT: 'Semantic Text', OCR_PIPELINE: 'OCR Pipeline',
  HYBRID: 'Hybrid', BYPASSED: 'Bypassed',
  SVM_TEXT: 'Semantic Text', VISION_LAYOUTLM: 'OCR Pipeline', OCR_FALLBACK: 'OCR Pipeline',
}

// ─── UI-enriched notice ─────────────────────────────────────────────────────
type UINotice = Notice & { ci: number; ci2?: number; read: boolean; saved: boolean }

function enrich(n: Notice, reads: Record<number, boolean>, bms: Record<number, boolean>): UINotice {
  const primary = n.categories.find(c => c.is_primary)
  const secondary = n.categories.find(c => !c.is_primary)
  return {
    ...n,
    ci:   primary   ? (CAT_IDX[primary.name as CatKey]   ?? 5) : 5,
    ci2:  secondary ? (CAT_IDX[secondary.name as CatKey] ?? undefined) : undefined,
    read:  reads[n.id] !== undefined ? reads[n.id]  : (n.is_read      ?? false),
    saved: bms[n.id]   !== undefined ? bms[n.id]    : (n.is_bookmarked ?? false),
  }
}

// ─── style tokens ────────────────────────────────────────────────────────────
const card = 'rounded-xl border border-slate-200 bg-white shadow-[0_2px_4px_#0f172a06]'
const btn  = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold transition-colors hover:bg-slate-100'
const mono = 'font-mono text-xs'

// ─── helpers ─────────────────────────────────────────────────────────────────
// Backend stores naive-UTC timestamps ("2026-12-17T13:29:10", no zone suffix).
// JS would parse those as LOCAL time, showing every notice 5h30m off for IST.
// Append 'Z' so they parse as UTC; toLocaleString/ago then render true IST.
function parseUTC(ts: string | number): number {
  if (typeof ts === 'number') return ts
  return /[zZ]$|[+-]\d{2}:?\d{2}$/.test(ts)
    ? new Date(ts).getTime()
    : new Date(`${ts}Z`).getTime()
}

function ago(ts: string | number): string {
  const ms = parseUTC(ts)
  const m  = Math.max(0, Math.floor((Date.now() - ms) / 60_000))
  if (m < 1)    return 'Just now'
  if (m < 60)   return `${m}m ago`
  if (m < 1440) return `${Math.floor(m / 60)}h ago`
  return `${Math.floor(m / 1440)}d ago`
}
function fmt(bytes?: number | null) {
  if (!bytes) return ''
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`
  return `${bytes} B`
}
function groupName(n: UINotice): string {
  const raw = n.source_group
  if (!raw || raw.includes('@g.us')) return 'Department Group'
  return raw
}
type MKind = 'TEXT' | 'IMAGE' | 'DOCUMENT' | 'VIDEO' | 'AUDIO' | 'POLL' | 'OTHER'
function mediaKind(n: UINotice): MKind {
  if (n.message_type !== 'MIXED') return n.message_type as MKind
  const f = (n.media_filename ?? n.media_path ?? '').split(/[?#]/)[0]
  if (/\.(mp4|webm|mov|m4v|3gp)$/i.test(f))              return 'VIDEO'
  if (/\.(mp3|ogg|opus|wav|m4a|aac)$/i.test(f))           return 'AUDIO'
  if (/\.(pdf|docx|pptx|xlsx|csv|sql|txt|zip)$/i.test(f)) return 'DOCUMENT'
  return 'IMAGE'
}

// ─── small components ────────────────────────────────────────────────────────
function Badge({ ci, children, cls = '' }: { ci: number; children?: React.ReactNode; cls?: string }) {
  const c = CATS[ci]
  return (
    <span className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold ${cls}`}
      style={{ color: c.color, background: c.tint }}>
      {children ?? c.name}
    </span>
  )
}

function Skeleton({ cls = '' }: { cls?: string }) {
  return <div className={`animate-pulse rounded bg-slate-100 ${cls}`} />
}

function ErrorBanner({ msg, onRetry }: { msg: string; onRetry: () => void }) {
  return (
    <div className="mb-4 flex items-center gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
      <Icon name="alert" size={16} cls="shrink-0" />
      <span className="flex-1 truncate">{msg}</span>
      <button onClick={onRetry} className="flex items-center gap-1.5 rounded-lg bg-rose-100 px-3 py-1.5 text-xs font-semibold hover:bg-rose-200">
        <Icon name="refresh" size={13} /> Retry
      </button>
    </div>
  )
}

function MediaChip({ n }: { n: UINotice }) {
  const k = mediaKind(n)
  if (k === 'TEXT') return null
  const label = n.message_type === 'MIXED'
    ? (k === 'VIDEO' ? 'TEXT+VID' : k === 'IMAGE' ? 'TEXT+IMG' : k)
    : k === 'IMAGE' ? 'IMG'
    : k === 'DOCUMENT' ? (n.media_filename?.split('.').pop()?.toUpperCase() ?? 'DOC')
    : k
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs font-semibold text-slate-700">
      {k === 'AUDIO' && <Icon name="mic" size={11} />}
      {k === 'VIDEO' && <Icon name="play" size={11} />}
      {label}
    </span>
  )
}

function QuotedReply({ text }: { text: string | null }) {
  if (!text) return null
  return (
    <blockquote className="my-2 rounded-r-lg border-l-2 border-slate-400 bg-slate-50 px-3 py-2 text-sm text-slate-700">
      <strong className="mb-0.5 block text-xs font-bold uppercase tracking-wide text-slate-600">Quoted message</strong>
      {text}
    </blockquote>
  )
}

// ─── notice media ────────────────────────────────────────────────────────────
function NoticeMedia({ n, full, onZoom }: { n: UINotice; full: boolean; onZoom?: () => void }) {
  const [failed, setFailed] = useState(false)
  const k   = mediaKind(n)
  const src = n.media_url ?? null
  const sz  = fmt(n.media_size_bytes)
  const nm  = n.media_filename ?? 'attachment'
  const box = `${card} p-3 text-sm text-slate-700`

  if (k === 'TEXT') return null

  if (k === 'POLL') return (
    <div className={box}>
      <div className="flex items-center gap-2 font-semibold"><Icon name="chart" size={15} /> WhatsApp poll</div>
      <p className="mt-1 text-xs text-slate-500">View original poll in WhatsApp.</p>
    </div>
  )

  if (k === 'VIDEO') {
    if (!src) return (
      <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm">
        <div className="flex items-start gap-2 text-amber-800">
          <Icon name="alert" size={15} cls="mt-0.5 shrink-0" />
          <div>
            <p className="font-semibold">{nm}{sz ? ` · ${sz}` : ''}</p>
            <p className="mt-0.5 text-amber-700">
              {(n.media_size_bytes ?? 0) > 10_000_000
                ? 'Video not downloaded to save bandwidth — view original in WhatsApp.'
                : 'Video unavailable — view original in WhatsApp.'}
            </p>
          </div>
        </div>
      </div>
    )
    if (!full) return (
      <button onClick={onZoom} aria-label={`Play ${nm}`}
        className="relative grid aspect-video w-full max-w-sm place-items-center overflow-hidden rounded-xl bg-slate-900 text-white hover:opacity-90">
        <span className="grid size-11 place-items-center rounded-full bg-slate-950/80"><Icon name="play" size={18} /></span>
        {sz && <span className="absolute bottom-2 right-2 rounded bg-slate-950 px-2 py-0.5 text-xs">{sz}</span>}
      </button>
    )
    return (
      <div className="space-y-2">
        {failed
          ? <p className="text-sm text-slate-500">Video preview unavailable.</p>
          : <video controls preload="metadata" src={src} onError={() => setFailed(true)}
              className="aspect-video w-full rounded-xl bg-slate-900" />}
        <a href={src} download={nm} className={`${btn} border border-slate-200 bg-white text-teal-700`}>Download Video</a>
      </div>
    )
  }

  if (k === 'AUDIO') return (
    <div className={`${box} space-y-2`}>
      <div className="flex items-center gap-2 font-semibold"><Icon name="mic" size={15} /> {nm}{sz ? ` · ${sz}` : ''}</div>
      {full && src && (
        failed
          ? <p className="text-xs text-slate-500">Audio unavailable.</p>
          : <audio controls preload="metadata" src={src} onError={() => setFailed(true)} className="w-full" />
      )}
      {full && !src && <p className="text-xs text-slate-400">Voice note not transferred (size limit) — listen to the original in WhatsApp.</p>}
      {!full && <p className="text-xs text-slate-400">Open notice to play audio.</p>}
    </div>
  )

  if (k === 'DOCUMENT') return (
    <div className={box}>
      <div className="flex flex-wrap items-center gap-2">
        <Icon name="file" size={15} />
        <span className="min-w-0 break-all font-semibold">{nm}{sz ? ` · ${sz}` : ''}</span>
        {full && src && <a href={src} download={nm} className={`${btn} border border-slate-200 bg-white text-teal-700`}>Download</a>}
      </div>
      {!src && <p className="mt-1 text-xs text-slate-400">Attachment unavailable.</p>}
    </div>
  )

  if (k === 'IMAGE') {
    if (!src || failed) return <div className={box}>Image unavailable.</div>
    return (
      <div className="relative">
        <img src={src} alt={n.raw_text ?? 'Notice image'} loading="lazy"
          onError={() => setFailed(true)}
          className="max-h-72 w-full max-w-sm rounded-xl object-contain" />
        {onZoom && (
          <button onClick={onZoom} aria-label="Zoom" className="absolute right-2 top-2 grid size-8 place-items-center rounded-lg bg-slate-900/70 text-white hover:bg-slate-900">
            <Icon name="zoom" size={14} />
          </button>
        )}
      </div>
    )
  }

  return (
    <div className={box}>
      <div className="flex items-center gap-2"><Icon name="file" size={15} /> {nm}</div>
      {full && src && <a href={src} download={nm} className={`${btn} mt-2 border border-slate-200 bg-white text-teal-700`}>Download</a>}
    </div>
  )
}

// ─── category picker ─────────────────────────────────────────────────────────
function CategoryPicker({ value, onChange }: { value: { p: number; s?: number }; onChange: (v: { p: number; s?: number }) => void }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {(['p', 's'] as const).map(k => (
        <label key={k} className="grid gap-1 text-sm font-semibold">
          {k === 'p' ? '★ Primary' : 'Secondary (optional)'}
          <select className="min-h-11 rounded-lg border border-slate-300 bg-white px-3 text-sm"
            value={value[k] ?? ''}
            onChange={e => {
              const v = e.target.value === '' ? undefined : Number(e.target.value)
              onChange(k === 'p' ? { p: v as number, s: value.s === v ? undefined : value.s } : { ...value, s: v })
            }}>
            {k === 's' && <option value="">None</option>}
            {CATS.map((c, i) => <option key={c.key} value={i} disabled={k === 's' && value.p === i}>{c.name}</option>)}
          </select>
        </label>
      ))}
    </div>
  )
}

// ─── confidence bars ──────────────────────────────────────────────────────────
function ConfBars({ probs }: { probs: Record<string, number> }) {
  return (
    <div className="space-y-1.5">
      {CATS.map((c, i) => {
        const v = probs[c.key] ?? 0
        return (
          <div key={c.key} className="grid grid-cols-[minmax(80px,110px)_1fr_36px] items-center gap-2 text-sm">
            <span className="truncate text-slate-500">{c.name}</span>
            <div className="h-2 overflow-hidden rounded-full bg-slate-100">
              <div className="h-full rounded-full" style={{ width: `${Math.min(v, 100)}%`, background: c.color }} />
            </div>
            <span className={`${mono} text-right text-slate-400`}>{v.toFixed(1)}</span>
          </div>
        )
      })}
    </div>
  )
}

// ─── analytics bars ───────────────────────────────────────────────────────────
function ABar({ label, value, max, color }: { label: string; value: number; max: number; color: string }) {
  return (
    <div className="grid grid-cols-[minmax(110px,150px)_1fr_40px] items-center gap-2 text-sm">
      <span className="truncate">{label}</span>
      <div className="h-2 overflow-hidden rounded-full bg-slate-100">
        <div className="h-full rounded-full" style={{ width: `${(value / Math.max(1, max)) * 100}%`, background: color }} />
      </div>
      <span className={`${mono} text-right text-slate-400`}>{value}</span>
    </div>
  )
}

// ─── login screen ────────────────────────────────────────────────────────────
function LoginScreen({ onAuth, onSignup }: {
  onAuth: (token: string, user: AuthUser) => void
  onSignup: () => void
}) {
  const [email, setEmail]   = useState('')
  const [pass,  setPass]    = useState('')
  const [err,   setErr]     = useState('')
  const [busy,  setBusy]    = useState(false)

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setErr(''); setBusy(true)
    try {
      const res = await apiLogin(email, pass)
      saveAuth(res.access_token, res.user)
      onAuth(res.access_token, res.user)
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Login failed')
    } finally { setBusy(false) }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4">
      <div className={`${card} w-full max-w-sm p-8`}>
        <div className="mb-6 flex items-center gap-3">
          <div className="grid size-10 place-items-center rounded-xl bg-teal-700 text-white">
            <Icon name="bolt" size={20} />
          </div>
          <div>
            <p className="text-xl font-extrabold">NoticeFlow</p>
            <p className="text-xs text-slate-400">Sign in to your account</p>
          </div>
        </div>
        <form onSubmit={submit} className="space-y-4">
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Email</span>
            <input type="email" required autoComplete="email" value={email}
              onChange={e => setEmail(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal-400 focus:outline-none focus:ring-2 focus:ring-teal-100" />
          </label>
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Password</span>
            <input type="password" required autoComplete="current-password" value={pass}
              onChange={e => setPass(e.target.value)}
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal-400 focus:outline-none focus:ring-2 focus:ring-teal-100" />
          </label>
          {err && <p className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</p>}
          <button type="submit" disabled={busy}
            className="w-full rounded-lg bg-teal-700 py-2.5 text-sm font-semibold text-white hover:bg-teal-800 disabled:opacity-50">
            {busy ? 'Signing in…' : 'Sign In'}
          </button>
        </form>
        <p className="mt-5 text-center text-sm text-slate-500">
          No account?{' '}
          <button onClick={onSignup} className="font-semibold text-teal-700 hover:underline">
            Sign up with join code
          </button>
        </p>
      </div>
    </div>
  )
}

// ─── signup screen ────────────────────────────────────────────────────────────
function SignupScreen({ onAuth, onLogin }: {
  onAuth:  (token: string, user: AuthUser) => void
  onLogin: () => void
}) {
  const [form, setForm] = useState({
    join_code: '', full_name: '', email: '', password: '',
    roll_number: '', academic_year: '', division: '', phone: '',
  })
  const [err,  setErr]  = useState('')
  const [busy, setBusy] = useState(false)

  const set = (k: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setForm(prev => ({ ...prev, [k]: e.target.value }))

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setErr(''); setBusy(true)
    try {
      const res = await studentSignup({
        join_code:     form.join_code.trim().toUpperCase(),
        full_name:     form.full_name,
        email:         form.email,
        password:      form.password,
        roll_number:   form.roll_number   || undefined,
        academic_year: form.academic_year || undefined,
        division:      form.division      || undefined,
        phone:         form.phone         || undefined,
      })
      saveAuth(res.access_token, res.user)
      onAuth(res.access_token, res.user)
    } catch (ex) {
      setErr(ex instanceof Error ? ex.message : 'Signup failed')
    } finally { setBusy(false) }
  }

  const inp = 'w-full rounded-lg border border-slate-300 px-3 py-2 text-sm focus:border-teal-400 focus:outline-none focus:ring-2 focus:ring-teal-100'

  return (
    <div className="flex min-h-screen items-center justify-center bg-slate-50 px-4 py-8">
      <div className={`${card} w-full max-w-md p-8`}>
        <div className="mb-6 flex items-center gap-3">
          <div className="grid size-10 place-items-center rounded-xl bg-teal-700 text-white">
            <Icon name="bolt" size={20} />
          </div>
          <div>
            <p className="text-xl font-extrabold">NoticeFlow</p>
            <p className="text-xs text-slate-400">Create your student account</p>
          </div>
        </div>
        <form onSubmit={submit} className="space-y-3">
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Group Join Code <span className="text-rose-500">*</span></span>
            <input required placeholder="e.g. BEAIDS-2027" value={form.join_code} onChange={set('join_code')} className={inp} />
          </label>
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Full Name <span className="text-rose-500">*</span></span>
            <input required value={form.full_name} onChange={set('full_name')} className={inp} />
          </label>
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="mb-1 block text-sm font-semibold text-slate-700">Roll No / PRN</span>
              <input value={form.roll_number} onChange={set('roll_number')} className={inp} />
            </label>
            <label className="block">
              <span className="mb-1 block text-sm font-semibold text-slate-700">Year</span>
              <select value={form.academic_year} onChange={set('academic_year')} className={inp}>
                <option value="">Select</option>
                {['FE','SE','TE','BE'].map(y => <option key={y}>{y}</option>)}
              </select>
            </label>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <label className="block">
              <span className="mb-1 block text-sm font-semibold text-slate-700">Division</span>
              <select value={form.division} onChange={set('division')} className={inp}>
                <option value="">Select</option>
                {['A','B','C'].map(d => <option key={d}>{d}</option>)}
              </select>
            </label>
            <label className="block">
              <span className="mb-1 block text-sm font-semibold text-slate-700">Phone</span>
              <input type="tel" value={form.phone} onChange={set('phone')} className={inp} />
            </label>
          </div>
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Email <span className="text-rose-500">*</span></span>
            <input type="email" required value={form.email} onChange={set('email')} className={inp} />
          </label>
          <label className="block">
            <span className="mb-1 block text-sm font-semibold text-slate-700">Password <span className="text-rose-500">*</span></span>
            <input type="password" required minLength={8} value={form.password} onChange={set('password')} className={inp} />
          </label>
          {err && <p className="rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-700">{err}</p>}
          <button type="submit" disabled={busy}
            className="w-full rounded-lg bg-teal-700 py-2.5 text-sm font-semibold text-white hover:bg-teal-800 disabled:opacity-50">
            {busy ? 'Creating account…' : 'Create Account'}
          </button>
        </form>
        <p className="mt-5 text-center text-sm text-slate-500">
          Already have an account?{' '}
          <button onClick={onLogin} className="font-semibold text-teal-700 hover:underline">Sign in</button>
        </p>
      </div>
    </div>
  )
}

// ─── students panel ───────────────────────────────────────────────────────────
function StudentsPanel({ token, user, onTell }: {
  token: string; user: AuthUser; onTell: (msg: string, err?: boolean) => void
}) {
  const [data,       setData]       = useState<{ total: number; students: StudentRecord[] } | null>(null)
  const [loading,    setLoading]    = useState(true)
  const [search,     setSearch]     = useState('')
  const [filterYear, setFilterYear] = useState('')
  const [filterDiv,  setFilterDiv]  = useState('')
  const [joinCode,   setJoinCode]   = useState(user.join_code ?? '')
  const [rotating,   setRotating]   = useState(false)
  const [copied,     setCopied]     = useState(false)

  async function load() {
    setLoading(true)
    try {
      const res = await fetchStudents(token, {
        search:        search        || undefined,
        academic_year: filterYear    || undefined,
        division:      filterDiv     || undefined,
      })
      setData(res)
    } catch (e) { onTell(e instanceof Error ? e.message : 'Failed to load students', true) }
    finally { setLoading(false) }
  }

  useEffect(() => { load() }, [search, filterYear, filterDiv])

  async function toggleStatus(s: StudentRecord) {
    try {
      await setStudentStatus(token, s.id, !s.is_active)
      onTell(`${s.full_name} ${s.is_active ? 'disabled' : 'enabled'}`)
      load()
    } catch (e) { onTell(e instanceof Error ? e.message : 'Error', true) }
  }

  async function rotate() {
    if (!confirm('Generate a new join code? The old code will stop working immediately.')) return
    setRotating(true)
    try {
      const res = await rotateJoinCode(token)
      setJoinCode(res.join_code)
      onTell(`New join code: ${res.join_code}`)
    } catch (e) { onTell(e instanceof Error ? e.message : 'Error', true) }
    finally { setRotating(false) }
  }

  function copyCode() {
    navigator.clipboard.writeText(joinCode).then(() => {
      setCopied(true); setTimeout(() => setCopied(false), 2000)
    }).catch(() => onTell('Clipboard unavailable', true))
  }

  return (
    <>
      <h1 className="mb-4 text-3xl font-extrabold">Group Students</h1>

      {/* invite card */}
      <div className={`${card} mb-5 p-5`}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-xs font-bold uppercase tracking-widest text-teal-700">Group</p>
            <p className="mt-0.5 text-lg font-extrabold">{user.group_name ?? 'Your Group'}</p>
            <p className="text-sm text-slate-500">{data?.total ?? '—'} registered students</p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-sm font-bold tracking-widest text-slate-800">
              {joinCode}
            </div>
            <button onClick={copyCode}
              className={`${btn} border ${copied ? 'border-teal-200 bg-teal-50 text-teal-700' : 'border-slate-200'}`}>
              <Icon name="copy" size={14} />{copied ? 'Copied!' : 'Copy Code'}
            </button>
            <button onClick={rotate} disabled={rotating}
              className={`${btn} border border-slate-200 disabled:opacity-50`}>
              <Icon name="refresh" size={14} />{rotating ? 'Rotating…' : 'Regenerate'}
            </button>
          </div>
        </div>
      </div>

      {/* filters */}
      <div className="mb-4 flex flex-wrap gap-2">
        <input aria-label="Search students" placeholder="Name, email or roll no…"
          value={search} onChange={e => setSearch(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm flex-1 min-w-[200px]" />
        <select value={filterYear} onChange={e => setFilterYear(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm">
          <option value="">All Years</option>
          {['FE','SE','TE','BE'].map(y => <option key={y}>{y}</option>)}
        </select>
        <select value={filterDiv} onChange={e => setFilterDiv(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm">
          <option value="">All Divisions</option>
          {['A','B','C'].map(d => <option key={d}>{d}</option>)}
        </select>
      </div>

      {/* table */}
      <div className={`${card} overflow-x-auto`}>
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs font-semibold text-slate-500">
            <tr>
              {['Full Name','Roll No / PRN','Year & Div','Email','Phone','Joined','Status',''].map(h => (
                <th key={h} className="px-4 py-3 whitespace-nowrap">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {loading
              ? Array.from({length: 5}).map((_, i) => (
                  <tr key={i} className="border-t border-slate-100">
                    {Array.from({length: 8}).map((_, j) => (
                      <td key={j} className="px-4 py-3"><div className="h-4 animate-pulse rounded bg-slate-100" /></td>
                    ))}
                  </tr>
                ))
              : (data?.students ?? []).map(s => (
                <tr key={s.id} className={`border-t border-slate-100 ${!s.is_active ? 'opacity-60' : ''}`}>
                  <td className="px-4 py-3 font-medium">{s.full_name}</td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-500">{s.roll_number ?? '—'}</td>
                  <td className="px-4 py-3 text-slate-500">{[s.academic_year, s.division].filter(Boolean).join(' / ') || '—'}</td>
                  <td className="px-4 py-3 text-slate-500">{s.email}</td>
                  <td className="px-4 py-3 text-slate-500">{s.phone ?? '—'}</td>
                  <td className="px-4 py-3 font-mono text-xs text-slate-400">
                    {s.created_at ? new Date(parseUTC(s.created_at)).toLocaleDateString() : '—'}
                  </td>
                  <td className="px-4 py-3">
                    <span className={`inline-flex rounded-full px-2 py-0.5 text-xs font-bold ${s.is_active ? 'bg-emerald-50 text-emerald-700' : 'bg-slate-100 text-slate-500'}`}>
                      {s.is_active ? 'Active' : 'Disabled'}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <button onClick={() => toggleStatus(s)}
                      className={`rounded-lg border px-3 py-1 text-xs font-semibold transition-colors ${
                        s.is_active
                          ? 'border-rose-200 bg-rose-50 text-rose-700 hover:bg-rose-100'
                          : 'border-teal-200 bg-teal-50 text-teal-700 hover:bg-teal-100'
                      }`}>
                      {s.is_active ? 'Deactivate' : 'Reactivate'}
                    </button>
                  </td>
                </tr>
              ))
            }
          </tbody>
        </table>
        {!loading && (data?.students ?? []).length === 0 && (
          <p className="p-8 text-center text-sm text-slate-400">No students match this filter.</p>
        )}
      </div>
    </>
  )
}

// ─── zoom lightbox ────────────────────────────────────────────────────────────
function Lightbox({ src, onClose }: { src: string; onClose: () => void }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/85 p-4" onClick={onClose}>
      <img src={src} alt="Zoomed" onClick={e => e.stopPropagation()}
        className="max-h-[90vh] max-w-[90vw] rounded-xl shadow-2xl object-contain" />
      <button onClick={onClose} aria-label="Close" className="absolute right-4 top-4 grid size-10 place-items-center rounded-full bg-slate-800 text-white hover:bg-slate-700">
        <Icon name="close" size={17} />
      </button>
    </div>
  )
}

// ─── archive panel ────────────────────────────────────────────────────────────
function ArchivePanel({ notices, onRestore, onDelete }: {
  notices: UINotice[]
  onRestore: (n: UINotice) => void
  onDelete: (n: UINotice) => void
}) {
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('all')
  const rows = notices.filter(n =>
    ['REJECTED', 'ARCHIVED'].includes(n.status) &&
    (status === 'all' || n.status.toLowerCase() === status) &&
    `${n.raw_text ?? ''} ${n.extracted_text ?? ''}`.toLowerCase().includes(q.toLowerCase())
  )
  return (
    <>
      <h1 className="mb-4 text-3xl font-extrabold">Rejected &amp; Archived</h1>
      <div className="mb-4 flex flex-wrap gap-2">
        <input aria-label="Search archive" placeholder="Search…" value={q} onChange={e => setQ(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm" />
        <select value={status} onChange={e => setStatus(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm">
          <option value="all">All</option>
          <option value="rejected">Rejected</option>
          <option value="archived">Archived</option>
        </select>
      </div>
      <div className={`${card} overflow-x-auto`}>
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-50 text-xs font-semibold text-slate-500">
            <tr>{['Notice', 'Type', 'Status', 'Reviewed by', ''].map(h => <th key={h} className="px-4 py-3">{h}</th>)}</tr>
          </thead>
          <tbody>
            {rows.map(n => (
              <tr key={n.id} className="border-t border-slate-100">
                <td className="max-w-xs px-4 py-3"><p className="line-clamp-2 font-medium">{n.raw_text?.slice(0, 80) ?? '(no text)'}</p></td>
                <td className="px-4 py-3 text-xs text-slate-400">{n.message_type}</td>
                <td className="px-4 py-3"><Badge ci={n.status === 'REJECTED' ? 4 : 5}>{n.status}</Badge></td>
                <td className="px-4 py-3 text-xs text-slate-400">{n.reviewed_by ?? '—'}</td>
                <td className="px-4 py-3">
                  <div className="flex gap-2">
                    <button onClick={() => onRestore(n)}
                      className="rounded-lg border border-teal-200 bg-teal-50 px-3 py-1 text-xs font-semibold text-teal-700 hover:bg-teal-100">
                      Restore
                    </button>
                    <button onClick={() => onDelete(n)}
                      className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100">
                      Delete
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!rows.length && <p className="p-8 text-center text-sm text-slate-400">No notices match this filter.</p>}
      </div>
    </>
  )
}

// ─── main app ─────────────────────────────────────────────────────────────────
export default function App() {
  // ── auth state — must be first so hooks are always called ─────────────────
  const stored = loadAuth()
  const [token,    setToken]    = useState<string | null>(stored?.token ?? null)
  const [authUser, setAuthUser] = useState<AuthUser | null>(stored?.user ?? null)
  const [authView, setAuthView] = useState<'login' | 'signup'>('login')

  const isAdmin = authUser?.role === 'ADMIN'
  const UID     = authUser ? String(authUser.id) : ANON_UID

  // ── navigation & UI state ─────────────────────────────────────────────────
  const [page,       setPage]       = useState('Dashboard')
  const [sideOpen,   setSideOpen]   = useState(false)
  const [searchRaw,  setSearchRaw]  = useState('')
  const [searchQ,    setSearchQ]    = useState('')
  const [filter,     setFilter]     = useState('All')
  const [sort,       setSort]       = useState<'newest' | 'confidence'>('newest')
  const [bellOpen,   setBellOpen]   = useState(false)
  const [profOpen,   setProfOpen]   = useState(false)
  const [detailId,   setDetailId]   = useState<number | undefined>()
  const [zoomSrc,    setZoomSrc]    = useState<string | undefined>()
  const [queueSel,   setQueueSel]   = useState<number | undefined>()
  const [assign,     setAssign]     = useState<{ p: number; s?: number }>({ p: 2 })
  const [toast,      setToast]      = useState<{ text: string; err?: boolean } | undefined>()
  const [searchData, setSearchData] = useState<Notice[]>([])
  const [searchLoad, setSearchLoad] = useState(false)

  const dialogRef  = useRef<HTMLDialogElement>(null)
  const searchRef  = useRef<HTMLInputElement>(null)
  const profRef    = useRef<HTMLDivElement>(null)
  const profTrig   = useRef<HTMLButtonElement>(null)
  const toastTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const debounce   = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  function handleAuth(t: string, u: AuthUser) {
    setToken(t); setAuthUser(u)
    setPage('Dashboard')
  }
  function handleLogout() {
    clearAuth(); setToken(null); setAuthUser(null); setPage('Dashboard')
  }

  // ── show login/signup before any data hooks fire ───────────────────────────
  // (all useState/useRef above; data hooks below use intervalMs=0 when no token)
  const authenticated = Boolean(token && authUser)
  const dataInterval  = (ms: number) => authenticated ? ms : 0

  // routing state
  const cat    = page.startsWith('cat-') ? Number(page.slice(4)) : -1
  const catKey = cat >= 0 ? CATS[cat].key : undefined
  const isSearch  = searchQ.trim().length > 0
  const isListing = isSearch || cat >= 0 || page === 'All Notices Feed' || page === 'Saved / Bookmarked'

  // ── live API ──────────────────────────────────────────────────────────────
  const { data: health, error: healthErr } = useHealth(dataInterval(30_000))
  const { data: summary, loading: sumLoad, error: sumErr, refresh: refreshSummary } = useCategoriesSummary(UID, dataInterval(15_000))
  const { reads, bms, setRead, toggleBm, bulkRead } = useReadBookmarkState(UID)
  const noticeParams = useMemo(() => {
    let msgType: string | undefined
    switch (filter) {
      case 'Text':          msgType = 'TEXT';     break
      case 'Images':        msgType = 'IMAGE';    break
      case 'Videos':        msgType = 'VIDEO';    break
      case 'Files & Docs':  msgType = 'DOCUMENT'; break
      case 'Audio & Polls': msgType = 'AUDIO';    break
    }
    return {
      category:        catKey,
      message_type:    msgType,
      unread_only:     filter === 'Unread Only' ? true : undefined,
      bookmarked_only: page === 'Saved / Bookmarked' ? true : undefined,
      dual_only:       filter === 'Dual-Routed' ? true : undefined,
      sort, user_id: UID, limit: 100,
    }
  }, [catKey, filter, sort, page, UID])

  const { data: noticesResp, loading: notLoad, error: notErr, refresh: refreshNotices } = useNotices(noticeParams, dataInterval(15_000))
  const { data: queueResp,   loading: qLoad,   error: qErr,  refresh: refreshQueue }   = useAdminQueue(isAdmin ? dataInterval(15_000) : 0, token ?? undefined)
  const { data: archiveResp, refresh: refreshArchive } = useAdminArchive(isAdmin ? dataInterval(60_000) : 0, token ?? undefined)
  const { data: analytics, loading: analyticsLoad, refresh: refreshAnalytics } = useAnalytics(token ?? undefined)

  // ── debounced search ──────────────────────────────────────────────────────
  useEffect(() => {
    clearTimeout(debounce.current)
    if (!searchQ.trim()) { setSearchData([]); return }
    setSearchLoad(true)
    debounce.current = setTimeout(async () => {
      try {
        const r = await searchNotices(searchQ.trim(), UID, 100)
        setSearchData(r.notices)
      } catch { setSearchData([]) }
      finally { setSearchLoad(false) }
    }, 300)
  }, [searchQ, UID])

  // ── enriched lists ────────────────────────────────────────────────────────
  const enrichList = useCallback((ns: Notice[]) => ns.map(n => enrich(n, reads, bms)), [reads, bms])
  const liveList   = useMemo(() => enrichList(isSearch ? searchData : (noticesResp?.notices ?? [])), [enrichList, isSearch, searchData, noticesResp])
  const published  = useMemo(() => enrichList(noticesResp?.notices ?? []).filter(n => n.status === 'PUBLISHED'), [enrichList, noticesResp])
  const unread     = published.filter(n => !n.read)
  const pending    = useMemo(() => enrichList(queueResp?.notices ?? []), [enrichList, queueResp])
  const archived   = useMemo(() => enrichList(archiveResp?.notices ?? []), [enrichList, archiveResp])

  // ── computed stats ────────────────────────────────────────────────────────
  const reviewItem  = queueSel !== undefined ? pending.find(n => n.id === queueSel) : pending[0]
  const detailItem  = detailId !== undefined ? liveList.find(n => n.id === detailId) ?? pending.find(n => n.id === detailId) : undefined
  const today       = published.filter(n => new Date(parseUTC(n.received_at)).toDateString() === new Date().toDateString()).length
  const autoP       = published.filter(n => !n.reviewed_by).length
  const autoRatio   = published.length ? Math.round((autoP / published.length) * 100) : 0
  const urgent      = unread.find(n => n.ci === 4) ?? unread.find(n => n.ci2 === 4)
  const botOnline   = health?.bot_online ?? false

  // ── effects ───────────────────────────────────────────────────────────────
  useEffect(() => {
    if (reviewItem) setAssign({ p: reviewItem.ci, s: reviewItem.ci2 })
  }, [reviewItem?.id])

  useEffect(() => {
    const d = dialogRef.current
    if (!d) return
    if (detailItem && !d.open) d.showModal()
    else if (!detailItem && d.open) d.close()
  }, [detailItem])

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); searchRef.current?.focus() }
      if (e.key === 'Escape') { setBellOpen(false); setProfOpen(false) }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [])

  useEffect(() => {
    if (!profOpen) return
    const h = (e: PointerEvent) => {
      if (!profRef.current?.contains(e.target as Node) && !profTrig.current?.contains(e.target as Node)) setProfOpen(false)
    }
    document.addEventListener('pointerdown', h)
    return () => document.removeEventListener('pointerdown', h)
  }, [profOpen])

  // ── render login / signup before dashboard ─────────────────────────────────
  if (!authenticated) {
    if (authView === 'signup') return <SignupScreen onAuth={handleAuth} onLogin={() => setAuthView('login')} />
    return <LoginScreen onAuth={handleAuth} onSignup={() => setAuthView('signup')} />
  }

  // past this point authUser and token are guaranteed non-null
  const user = authUser!
  const tok  = token!

  // ── toast ─────────────────────────────────────────────────────────────────
  function tell(text: string, err = false) {
    clearTimeout(toastTimer.current)
    setToast({ text, err })
    toastTimer.current = setTimeout(() => setToast(undefined), 5000)
  }

  // ── navigation ────────────────────────────────────────────────────────────
  function go(p: string) {
    setProfOpen(false); setBellOpen(false)
    setPage(p); setSearchRaw(''); setSearchQ(''); setFilter('All'); setSort('newest')
    if (window.innerWidth < 1024) setSideOpen(false)
    window.scrollTo(0, 0)
  }

  function openNotice(n: UINotice) {
    setProfOpen(false); setBellOpen(false)
    setDetailId(n.id)
    if (!n.read) setRead(n.id, true).then(refreshSummary).catch(() => null)
  }

  function markCat(ci?: number) {
    const catName = ci !== undefined ? CATS[ci].key : undefined
    bulkRead(catName).then(refreshSummary).catch(() => null)
    tell('Marked as read')
  }

  async function decide(n: UINotice, action: 'approve' | 'reject' | 'archive') {
    const catNames = action === 'approve'
      ? [CATS[assign.p].key, ...(assign.s !== undefined ? [CATS[assign.s].key] : [])]
      : undefined
    try {
      await reviewNotice(n.id, action, authUser?.full_name ?? 'admin', catNames, tok)
      tell(action === 'approve' ? `Published to ${CATS[assign.p].name}` : action === 'reject' ? 'Rejected' : 'Archived')
      refreshQueue(); refreshNotices(); refreshSummary()
      if (detailId === n.id) setDetailId(undefined)
      setQueueSel(undefined)
    } catch (e) { tell(e instanceof Error ? e.message : 'Error', true) }
  }

  async function permanentlyDelete(n: UINotice) {
    const preview = (n.raw_text ?? n.extracted_text ?? '(media notice)').slice(0, 100)
    if (!window.confirm(`Permanently delete this notice?\n\n"${preview}"\n\nThis cannot be undone.`)) return

    try {
      const result = await deleteNoticeApi(n.id, tok ?? undefined)
      tell(
        result.media_deleted
          ? 'Notice permanently deleted'
          : 'Notice deleted, but its uploaded media could not be removed',
        !result.media_deleted,
      )
      setDetailId(undefined)
      setQueueSel(undefined)
      refreshQueue()
      refreshArchive()
      refreshNotices()
      refreshSummary()
      refreshAnalytics()
    } catch (e) {
      tell(e instanceof Error ? e.message : 'Delete failed', true)
    }
  }

  async function confirmSlaNotice(n: UINotice) {
    try {
      await verifyNotice(tok, n.id)
      tell('SLA notice confirmed')
      refreshQueue(); refreshNotices(); refreshSummary()
      setQueueSel(undefined)
    } catch (e) { tell(e instanceof Error ? e.message : 'Error', true) }
  }

  async function recategorizeSlaNotice(n: UINotice) {
    const catNames = [CATS[assign.p].key,
                      ...(assign.s !== undefined ? [CATS[assign.s].key] : [])]
    try {
      await recategorizeNotice(tok, n.id, catNames)
      tell(`Recategorized to ${CATS[assign.p].name}`)
      refreshQueue(); refreshNotices(); refreshSummary()
      setQueueSel(undefined)
    } catch (e) { tell(e instanceof Error ? e.message : 'Error', true) }
  }

  // ── nav helpers ───────────────────────────────────────────────────────────
  const NAV       = [['Dashboard','grid'],['All Notices Feed','feed'],['Saved / Bookmarked','save']]
  const ADMIN_NAV = [['Admin Review Queue','shield'],['Group Students','users'],['Rejected & Archived','archive'],['Routing Analytics','chart']]
  const FILTERS   = ['All','Unread Only','Text','Images','Videos','Files & Docs','Audio & Polls','Dual-Routed']

  function NavBtn([label, icon]: string[]) {
    const active = page === label
    return (
      <button key={label} onClick={() => go(label)} aria-current={active ? 'page' : undefined}
        className={`flex min-h-11 w-full items-center gap-3 rounded-lg px-3 text-left text-sm font-semibold transition-colors ${active ? 'bg-slate-900 text-white' : 'text-slate-600 hover:bg-slate-100'}`}>
        <Icon name={icon} />
        <span className="flex-1">{label}</span>
        {label === 'Admin Review Queue' && pending.length > 0 && (
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-800">{pending.length}</span>
        )}
      </button>
    )
  }

  const sumFor = (ci: number) => summary?.find(s => (CAT_IDX[s.name as CatKey] ?? 5) === ci)

  // ── analytics ─────────────────────────────────────────────────────────────
  const ana = analytics as AdminAnalytics | undefined
  const catBars = ana ? CATS.map((c, i) => [c.name, ana.by_category[c.key] ?? 0] as [string, number]) : []
  const pipeMax = ana ? Math.max(1, ...Object.values(ana.by_pipeline)) : 1

  // ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      {zoomSrc && <Lightbox src={zoomSrc} onClose={() => setZoomSrc(undefined)} />}

      <div className="flex min-h-screen">

        {/* ── sidebar ──────────────────────────────────────────────────────── */}
        <aside className={`${sideOpen ? 'flex' : 'hidden lg:flex'} fixed inset-y-0 left-0 z-30 w-60 flex-col border-r border-slate-200 bg-white lg:sticky lg:top-0 lg:h-screen`}>
          <div className="flex h-[72px] items-center gap-3 border-b border-slate-100 px-4">
            <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-teal-700 text-white shadow">
              <Icon name="bolt" size={19} />
            </div>
            <div className="min-w-0">
              <p className="truncate text-lg font-extrabold">NoticeFlow</p>
              <p className="truncate text-xs text-slate-400">{user.group_name ?? 'AI & DS Dept.'}</p>
            </div>
            <button className="ml-auto rounded-lg p-1 text-slate-400 hover:bg-slate-100 lg:hidden" onClick={() => setSideOpen(false)}>
              <Icon name="close" size={16} />
            </button>
          </div>

          <nav className="space-y-0.5 px-2.5 pt-4">
            <p className="mb-1 px-2 text-[10px] font-bold uppercase tracking-widest text-slate-400">Workspace</p>
            {NAV.map(NavBtn)}
          </nav>

          {isAdmin && (
            <nav className="mt-5 space-y-0.5 px-2.5">
              <p className="mb-1 px-2 text-[10px] font-bold uppercase tracking-widest text-slate-400">Administration</p>
              {ADMIN_NAV.map(NavBtn)}
            </nav>
          )}

          <div className="mt-auto p-3">
            <div className={`rounded-xl border p-3 ${botOnline ? 'border-emerald-100 bg-emerald-50' : 'border-slate-100 bg-slate-50'}`}>
              <div className={`flex items-center gap-2 text-sm font-semibold ${botOnline ? 'text-emerald-800' : 'text-slate-400'}`}>
                <span className={`relative size-2 rounded-full ${botOnline ? 'bg-emerald-500' : 'bg-slate-300'}`}>
                  {botOnline && <span className="absolute inset-0 animate-ping rounded-full bg-emerald-400 opacity-75" />}
                </span>
                WhatsApp Bot {botOnline ? 'Online' : 'Offline'}
              </div>
              {health?.last_synced_at && <p className={`mt-0.5 ${mono} text-slate-400`}>Synced {ago(health.last_synced_at)}</p>}
              {healthErr && <p className={`mt-0.5 ${mono} text-rose-400`}>Backend unreachable</p>}
            </div>
          </div>
        </aside>

        {sideOpen && <button aria-label="Close" className="fixed inset-0 z-20 bg-slate-900/30 lg:hidden" onClick={() => setSideOpen(false)} />}

        {/* ── main ─────────────────────────────────────────────────────────── */}
        <div className="flex min-w-0 flex-1 flex-col">

          {/* header */}
          <header className="sticky top-0 z-10 flex h-[72px] items-center gap-2 border-b border-slate-200 bg-white px-4 lg:px-6">
            <button className={`${btn} text-slate-600`} aria-label="Toggle sidebar" onClick={() => setSideOpen(s => !s)}>
              <Icon name="feed" />
            </button>

            {/* search */}
            <div className="flex min-w-0 flex-1 items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 text-slate-400 focus-within:border-teal-300 focus-within:bg-white focus-within:ring-2 focus-within:ring-teal-100">
              <Icon name="search" size={15} />
              <input ref={searchRef} aria-label="Search notices"
                placeholder="Search notices, text, sender… (Ctrl K)"
                value={searchRaw}
                onChange={e => { setSearchRaw(e.target.value); setSearchQ(e.target.value) }}
                className="min-h-11 min-w-0 flex-1 bg-transparent text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none" />
              {searchRaw
                ? <button aria-label="Clear" onClick={() => { setSearchRaw(''); setSearchQ(''); searchRef.current?.focus() }}><Icon name="close" size={13} /></button>
                : <kbd className="hidden rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs xl:block">Ctrl K</kbd>}
            </div>

            {/* bell */}
            <div className="relative">
              <button className={`${btn} relative text-slate-600`} aria-label={`${unread.length} unread`}
                aria-expanded={bellOpen} onClick={() => { setBellOpen(b => !b); setProfOpen(false) }}>
                <Icon name="bell" size={19} />
                {unread.length > 0 && <span className="absolute -right-0.5 -top-0.5 min-w-5 rounded-full bg-teal-700 px-1 text-center text-xs font-bold text-white leading-5">{unread.length > 99 ? '99+' : unread.length}</span>}
              </button>
              {bellOpen && (
                <div className={`${card} animate-[fade-in_.15s_ease] absolute right-0 top-full mt-1 w-80 max-h-[70vh] overflow-y-auto shadow-xl`}>
                  <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2">
                    <h2 className="font-semibold">Notifications</h2>
                    <button className="text-xs font-semibold text-teal-700 hover:text-teal-800" onClick={() => { markCat(); setBellOpen(false) }}>Mark all read</button>
                  </div>
                  {unread.length === 0 && <p className="p-6 text-center text-sm text-slate-400">You're all caught up.</p>}
                  {unread.slice(0, 15).map(n => (
                    <button key={n.id} className="flex w-full items-start gap-3 border-b border-slate-100 px-4 py-3 text-left last:border-0 hover:bg-slate-50"
                      onClick={() => { setBellOpen(false); openNotice(n) }}>
                      <span className="mt-1.5 size-2 shrink-0 rounded-full" style={{ background: CATS[n.ci].color }} />
                      <span className="min-w-0 flex-1">
                        <span className="line-clamp-1 text-sm font-medium">{(n.raw_text ?? n.extracted_text ?? '(media)').slice(0, 65)}</span>
                        <span className={`${mono} text-slate-400`}>{ago(n.received_at)}</span>
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* profile — real user name, role badge, group, logout */}
            <div className="relative">
              <button ref={profTrig} className={`${btn} gap-2`} aria-label="User menu" aria-expanded={profOpen}
                onClick={() => { setProfOpen(p => !p); setBellOpen(false) }}>
                <span className="grid size-8 shrink-0 place-items-center rounded-full bg-teal-100 text-sm font-bold text-teal-800">
                  {user.full_name.slice(0, 2).toUpperCase()}
                </span>
                <span className="hidden text-left lg:block">
                  <span className="block text-sm font-semibold">{user.full_name}</span>
                  <span className="block text-xs text-slate-400">{user.group_name ?? user.role}</span>
                </span>
              </button>
              {profOpen && (
                <div ref={profRef} className={`${card} animate-[fade-in_.15s_ease] absolute right-0 top-full mt-1 w-60 p-3 shadow-xl`}>
                  <div className="mb-2 flex items-center gap-2">
                    <span className="grid size-9 place-items-center rounded-full bg-teal-100 text-sm font-bold text-teal-800">
                      {user.full_name.slice(0, 2).toUpperCase()}
                    </span>
                    <div className="min-w-0">
                      <p className="truncate font-semibold">{user.full_name}</p>
                      <p className="truncate text-xs text-slate-400">{user.email}</p>
                    </div>
                  </div>
                  <div className="mb-2 flex flex-wrap gap-1.5">
                    <span className={`rounded-full px-2 py-0.5 text-xs font-bold ${isAdmin ? 'bg-teal-100 text-teal-800' : 'bg-slate-100 text-slate-600'}`}>
                      {isAdmin ? 'Admin' : 'Student'}
                    </span>
                    {user.group_name && (
                      <span className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-600">{user.group_name}</span>
                    )}
                  </div>
                  {user.roll_number && <p className="mb-1 text-xs text-slate-400">Roll: {user.roll_number}</p>}
                  {user.academic_year && <p className="mb-2 text-xs text-slate-400">Year: {user.academic_year}{user.division ? ` / Div ${user.division}` : ''}</p>}
                  <div className="border-t border-slate-100 pt-2">
                    <p className="mb-1.5 text-xs text-slate-400">{health ? '● Backend connected' : '○ No backend'}</p>
                    <button onClick={handleLogout}
                      className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm font-semibold text-rose-600 hover:bg-rose-50">
                      <Icon name="logout" size={15} /> Sign out
                    </button>
                  </div>
                </div>
              )}
            </div>
          </header>

          {/* page */}
          <main className="mx-auto w-full max-w-screen-2xl flex-1 px-4 py-6 lg:px-8">

            {/* ══ DASHBOARD ══════════════════════════════════════════════════════ */}
            {!isListing && page === 'Dashboard' && (
              <>
                <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
                  <div>
                    <p className="mb-1 text-xs font-bold uppercase tracking-widest text-teal-700">Department Workspace</p>
                    <h1 className="text-3xl font-extrabold">Welcome back, {isAdmin ? user.full_name : user.full_name} 👋</h1>
                    <p className="mt-1 text-sm text-slate-500">Here's what's happening across your department.</p>
                  </div>
                  <span className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-500">
                    {new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' })}
                  </span>
                </div>

                {sumErr && <ErrorBanner msg={sumErr} onRetry={refreshSummary} />}

                {/* KPI pills */}
                <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
                  {sumLoad && !summary
                    ? Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} cls="h-20 rounded-xl" />)
                    : ([['Published Today', today, 'feed', 1], ['Unseen', unread.length, 'bell', 4], ['Auto-Published', `${autoRatio}%`, 'bolt', 2], ['Pending Review', pending.length, 'clock', 4]] as const).map(([label, value, icon, ci], idx) => (
                      <div key={label} className={`${card} flex items-center gap-3 p-4`}>
                        <div className="grid size-10 shrink-0 place-items-center rounded-xl" style={{ background: CATS[ci as number].tint, color: CATS[ci as number].color }}>
                          <Icon name={icon} size={17} />
                        </div>
                        <div>
                          <p className="text-xs text-slate-500">{label}</p>
                          {idx === 3 && isAdmin
                            ? <button className="text-xl font-extrabold text-teal-700 hover:underline" onClick={() => go('Admin Review Queue')}>{value}</button>
                            : <p className="text-xl font-extrabold">{value}</p>}
                        </div>
                      </div>
                    ))}
                </div>

                {/* urgent */}
                {urgent && (
                  <div className="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3">
                    <Icon name="alert" size={17} cls="shrink-0 text-rose-600" />
                    <span className="rounded bg-rose-100 px-2 py-0.5 text-xs font-extrabold uppercase text-rose-700">Urgent</span>
                    <span className="min-w-0 flex-1 truncate text-sm font-semibold text-rose-900">{(urgent.raw_text ?? '').slice(0, 100)}</span>
                    <button className="shrink-0 rounded-lg bg-rose-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-rose-700" onClick={() => openNotice(urgent)}>View →</button>
                  </div>
                )}

                {/* category cards */}
                <div className="mb-3 flex items-center justify-between">
                  <h2 className="text-xl font-extrabold">Notice Categories</h2>
                  <button className={`${btn} text-teal-700`} onClick={() => go('All Notices Feed')}>View all <Icon name="arrow" size={14} /></button>
                </div>

                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {sumLoad && !summary
                    ? Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} cls="h-52 rounded-xl" />)
                    : CATS.map((c, ci) => {
                        const s   = sumFor(ci)
                        const cnt = s?.unseen_count ?? 0
                        const tot = s?.total_published ?? 0
                        return (
                          <article key={c.key} className={`${card} flex flex-col overflow-hidden transition-transform hover:-translate-y-0.5 hover:shadow-md`} style={ci === 4 ? { borderTop: `3px solid ${c.color}` } : undefined}>
                            <button className="flex w-full items-start gap-3 p-4 pb-3 text-left" onClick={() => go(`cat-${ci}`)}>
                              <span className="grid size-10 shrink-0 place-items-center rounded-xl" style={ci === 4 ? { color: c.color, background: c.tint } : { color: '#64748b', background: '#f1f5f9' }}>
                                <Icon name={c.icon} size={19} />
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className="flex flex-wrap items-center justify-between gap-1">
                                  <span className="flex items-center gap-1.5">
                                    <span className="size-2 shrink-0 rounded-full" style={{ background: c.color }} />
                                    <strong className="text-base">{c.name}</strong>
                                  </span>
                                  {cnt > 0 && (
                                    <span className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-bold text-white" style={{ background: c.color }}>
                                      <span className="relative size-1.5 rounded-full bg-current"><span className="absolute inset-0 animate-ping rounded-full bg-current opacity-75" /></span>
                                      {cnt} New
                                    </span>
                                  )}
                                </span>
                                <span className="mt-0.5 block text-sm text-slate-500">{c.desc}</span>
                              </span>
                            </button>
                            <div className="mx-4 mb-2 flex items-center justify-between border-t border-slate-100 pt-2 text-xs text-slate-400">
                              <span>{tot} published</span>
                              <span className="font-semibold tracking-wide">LATEST</span>
                            </div>
                            <div className="mx-4 mb-3 space-y-1">
                              {(s?.preview_notices ?? []).slice(0, 2).map(p => (
                                <div key={p.id} className="rounded-lg bg-slate-50 px-3 py-2 text-sm">
                                  <span className="line-clamp-1 text-slate-600">{p.raw_text?.slice(0, 65) ?? '(media)'}</span>
                                  <span className={`${mono} text-slate-400`}>{ago(p.received_at)}</span>
                                </div>
                              ))}
                              {!s && <Skeleton cls="h-16 rounded-lg" />}
                            </div>
                            <div className="flex items-center justify-between border-t border-slate-100 px-2">
                              <button className={`${btn} text-sm text-teal-700`} onClick={() => go(`cat-${ci}`)}>Open <Icon name="arrow" size={13} /></button>
                              <button className={`${btn} text-slate-400`} aria-label={`Mark ${c.name} read`} onClick={() => markCat(ci)}><Icon name="check" size={16} /></button>
                            </div>
                          </article>
                        )
                      })}
                </div>
              </>
            )}

            {/* ══ LISTING ════════════════════════════════════════════════════════ */}
            {isListing && (
              <>
                <button className={`${btn} -ml-2 mb-3 text-teal-700`} onClick={() => go('Dashboard')}>
                  Dashboard <span className="text-slate-400">/</span> {isSearch ? 'Search' : cat >= 0 ? CATS[cat].name : page}
                </button>
                <div className={`${card} mb-4 flex flex-wrap items-center justify-between gap-3 p-5`}
                  style={cat >= 0 && !isSearch ? { background: CATS[cat].tint } : {}}>
                  <div>
                    <h1 className="text-2xl font-extrabold">{isSearch ? `Results for "${searchRaw}"` : cat >= 0 ? CATS[cat].name : page}</h1>
                    <p className="mt-0.5 text-sm text-slate-500">{liveList.length} notices</p>
                  </div>
                  {cat >= 0 && !isSearch && <button className={`${btn} bg-white`} onClick={() => markCat(cat)}><Icon name="check" size={14} /> Mark all read</button>}
                </div>

                <div className="mb-4 flex flex-wrap gap-2">
                  {FILTERS.map(f => (
                    <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}
                      className={`min-h-9 rounded-lg border px-3 text-sm font-semibold transition-colors ${filter === f ? 'border-slate-900 bg-slate-900 text-white' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'}`}>{f}
                    </button>
                  ))}
                  <select aria-label="Sort" value={sort} onChange={e => setSort(e.target.value as 'newest' | 'confidence')}
                    className="ml-auto min-h-9 rounded-lg border border-slate-200 bg-white px-3 text-sm text-slate-600">
                    <option value="newest">Newest First</option>
                    <option value="confidence">Highest Confidence</option>
                  </select>
                </div>

                {notErr && !isSearch && <ErrorBanner msg={notErr} onRetry={refreshNotices} />}

                {(notLoad || searchLoad) && liveList.length === 0 && (
                  <div className="space-y-3">{Array.from({ length: 5 }).map((_, i) => (
                    <div key={i} className={`${card} p-4 space-y-3`}>
                      <Skeleton cls="h-3 w-1/4" /><Skeleton cls="h-5 w-3/4" /><Skeleton cls="h-3 w-full" />
                    </div>
                  ))}</div>
                )}

                <div className="space-y-3">
                  {liveList.map(n => (
                    <article key={n.id} className={`${card} overflow-hidden`}
                      style={!n.read ? { borderLeft: `4px solid ${CATS[n.ci].color}` } : {}}>
                      <button className="block w-full p-4 pb-2 text-left hover:bg-slate-50/80" onClick={() => openNotice(n)}>
                        <div className="mb-1.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
                          <Badge ci={1}>{groupName(n)}</Badge>
                          <span>{n.sender_name}</span>
                          <time dateTime={n.received_at} className={mono}>{new Date(parseUTC(n.received_at)).toLocaleString()}</time>
                          {!n.read && <span className="rounded-full bg-teal-100 px-2 py-0.5 text-xs font-bold text-teal-800">NEW</span>}
                          {n.is_edited && <span title={n.edited_at ? `Edited ${new Date(parseUTC(n.edited_at)).toLocaleString()}` : undefined} className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500">Edited</span>}
                          {n.pending_verification && (
                            <span title={n.verification_reason ?? undefined}
                              className="rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 text-xs font-bold text-amber-700">
                              Auto-posted • Awaiting Admin Verification
                            </span>
                          )}
                        </div>
                        <p className="line-clamp-2 text-sm font-medium">{(n.raw_text ?? n.extracted_text ?? '').slice(0, 150) || '(media notice)'}</p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5 empty:hidden"><MediaChip n={n} /></div>
                      </button>
                      {n.quoted_text && <div className="px-4"><QuotedReply text={n.quoted_text} /></div>}
                      <div className="px-4 pb-3 empty:hidden">
                        <NoticeMedia n={n} full={false}
                          onZoom={n.media_url && mediaKind(n) === 'IMAGE' ? () => setZoomSrc(n.media_url!) : undefined} />
                        {/* Download link for documents in the list view */}
                        {n.media_url && ['DOCUMENT', 'VIDEO', 'OTHER'].includes(mediaKind(n)) && (
                          <a href={n.media_url} download={n.media_filename ?? 'attachment'}
                            className={`${btn} mt-2 border border-slate-200 bg-white text-teal-700`}>
                            <Icon name="file" size={14} /> Download {n.media_filename ? `· ${fmt(n.media_size_bytes)}` : ''}
                          </a>
                        )}
                        {/* Collapsible extracted text in the list view */}
                        {n.extracted_text && (
                          <details className="mt-2 rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-sm">
                            <summary className="cursor-pointer text-xs font-semibold text-slate-500">AI Extracted Text (OCR / Vision)</summary>
                            <p className="mt-1 max-h-40 overflow-y-auto whitespace-pre-wrap text-slate-600">{n.extracted_text}</p>
                          </details>
                        )}
                      </div>
                      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 px-4 py-2">
                        <Badge ci={n.ci} />
                        {n.ci2 !== undefined && <Badge ci={n.ci2} />}
                        <span className="ml-auto">
                          <button className={`${btn} text-xs text-slate-500 hover:text-teal-700`} aria-pressed={n.saved}
                            onClick={() => toggleBm(n.id, n.saved)}>
                            <Icon name="save" size={14} />{n.saved ? 'Saved' : 'Save'}
                          </button>
                        </span>
                      </div>
                    </article>
                  ))}
                  {!notLoad && !searchLoad && liveList.length === 0 && (
                    <div className={`${card} p-10 text-center text-slate-400`}>No notices match this view.</div>
                  )}
                </div>
              </>
            )}

            {/* ══ ADMIN QUEUE ════════════════════════════════════════════════════ */}
            {!isListing && isAdmin && page === 'Admin Review Queue' && (
              <>
                <h1 className="mb-2 text-3xl font-extrabold">Admin Review Queue</h1>
                <p className="mb-4 rounded-xl border border-teal-100 bg-teal-50 px-4 py-3 text-sm text-teal-800">
                  Messages below 40% AI confidence and bypassed messages are held here.
                </p>
                {qErr && <ErrorBanner msg={qErr} onRetry={refreshQueue} />}

                <div className="grid gap-4 xl:grid-cols-[280px_1fr]">
                  <section className={`${card} h-fit p-3`}>
                    <h2 className="mb-2 px-1 font-semibold">Pending <Badge ci={4}>{pending.length}</Badge></h2>
                    {qLoad && !queueResp && <div className="space-y-2">{Array.from({ length: 3 }).map((_, i) => <Skeleton key={i} cls="h-16 rounded-lg" />)}</div>}
                    {pending.map(n => (
                      <button key={n.id} aria-pressed={reviewItem?.id === n.id}
                        className={`mt-1.5 flex w-full items-start gap-2 rounded-xl border p-3 text-left text-sm transition-colors ${reviewItem?.id === n.id ? 'border-slate-400 bg-slate-100' : 'border-slate-100 hover:bg-slate-50'}`}
                        onClick={() => setQueueSel(n.id)}>
                        <span className="min-w-0 flex-1">
                          <strong className="line-clamp-2 font-medium">{(n.raw_text ?? n.extracted_text ?? '(media)').slice(0, 55)}</strong>
                          <span className={`${mono} mt-0.5 block text-slate-400`}>{n.message_type} · {ago(n.received_at)}</span>
                        </span>
                        <span className="shrink-0 rounded-md bg-amber-50 px-1.5 py-0.5 text-xs font-bold text-amber-700">
                          {n.model_used === 'BYPASSED' ? 'BYP' : `${n.top_confidence.toFixed(0)}%`}
                        </span>
                      </button>
                    ))}
                    {!qLoad && pending.length === 0 && <p className="p-4 text-center text-sm text-slate-400">Queue is clear ✓</p>}
                  </section>

                  {reviewItem ? (
                    <section className={`${card} space-y-5 p-5`}>
                      <div>
                        <p className="mb-1 text-xs font-bold uppercase tracking-widest text-teal-700">Original Message</p>
                        <p className="mt-2 text-sm leading-relaxed">{reviewItem.raw_text ?? '(no caption)'}</p>
                        {reviewItem.is_edited && <span className="mt-1 inline-block rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-500">Edited</span>}
                        <QuotedReply text={reviewItem.quoted_text} />
                      </div>
                      <div className="grid gap-4 md:grid-cols-2">
                        <NoticeMedia n={reviewItem} full
                          onZoom={reviewItem.media_url && mediaKind(reviewItem) === 'IMAGE' ? () => setZoomSrc(reviewItem.media_url!) : undefined} />
                        {reviewItem.extracted_text && (
                          <details className="rounded-xl border border-slate-200 bg-slate-50 px-3">
                            <summary className="cursor-pointer select-none py-3 text-sm font-semibold">Extracted Text (OCR)</summary>
                            <p className="pb-3 text-sm">{reviewItem.extracted_text}</p>
                          </details>
                        )}
                      </div>
                      <div className={`${card} p-4`}>
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                          <h3 className="font-semibold">AI Diagnostics</h3>
                          <span className="rounded-full border border-slate-200 px-2 py-0.5 text-xs text-slate-500">{MODEL_LABEL[reviewItem.model_used] ?? reviewItem.model_used}</span>
                        </div>
                        {reviewItem.model_used === 'BYPASSED' || !reviewItem.model_probabilities ? (
                          <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                            <strong className="mb-1 block">ML Bypassed — Manual Review Required</strong>
                            <p>{reviewItem.routing_reason ?? 'The classifier skipped this message.'}</p>
                          </div>
                        ) : (
                          <>
                            <p className="mb-3 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
                              {reviewItem.routing_reason ?? `Top score ${reviewItem.top_confidence.toFixed(1)}% — below 40% threshold.`}
                            </p>
                            <ConfBars probs={reviewItem.model_probabilities} />
                          </>
                        )}
                      </div>
                      <div>
                        <h3 className="mb-1 font-semibold">Assign Categories</h3>
                        <p className="mb-3 text-sm text-slate-500">
                          {reviewItem.model_used === 'BYPASSED' ? 'Choose where this notice should appear.' : `AI suggestion: ${CATS[reviewItem.ci].name}`}
                        </p>
                        <CategoryPicker value={assign} onChange={setAssign} />
                      </div>
                      {reviewItem.pending_verification && (
                        <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm">
                          <p className="font-bold text-amber-800">Auto-posted • Awaiting Admin Verification</p>
                          <p className="mt-0.5 text-amber-700">{reviewItem.verification_reason}</p>
                          <div className="mt-2 flex flex-wrap gap-2">
                            <button className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                              onClick={() => confirmSlaNotice(reviewItem)}>Confirm</button>
                            <button className={`${btn} border border-slate-200 text-xs`}
                              onClick={() => recategorizeSlaNotice(reviewItem)}>
                              Recategorize → {CATS[assign.p].name}{assign.s !== undefined ? ` + ${CATS[assign.s].name}` : ''}
                            </button>
                            <button className={`${btn} border border-rose-200 text-xs text-rose-700 hover:bg-rose-50`}
                              onClick={() => permanentlyDelete(reviewItem)}>Remove</button>
                          </div>
                          <p className="mt-2 text-xs text-amber-600">Use the Assign Categories picker above, then Recategorize.</p>
                        </div>
                      )}
                      <div className="flex flex-wrap gap-2">
                        <button className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700"
                          onClick={() => decide(reviewItem, 'approve')}>
                          <Icon name="check" size={14} /> Approve &amp; Publish
                        </button>
                        <button className={`${btn} border border-rose-200 text-rose-700 hover:bg-rose-50`} onClick={() => decide(reviewItem, 'reject')}>Reject</button>
                        <button className={`${btn} border border-slate-200`} onClick={() => decide(reviewItem, 'archive')}>Archive</button>
                        <button className={`${btn} border border-rose-200 text-rose-700 hover:bg-rose-50`}
                          onClick={() => permanentlyDelete(reviewItem)}>Delete permanently</button>
                      </div>
                    </section>
                  ) : (
                    !qLoad && <div className={`${card} flex items-center justify-center p-10 text-slate-400`}>Select a notice from the queue.</div>
                  )}
                </div>
              </>
            )}

            {/* ══ GROUP STUDENTS ══════════════════════════════════════════════════ */}
            {!isListing && isAdmin && page === 'Group Students' && tok && (
              <StudentsPanel token={tok} user={user} onTell={tell} />
            )}

            {/* ══ REJECTED & ARCHIVED ════════════════════════════════════════════ */}
            {!isListing && isAdmin && page === 'Rejected & Archived' && (
              <ArchivePanel notices={archived} onDelete={permanentlyDelete} onRestore={async n => {
                try {
                  await reviewNotice(n.id, 'approve', user.full_name, [CATS[n.ci].key], tok)
                  tell('Restored & published')
                  refreshArchive(); refreshNotices(); refreshSummary()
                } catch (e) { tell(e instanceof Error ? e.message : 'Error', true) }
              }} />
            )}

            {/* ══ ANALYTICS ══════════════════════════════════════════════════════ */}
            {!isListing && isAdmin && page === 'Routing Analytics' && (
              <>
                <div className="mb-6 flex items-center justify-between">
                  <h1 className="text-3xl font-extrabold">Routing Analytics</h1>
                  <button className={`${btn} border border-slate-200`} onClick={refreshAnalytics}><Icon name="refresh" size={14} /> Refresh</button>
                </div>
                {analyticsLoad && !ana && (
                  <div className="grid gap-4 lg:grid-cols-2">{Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} cls="h-56 rounded-xl" />)}</div>
                )}
                {ana && (
                  <div className="grid gap-4 lg:grid-cols-2">
                    <section className={`${card} p-5`}>
                      <h2 className="mb-4 font-semibold">Published by Category</h2>
                      <div className="space-y-2">{catBars.map(([label, v]) => <ABar key={label} label={label} value={v} max={Math.max(1, ...catBars.map(([, x]) => x))} color="#5046e5" />)}</div>
                    </section>
                    <section className={`${card} p-5`}>
                      <h2 className="mb-4 font-semibold">Routing Pipeline</h2>
                      <div className="space-y-2">
                        {[['Semantic Text', 'SEMANTIC_TEXT', '#059669'], ['OCR Pipeline', 'OCR_PIPELINE', '#0891b2'], ['Hybrid', 'HYBRID', '#7c3aed'], ['Bypassed', 'BYPASSED', '#dc2626']].map(([label, key, color]) => (
                          <ABar key={key} label={label} value={ana.by_pipeline[key] ?? 0} max={pipeMax} color={color} />
                        ))}
                      </div>
                      <div className="mt-4 space-y-1 border-t border-slate-100 pt-4 text-sm">
                        <div className="flex justify-between"><span>Auto-Published</span><strong>{ana.auto_published}</strong></div>
                        <div className="flex justify-between"><span>Admin Reviewed &amp; Published</span><strong>{ana.admin_reviewed}</strong></div>
                        <div className="flex justify-between text-slate-400"><span>Auto-publish rate</span><span>{ana.auto_published + ana.admin_reviewed > 0 ? `${Math.round((ana.auto_published / (ana.auto_published + ana.admin_reviewed)) * 100)}%` : '—'}</span></div>
                      </div>
                    </section>
                    <section className={`${card} p-5`}>
                      <h2 className="mb-2 font-semibold">Today's Activity</h2>
                      <div className="text-5xl font-extrabold text-teal-700">{ana.published_today}</div>
                      <p className="mt-1 text-sm text-slate-500">notices published today</p>
                    </section>
                    <section className={`${card} p-5`}>
                      <h2 className="mb-2 font-semibold">Total Processed</h2>
                      <div className="text-5xl font-extrabold text-slate-700">{ana.total_notices}</div>
                      <p className="mt-1 text-sm text-slate-500">notices in database</p>
                    </section>
                  </div>
                )}
              </>
            )}

            <footer className="mt-8 flex items-center justify-between border-t border-slate-200 py-4 text-xs text-slate-400">
              <span>NoticeFlow · AI &amp; DS Department</span>
              <span>{health ? '● Live backend' : '○ No backend — start FastAPI first'}</span>
            </footer>
          </main>
        </div>
      </div>

      {/* ── notice detail drawer ──────────────────────────────────────────────── */}
      <dialog ref={dialogRef} aria-labelledby="notice-title"
        onCancel={e => { e.preventDefault(); setDetailId(undefined) }}
        onClick={e => { if (e.target === e.currentTarget) setDetailId(undefined) }}
        className="fixed inset-y-0 left-auto right-0 m-0 h-dvh w-full max-w-[600px] overflow-y-auto bg-white p-0 shadow-2xl open:animate-[slide-in_.2s_ease-out]">
        {detailItem && (
          <div className="flex h-full flex-col">
            <div className="sticky top-0 z-10 flex items-center justify-between border-b border-slate-200 bg-white px-5 py-3">
              <span className="font-semibold text-slate-700">Notice details</span>
              <button className={`${btn} text-slate-500`} aria-label="Close" onClick={() => setDetailId(undefined)}><Icon name="close" /></button>
            </div>
            <div className="flex-1 space-y-5 overflow-y-auto p-5">
              <div className="flex flex-wrap items-center gap-2">
                <Badge ci={1}>{groupName(detailItem)}</Badge>
                <span className="text-sm text-slate-500">{detailItem.sender_name}</span>
                {detailItem.is_edited && (
                  <span title={detailItem.edited_at ? `Edited ${new Date(parseUTC(detailItem.edited_at)).toLocaleString()}` : undefined}
                    className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500">Edited</span>
                )}
              </div>
              <h2 id="notice-title" className="text-2xl font-extrabold leading-tight">
                {(detailItem.raw_text ?? detailItem.extracted_text ?? '').slice(0, 140) || '(media notice)'}
              </h2>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <time className={`${mono} text-slate-400`} dateTime={detailItem.received_at}>{new Date(parseUTC(detailItem.received_at)).toLocaleString()}</time>
                <button className={`${btn} border border-slate-200 text-xs`} onClick={() => setRead(detailItem.id, !detailItem.read)}>
                  {detailItem.read ? 'Mark Unread' : 'Mark Read'}
                </button>
              </div>
              <div className="flex flex-wrap gap-2">
                <Badge ci={detailItem.ci}>Primary · {CATS[detailItem.ci].name}</Badge>
                {detailItem.ci2 !== undefined && <Badge ci={detailItem.ci2}>Secondary · {CATS[detailItem.ci2].name}</Badge>}
                <span className="inline-flex items-center rounded-full border border-slate-200 px-2 py-0.5 text-xs font-semibold text-slate-500">
                  {detailItem.reviewed_by ? '✓ Admin Verified' : `AI ${detailItem.top_confidence.toFixed(1)}%`}
                </span>
                <span className="inline-flex items-center rounded-full border border-slate-200 px-2 py-0.5 text-xs font-semibold text-slate-400">
                  {MODEL_LABEL[detailItem.model_used] ?? detailItem.model_used}
                </span>
                <MediaChip n={detailItem} />
              </div>
              <QuotedReply text={detailItem.quoted_text} />
              {detailItem.raw_text && (
                <p className="whitespace-pre-wrap break-words text-sm leading-7 text-slate-800">
                  {detailItem.raw_text.split(/(https?:\/\/\S+)/g).map((part, i) =>
                    i % 2 === 1 ? <a key={i} href={part} target="_blank" rel="noreferrer" className="text-teal-700 underline">{part}</a> : part
                  )}
                </p>
              )}
              <NoticeMedia n={detailItem} full
                onZoom={detailItem.media_url && mediaKind(detailItem) === 'IMAGE' ? () => setZoomSrc(detailItem.media_url!) : undefined} />
              {detailItem.extracted_text && (
                <details className="rounded-xl border border-slate-200 bg-slate-50 px-3">
                  <summary className="cursor-pointer select-none py-3 text-sm font-semibold">AI Extracted Text (OCR / Vision)</summary>
                  <p className="pb-3 text-sm">{detailItem.extracted_text}</p>
                </details>
              )}
              <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-4">
                <button className={`${btn} border border-slate-200 text-xs`}
                  onClick={() => navigator.clipboard.writeText(detailItem.raw_text ?? '').then(() => tell('Copied')).catch(() => tell('Clipboard unavailable', true))}>
                  Copy text
                </button>
                <button className={`${btn} border border-slate-200 text-xs`} aria-pressed={detailItem.saved} onClick={() => toggleBm(detailItem.id, detailItem.saved)}>
                  <Icon name="save" size={13} />{detailItem.saved ? 'Bookmarked' : 'Bookmark'}
                </button>
                {isAdmin && (
                  <>
                    <button className={`${btn} border border-slate-200 text-xs`} onClick={() => decide(detailItem, 'archive')}>Archive</button>
                    <button className={`${btn} border border-rose-200 text-xs text-rose-700 hover:bg-rose-50`}
                      onClick={() => permanentlyDelete(detailItem)}>Delete permanently</button>
                  </>
                )}
              </div>
              {toast && <div role="status" className={`rounded-xl px-4 py-3 text-sm font-medium text-white ${toast.err ? 'bg-rose-600' : 'bg-slate-800'}`}>{toast.text}</div>}
            </div>
          </div>
        )}
      </dialog>

      {/* global toast */}
      {toast && !detailItem && (
        <div role="status" aria-live="polite"
          className={`animate-[fade-in_.15s_ease] fixed bottom-5 right-5 z-40 flex max-w-sm items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-white shadow-xl ${toast.err ? 'bg-rose-600' : 'bg-slate-800'}`}>
          <Icon name={toast.err ? 'alert' : 'check'} size={15} />{toast.text}
          <button aria-label="Dismiss" className="ml-1 opacity-70 hover:opacity-100" onClick={() => setToast(undefined)}>
            <Icon name="close" size={13} />
          </button>
        </div>
      )}
    </div>
  )
}
