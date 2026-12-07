/**
 * NoticeFlow Dashboard — App.tsx
 * ================================
 * Complete React frontend wired to the live FastAPI /api endpoints.
 *
 * Features:
 * - 15-second auto-poll (paused when tab is hidden)
 * - Optimistic read / bookmark mutations
 * - Debounced search (300 ms) → GET /api/notices/search
 * - Full multi-modal media rendering (images with zoom, video, audio, polls)
 * - WhatsApp-style quoted-reply block
 * - Edited badge with tooltip
 * - Admin queue with bypassed card, duplicate-category guard
 * - Routing analytics charts
 * - Loading skeletons, error retry banners, toast notifications
 * - Stable user_id persisted in localStorage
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
  useSearch,
  USER_ID,
} from './hooks/useApi'
import {
  fetchAdminNotices,
  markAllRead,
  reviewNotice,
  setAdminKey,
} from './api/client'
import type {
  CategorySummary,
  ModelUsed,
  Notice as ApiNotice,
} from './api/client'

// ── SVG icon atlas ─────────────────────────────────────────────────────────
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
  mic:      'M9 2h6v13H9z M5 10v2a7 7 0 0 0 14 0v-2M12 19v4m-4 0h8',
  play:     'm8 4 13 8-13 8z',
  zoom:     'M11 3a8 8 0 1 0 0 16 8 8 0 0 0 0-16zm0 0v8m-4-4h8M21 21l-4.35-4.35',
  key:      'M21 2l-2 2m-7.61 7.61a5.5 5.5 0 1 1-7.78 7.78 5.5 5.5 0 0 1 7.77-7.77zm0 0L15.5 7.5m0 0 3 3L22 7l-3-3m-3.5 3.5L19 4',
}

function Icon({ name, size = 18, className = '' }: { name: string; size?: number; className?: string }) {
  return (
    <svg
      width={size} height={size} viewBox="0 0 24 24"
      fill="none" stroke="currentColor" strokeWidth="1.75"
      strokeLinecap="round" strokeLinejoin="round"
      aria-hidden="true" className={`shrink-0 ${className}`}
    >
      <path d={PATHS[name] ?? PATHS.file} />
    </svg>
  )
}

// ── Category metadata ──────────────────────────────────────────────────────
const CATS = [
  ['Academics',      'Exams, classes & coursework',         'book',     '#4338ca', '#eef2ff', '#c7d2fe'],
  ['Careers',        'Internships, placements & drives',    'case',     '#047857', '#ecfdf5', '#a7f3d0'],
  ['Events',         'Hackathons, workshops & campus life', 'calendar', '#6d28d9', '#f5f3ff', '#ddd6fe'],
  ['Administration', 'Fees, forms & official circulars',    'building', '#1d4ed8', '#eff6ff', '#bfdbfe'],
  ['Urgent Action',  'Time-sensitive notices & deadlines',  'alert',    '#be123c', '#fff1f2', '#fecdd3'],
  ['Other',          'General updates & announcements',     'chat',     '#475569', '#f1f5f9', '#cbd5e1'],
] as const

type CatTuple = typeof CATS[number]

const CAT_INDEX: Record<string, number> = {
  ACADEMICS: 0, CAREERS: 1, EVENTS: 2, ADMINISTRATION: 3, URGENT_ACTION: 4, OTHER: 5,
}

const MODEL_LABEL: Partial<Record<ModelUsed, string>> = {
  SEMANTIC_TEXT:   'Semantic Text',
  OCR_PIPELINE:    'OCR Pipeline',
  HYBRID:          'Hybrid',
  BYPASSED:        'Bypassed',
  SVM_TEXT:        'Semantic Text',
  VISION_LAYOUTLM: 'OCR Pipeline',
  OCR_FALLBACK:    'OCR Pipeline',
}

// ── UI-enriched notice type ────────────────────────────────────────────────
type UINotice = ApiNotice & {
  ci:  number          // primary category index 0–5
  ci2: number | undefined  // secondary
  read:   boolean
  saved:  boolean
}

function toUI(
  n: ApiNotice,
  reads: Record<number, boolean>,
  bookmarks: Record<number, boolean>,
): UINotice {
  const primary   = n.categories.find(c => c.is_primary)
  const secondary = n.categories.find(c => !c.is_primary)
  return {
    ...n,
    ci:   primary   ? (CAT_INDEX[primary.name]   ?? 5) : 5,
    ci2:  secondary ? (CAT_INDEX[secondary.name] ?? undefined) : undefined,
    read:  reads[n.id]     !== undefined ? reads[n.id]     : (n.is_read      ?? false),
    saved: bookmarks[n.id] !== undefined ? bookmarks[n.id] : (n.is_bookmarked ?? false),
  }
}

// ── Shared style tokens ────────────────────────────────────────────────────
const card   = 'rounded-xl border border-slate-200 bg-white shadow-sm'
const btn    = 'inline-flex min-h-11 items-center justify-center gap-2 rounded-lg px-3 text-sm font-semibold transition-colors hover:bg-slate-100 focus-visible:outline-2 focus-visible:outline-indigo-500'
const mono   = 'font-mono text-xs'

// ── Helpers ────────────────────────────────────────────────────────────────
function ago(ts: string | number): string {
  const ms = typeof ts === 'number' ? ts : new Date(ts).getTime()
  const m  = Math.max(0, Math.floor((Date.now() - ms) / 60_000))
  if (m < 1)    return 'Just now'
  if (m < 60)   return `${m}m ago`
  if (m < 1440) return `${Math.floor(m / 60)}h ago`
  return `${Math.floor(m / 1440)}d ago`
}

function fmtSize(bytes: number | null | undefined): string {
  if (!bytes) return ''
  if (bytes >= 1e6) return `${(bytes / 1e6).toFixed(1)} MB`
  if (bytes >= 1e3) return `${Math.round(bytes / 1e3)} KB`
  return `${bytes} B`
}

type MediaKind = 'TEXT' | 'IMAGE' | 'DOCUMENT' | 'VIDEO' | 'AUDIO' | 'POLL' | 'OTHER'

function mediaKind(n: UINotice): MediaKind {
  if (n.message_type !== 'MIXED') return n.message_type as MediaKind
  const file = (n.media_filename ?? n.media_path ?? '').split(/[?#]/)[0]
  if (/\.(mp4|webm|mov|m4v|3gp)$/i.test(file))           return 'VIDEO'
  if (/\.(mp3|ogg|opus|wav|m4a|aac)$/i.test(file))        return 'AUDIO'
  if (/\.(pdf|docx|pptx|xlsx|csv|sql|zip|txt)$/i.test(file)) return 'DOCUMENT'
  return 'IMAGE'
}

// ── Badge ──────────────────────────────────────────────────────────────────
function Badge({
  ci,
  children,
  className = '',
}: { ci: number; children?: React.ReactNode; className?: string }) {
  const c = CATS[ci] as CatTuple
  return (
    <span
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold ${className}`}
      style={{ color: c[3], background: c[4] }}
    >
      {children ?? c[0]}
    </span>
  )
}

// ── Skeleton ───────────────────────────────────────────────────────────────
function Skeleton({ className = '' }: { className?: string }) {
  return <div className={`animate-pulse rounded bg-slate-100 ${className}`} />
}

function CardSkeleton() {
  return (
    <div className={`${card} p-4 space-y-3`}>
      <Skeleton className="h-4 w-1/3" />
      <Skeleton className="h-5 w-3/4" />
      <Skeleton className="h-3 w-full" />
      <Skeleton className="h-3 w-2/3" />
    </div>
  )
}

// ── Error retry banner ─────────────────────────────────────────────────────
function ErrorBanner({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="flex items-center gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-800">
      <Icon name="alert" size={16} className="shrink-0 text-rose-600" />
      <span className="flex-1">Could not reach the backend: {message}</span>
      <button
        onClick={onRetry}
        className="inline-flex items-center gap-1 rounded-lg bg-rose-100 px-3 py-1.5 text-xs font-semibold hover:bg-rose-200"
      >
        <Icon name="refresh" size={14} /> Retry
      </button>
    </div>
  )
}

// ── MediaChip ──────────────────────────────────────────────────────────────
function MediaChip({ n }: { n: UINotice }) {
  const k = mediaKind(n)
  if (k === 'TEXT') return null
  const label =
    n.message_type === 'MIXED'
      ? k === 'VIDEO' ? 'TEXT+VID' : k === 'IMAGE' ? 'TEXT+IMG' : k
      : k === 'IMAGE' ? 'IMG'
      : k === 'DOCUMENT' ? (n.media_filename?.split('.').pop()?.toUpperCase() ?? 'DOC')
      : k
  return (
    <span className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs font-semibold text-slate-700">
      {k === 'AUDIO' && <Icon name="mic" size={12} />}
      {k === 'VIDEO' && <Icon name="play" size={12} />}
      {label}
    </span>
  )
}

// ── Quoted reply block ─────────────────────────────────────────────────────
function QuotedReply({ text }: { text: string | null }) {
  if (!text) return null
  return (
    <blockquote className="my-2 rounded-r-lg border-l-2 border-indigo-400 bg-indigo-50 px-3 py-2 text-sm text-slate-700">
      <strong className="mb-1 block text-xs font-bold uppercase tracking-wide text-indigo-600">
        Quoted message
      </strong>
      {text}
    </blockquote>
  )
}

// ── NoticeMedia ────────────────────────────────────────────────────────────
function NoticeMedia({
  n,
  full,
  onZoom,
}: { n: UINotice; full: boolean; onZoom?: () => void }) {
  const [failed, setFailed] = useState(false)
  const k    = mediaKind(n)
  const src  = n.media_url ?? null
  const size = fmtSize(n.media_size_bytes)
  const name = n.media_filename ?? 'attachment'
  const box  = `${card} p-3 text-sm text-slate-700`

  if (k === 'TEXT') return null

  if (k === 'POLL') {
    return (
      <div className={box}>
        <div className="flex items-center gap-2 font-semibold">
          <Icon name="chart" size={16} /> WhatsApp poll
        </div>
        <p className="mt-1 text-slate-500">View original poll in WhatsApp.</p>
      </div>
    )
  }

  if (k === 'VIDEO') {
    // Bandwidth-skipped: media_url is null but we know the file
    if (!src) {
      return (
        <div className={`rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm`}>
          <div className="flex items-start gap-2 text-amber-800">
            <Icon name="alert" size={16} className="mt-0.5 shrink-0" />
            <div>
              <p className="font-semibold">{name}{size ? ` · ${size}` : ''}</p>
              <p className="mt-1 text-amber-700">
                {(n.media_size_bytes ?? 0) > 10_000_000
                  ? 'Video not downloaded to save bandwidth — view original in WhatsApp.'
                  : 'Video unavailable — view original in WhatsApp.'}
              </p>
            </div>
          </div>
        </div>
      )
    }
    if (!full) {
      return (
        <button
          onClick={onZoom}
          aria-label={`Play video: ${name}`}
          className="relative grid aspect-video w-full max-w-sm place-items-center overflow-hidden rounded-xl bg-slate-900 text-white hover:opacity-90"
        >
          <span className="relative grid size-12 place-items-center rounded-full bg-slate-950/80">
            <Icon name="play" size={20} className="text-white" />
          </span>
          {size && (
            <span className="absolute bottom-2 right-2 rounded bg-slate-950 px-2 py-0.5 text-xs">
              {size}
            </span>
          )}
        </button>
      )
    }
    return (
      <div className="space-y-2">
        {failed
          ? <p className="text-sm text-slate-500">Video preview unavailable.</p>
          : <video
              controls preload="metadata" src={src}
              onError={() => setFailed(true)}
              className="aspect-video w-full rounded-xl bg-slate-900"
            />}
        <a href={src} download={name} className={`${btn} border border-slate-200 bg-white text-indigo-700`}>
          Download Video
        </a>
      </div>
    )
  }

  if (k === 'AUDIO') {
    return (
      <div className={`${box} space-y-2`}>
        <div className="flex items-center gap-2 font-semibold">
          <Icon name="mic" size={16} /> {name}{size ? ` · ${size}` : ''}
        </div>
        {full && src && (
          failed
            ? <p className="text-sm text-slate-500">Audio unavailable.</p>
            : <audio controls preload="metadata" src={src} onError={() => setFailed(true)} className="w-full" />
        )}
        {!full && <p className="text-xs text-slate-500">Open notice to play audio.</p>}
      </div>
    )
  }

  if (k === 'DOCUMENT') {
    return (
      <div className={box}>
        <div className="flex flex-wrap items-center gap-2">
          <Icon name="file" size={16} />
          <span className="min-w-0 break-all font-semibold">
            {name}{size ? ` · ${size}` : ''}
          </span>
          {full && src && (
            <a href={src} download={name} className={`${btn} border border-slate-200 bg-white text-indigo-700`}>
              Download
            </a>
          )}
        </div>
        {!src && <p className="mt-2 text-xs text-slate-500">Attachment unavailable.</p>}
      </div>
    )
  }

  if (k === 'IMAGE') {
    if (!src || failed) return <div className={box}>Image unavailable.</div>
    return (
      <div className="relative">
        <img
          src={src}
          alt={n.raw_text ?? 'Notice image'}
          loading="lazy"
          onError={() => setFailed(true)}
          className="max-h-72 w-full max-w-sm rounded-xl object-contain"
        />
        {onZoom && (
          <button
            onClick={onZoom}
            aria-label="Zoom image"
            className="absolute right-2 top-2 grid size-8 place-items-center rounded-lg bg-slate-900/70 text-white hover:bg-slate-900"
          >
            <Icon name="zoom" size={15} />
          </button>
        )}
      </div>
    )
  }

  return (
    <div className={box}>
      <div className="flex items-center gap-2"><Icon name="file" size={16} /> {name}</div>
      {full && src && (
        <a href={src} download={name} className={`${btn} mt-2 border border-slate-200 bg-white text-indigo-700`}>
          Download
        </a>
      )}
    </div>
  )
}

// ── Extracted text collapsible ─────────────────────────────────────────────
function ExtractedText({ text }: { text: string | null }) {
  if (!text) return null
  return (
    <details className="rounded-xl border border-slate-200 bg-slate-50 px-3">
      <summary className="cursor-pointer select-none py-3 text-sm font-semibold">
        AI Extracted Text (OCR / Vision)
      </summary>
      <p className="pb-3 text-sm leading-relaxed text-slate-700">{text}</p>
    </details>
  )
}

// ── Category picker ────────────────────────────────────────────────────────
function CategoryPicker({
  value,
  onChange,
}: { value: { p: number; s?: number }; onChange: (v: { p: number; s?: number }) => void }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {(['p', 's'] as const).map(key => (
        <label key={key} className="grid gap-1 text-sm font-semibold">
          {key === 'p' ? '★ Primary' : 'Secondary (optional)'}
          <select
            className="min-h-11 rounded-lg border border-slate-300 bg-white px-3 text-sm"
            value={value[key] ?? ''}
            onChange={e => {
              const v = e.target.value === '' ? undefined : Number(e.target.value)
              if (key === 'p') {
                onChange({ p: v as number, s: value.s === v ? undefined : value.s })
              } else {
                onChange({ ...value, s: v })
              }
            }}
          >
            {key === 's' && <option value="">None</option>}
            {CATS.map(([label], i) => {
              // Disable selected primary in secondary dropdown
              const disabled = key === 's' && value.p === i
              return (
                <option key={label} value={i} disabled={disabled}>
                  {label}
                </option>
              )
            })}
          </select>
        </label>
      ))}
    </div>
  )
}

// ── Confidence bar chart ───────────────────────────────────────────────────
function ConfidenceBars({ probs }: { probs: Record<string, number> }) {
  return (
    <div className="space-y-1.5">
      {CATS.map(([label, , , color], i) => {
        const key = Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === i) ?? ''
        const val = probs[key] ?? 0
        return (
          <div key={label} className="grid grid-cols-[minmax(80px,110px)_1fr_36px] items-center gap-2 text-sm">
            <span className="truncate text-slate-600">{label}</span>
            <div className="h-2 overflow-hidden rounded-full bg-slate-100">
              <div
                className="h-full rounded-full transition-all duration-300"
                style={{ width: `${Math.min(val, 100)}%`, background: color }}
              />
            </div>
            <span className={`${mono} text-right text-slate-500`}>{val.toFixed(1)}%</span>
          </div>
        )
      })}
    </div>
  )
}

// ── Analytics bar chart ────────────────────────────────────────────────────
function AnalyticsBars({
  values,
  max,
  color = '#5046e5',
}: { values: [string, number][]; max?: number; color?: string }) {
  const m = max ?? Math.max(1, ...values.map(([, v]) => v))
  return (
    <div className="space-y-2">
      {values.map(([label, val]) => (
        <div key={label} className="grid grid-cols-[minmax(110px,150px)_1fr_40px] items-center gap-2 text-sm">
          <span className="truncate">{label}</span>
          <div className="h-2 overflow-hidden rounded-full bg-slate-100">
            <div
              className="h-full rounded-full transition-all duration-300"
              style={{ width: `${(val / m) * 100}%`, background: color }}
            />
          </div>
          <span className={`${mono} text-right text-slate-500`}>{val}</span>
        </div>
      ))}
    </div>
  )
}

// ── Toast ──────────────────────────────────────────────────────────────────
interface ToastState { text: string; kind?: 'ok' | 'err' }

// ── Zoom lightbox ──────────────────────────────────────────────────────────
function ZoomLightbox({ src, alt, onClose }: { src: string; alt: string; onClose: () => void }) {
  useEffect(() => {
    const h = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [onClose])
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4"
      onClick={onClose}
    >
      <img
        src={src}
        alt={alt}
        onClick={e => e.stopPropagation()}
        className="max-h-[90vh] max-w-[90vw] rounded-xl object-contain shadow-2xl"
      />
      <button
        onClick={onClose}
        aria-label="Close zoom"
        className="absolute right-4 top-4 grid size-10 place-items-center rounded-full bg-slate-800 text-white hover:bg-slate-700"
      >
        <Icon name="close" size={18} />
      </button>
    </div>
  )
}

// ── Main App ───────────────────────────────────────────────────────────────
export default function App() {
  // ── UI state ────────────────────────────────────────────────────────────
  const [page,       setPage]       = useState('Dashboard')
  const [admin,      setAdmin]      = useState(false)
  const [sideOpen,   setSideOpen]   = useState(false)
  const [searchRaw,  setSearchRaw]  = useState('')
  const [searchQ,    setSearchQ]    = useState('')          // debounced
  const [filter,     setFilter]     = useState('All')
  const [sort,       setSort]       = useState<'newest' | 'confidence'>('newest')
  const [bellOpen,   setBellOpen]   = useState(false)
  const [profOpen,   setProfOpen]   = useState(false)
  const [detailId,   setDetailId]   = useState<number | undefined>()
  const [zoomSrc,    setZoomSrc]    = useState<string | undefined>()
  const [queueSel,   setQueueSel]   = useState<number | undefined>()
  const [assignment, setAssignment] = useState<{ p: number; s?: number }>({ p: 2 })
  const [toast,      setToast]      = useState<ToastState | undefined>()
  const [adminKeyPrompt, setAdminKeyPrompt] = useState(false)
  const [adminKeyInput,  setAdminKeyInput]  = useState('')

  const dialogRef  = useRef<HTMLDialogElement>(null)
  const searchRef  = useRef<HTMLInputElement>(null)
  const profRef    = useRef<HTMLDivElement>(null)
  const profTrigRef = useRef<HTMLButtonElement>(null)
  const toastTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const debounceTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  // ── Derived routing ──────────────────────────────────────────────────────
  const cat     = page.startsWith('cat-') ? Number(page.slice(4)) : -1
  const catKey  = cat >= 0 ? (Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === cat)) : undefined
  const isSearch   = searchQ.trim().length > 0
  const isListing  = isSearch || cat >= 0 || page === 'All Notices Feed' || page === 'Saved / Bookmarked'

  // ── API hooks ────────────────────────────────────────────────────────────
  const { data: health, error: healthErr, refresh: refreshHealth } = useHealth(30_000)

  const {
    data: summary, loading: summaryLoading,
    error: summaryErr, refresh: refreshSummary,
  } = useCategoriesSummary(USER_ID, 15_000)

  const { reads, bookmarks, setRead, toggleBm, bulkMarkRead } = useReadBookmarkState(USER_ID)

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
      sort,
      user_id:         USER_ID,
      limit:           100,
    }
  }, [catKey, filter, sort, page])

  const {
    data: noticesData, loading: noticesLoading,
    error: noticesErr, refresh: refreshNotices,
  } = useNotices(noticeParams, 15_000)

  const { data: searchData, loading: searchLoading } = useSearch(searchQ, USER_ID, 100)

  const {
    data: queueData, loading: queueLoading,
    error: queueErr, refresh: refreshQueue,
  } = useAdminQueue(admin ? 15_000 : 0)

  const {
    data: archiveData, loading: archiveLoading,
    refresh: refreshArchive,
  } = useAdminArchive()

  const { data: analytics, loading: analyticsLoading, refresh: refreshAnalytics } = useAnalytics()

  // ── Derived lists ────────────────────────────────────────────────────────
  const toUIList = useCallback(
    (notices: ApiNotice[] = []) => notices.map(n => toUI(n, reads, bookmarks)),
    [reads, bookmarks],
  )

  const liveList = useMemo(
    () => toUIList(isSearch ? (searchData?.notices ?? []) : (noticesData?.notices ?? [])),
    [toUIList, isSearch, searchData, noticesData],
  )

  const allPublished = useMemo(
    () => toUIList(noticesData?.notices ?? []).filter(n => n.status === 'PUBLISHED'),
    [toUIList, noticesData],
  )

  const unread  = allPublished.filter(n => !n.read)
  const pending = toUIList(queueData?.notices ?? [])
  const archived = toUIList(archiveData?.notices ?? [])

  const reviewItem = queueSel !== undefined
    ? pending.find(n => n.id === queueSel) ?? pending[0]
    : pending[0]

  const detailNotice = detailId !== undefined
    ? liveList.find(n => n.id === detailId) ?? pending.find(n => n.id === detailId)
    : undefined

  const botOnline = health?.bot_online ?? false
  const urgent    = unread.find(n => n.ci === 4) ?? unread.find(n => n.ci2 === 4)

  // ── Stats ────────────────────────────────────────────────────────────────
  const publishedToday = allPublished.filter(n => {
    return new Date(n.received_at).toDateString() === new Date().toDateString()
  }).length
  const autoPublished = allPublished.filter(n => !n.reviewed_by).length
  const autoRatio     = allPublished.length ? Math.round((autoPublished / allPublished.length) * 100) : 0

  // ── Toast ────────────────────────────────────────────────────────────────
  function tell(text: string, kind: 'ok' | 'err' = 'ok') {
    clearTimeout(toastTimer.current)
    setToast({ text, kind })
    toastTimer.current = setTimeout(() => setToast(undefined), 5000)
  }

  // ── Debounced search ─────────────────────────────────────────────────────
  function handleSearchChange(val: string) {
    setSearchRaw(val)
    clearTimeout(debounceTimer.current)
    debounceTimer.current = setTimeout(() => setSearchQ(val), 300)
  }

  // ── Navigation ───────────────────────────────────────────────────────────
  function go(p: string) {
    setProfOpen(false); setBellOpen(false)
    setPage(p); setSearchRaw(''); setSearchQ(''); setFilter('All'); setSort('newest')
    if (window.innerWidth < 1024) setSideOpen(false)
    window.scrollTo(0, 0)
  }

  function openNotice(n: UINotice) {
    setProfOpen(false); setBellOpen(false)
    setDetailId(n.id)
    if (!n.read) {
      setRead(n.id, true).then(refreshSummary).catch(() => null)
    }
  }

  function markCat(catIdx?: number) {
    const catName = catIdx !== undefined
      ? Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === catIdx)
      : undefined
    bulkMarkRead(catName).then(refreshSummary).catch(() => null)
    tell('Marked as read')
  }

  // ── Admin review ──────────────────────────────────────────────────────────
  async function decide(n: UINotice, action: 'approve' | 'reject' | 'archive') {
    const catNames = action === 'approve'
      ? [
          Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === assignment.p) ?? 'OTHER',
          ...(assignment.s !== undefined
            ? [Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === assignment.s) ?? '']
            : []),
        ].filter(Boolean) as string[]
      : undefined
    try {
      await reviewNotice(n.id, action, 'admin', catNames)
      const label =
        action === 'approve' ? `Published to ${CATS[assignment.p][0]}` :
        action === 'reject'  ? 'Notice rejected' : 'Notice archived'
      tell(label)
      refreshQueue(); refreshNotices(); refreshSummary()
      if (detailId === n.id) setDetailId(undefined)
      setQueueSel(undefined)
    } catch (e) {
      tell(e instanceof Error ? e.message : 'Review failed', 'err')
    }
  }

  // ── Admin key prompt ───────────────────────────────────────────────────
  function switchToAdmin() {
    if (admin) {
      setAdmin(false)
      if (['Admin Review Queue', 'Rejected & Archived', 'Routing Analytics'].includes(page)) {
        go('Dashboard')
      }
      return
    }
    // Prompt for key if VITE_ADMIN_KEY is not set
    const existing = sessionStorage.getItem('adminKey') || (import.meta.env.VITE_ADMIN_KEY as string | undefined) || ''
    if (existing) {
      setAdmin(true)
    } else {
      setAdminKeyPrompt(true)
    }
  }

  function confirmAdminKey() {
    if (adminKeyInput.trim()) setAdminKey(adminKeyInput.trim())
    setAdmin(true)
    setAdminKeyPrompt(false)
    setAdminKeyInput('')
  }

  // ── Side effects ──────────────────────────────────────────────────────────
  useEffect(() => {
    if (reviewItem) setAssignment({ p: reviewItem.ci, s: reviewItem.ci2 })
  }, [reviewItem?.id])

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return
    if (detailNotice && !dialog.open) dialog.showModal()
    else if (!detailNotice && dialog.open) dialog.close()
  }, [detailNotice])

  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault(); searchRef.current?.focus()
      }
      if (e.key === 'Escape') { setBellOpen(false); setProfOpen(false) }
    }
    window.addEventListener('keydown', h)
    return () => window.removeEventListener('keydown', h)
  }, [])

  useEffect(() => {
    if (!profOpen) return
    const h = (e: PointerEvent) => {
      if (!profRef.current?.contains(e.target as Node) &&
          !profTrigRef.current?.contains(e.target as Node)) setProfOpen(false)
    }
    document.addEventListener('pointerdown', h)
    return () => document.removeEventListener('pointerdown', h)
  }, [profOpen])

  // ── Nav helpers ───────────────────────────────────────────────────────────
  const NAV_ITEMS       = [['Dashboard','grid'],['All Notices Feed','feed'],['Saved / Bookmarked','save']]
  const ADMIN_NAV_ITEMS = [['Admin Review Queue','shield'],['Rejected & Archived','archive'],['Routing Analytics','chart']]
  const FILTERS = ['All','Unread Only','Text','Images','Videos','Files & Docs','Audio & Polls','Dual-Routed']

  function NavBtn([label, icon]: string[]) {
    const active = page === label
    return (
      <button
        key={label}
        onClick={() => go(label)}
        aria-current={active ? 'page' : undefined}
        className={`flex min-h-11 w-full items-center gap-3 rounded-lg px-3 text-left text-sm font-semibold transition-colors ${active ? 'bg-indigo-50 text-indigo-700' : 'text-slate-600 hover:bg-slate-100'}`}
      >
        <Icon name={icon} />
        <span className="flex-1">{label}</span>
        {label === 'Admin Review Queue' && pending.length > 0 && (
          <span className="rounded-full bg-amber-100 px-2 py-0.5 text-xs font-bold text-amber-900">
            {pending.length}
          </span>
        )}
      </button>
    )
  }

  // ── Summary helpers ───────────────────────────────────────────────────────
  const sumFor = (ci: number): CategorySummary | undefined =>
    summary?.find(s => (CAT_INDEX[s.name] ?? 5) === ci)

  // ── Analytics data ────────────────────────────────────────────────────────
  const catBarValues = CATS.map(([, , , , , ], i) => {
    const key = Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === i) ?? ''
    return analytics?.by_category[key] ?? 0
  })
  const pipelineValues: [string, number][] = analytics ? [
    ['Semantic Text',  analytics.by_pipeline['SEMANTIC_TEXT'] ?? 0],
    ['OCR Pipeline',   analytics.by_pipeline['OCR_PIPELINE']  ?? 0],
    ['Hybrid',         analytics.by_pipeline['HYBRID']        ?? 0],
    ['Bypassed',       analytics.by_pipeline['BYPASSED']      ?? 0],
  ] : []

  // ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">

      {/* ── Admin key prompt ─────────────────────────────────────────── */}
      {adminKeyPrompt && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/50 p-4">
          <div className={`${card} w-full max-w-sm space-y-4 p-5`}>
            <div className="flex items-center gap-3">
              <Icon name="key" size={20} className="text-indigo-600" />
              <h2 className="text-lg font-bold">Admin Key</h2>
            </div>
            <p className="text-sm text-slate-600">
              Enter your X-Admin-Key to access the admin panel. Leave blank if authentication is disabled.
            </p>
            <input
              type="password"
              autoFocus
              value={adminKeyInput}
              onChange={e => setAdminKeyInput(e.target.value)}
              onKeyDown={e => e.key === 'Enter' && confirmAdminKey()}
              placeholder="Admin key (optional)"
              className="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm"
            />
            <div className="flex gap-2">
              <button onClick={confirmAdminKey} className={`${btn} bg-indigo-600 text-white hover:bg-indigo-700`}>
                Continue
              </button>
              <button onClick={() => setAdminKeyPrompt(false)} className={`${btn} border border-slate-200`}>
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ── Zoom lightbox ────────────────────────────────────────────── */}
      {zoomSrc && (
        <ZoomLightbox
          src={zoomSrc}
          alt="Zoomed notice image"
          onClose={() => setZoomSrc(undefined)}
        />
      )}

      <div className="flex min-h-screen">

        {/* ════════════════════════ SIDEBAR ════════════════════════════ */}
        <aside
          className={`${sideOpen ? 'flex' : 'hidden lg:flex'} fixed inset-y-0 left-0 z-30 w-60 flex-col border-r border-slate-200 bg-white lg:sticky lg:top-0 lg:h-screen`}
        >
          {/* Logo */}
          <div className="flex h-[72px] items-center gap-3 border-b border-slate-100 px-4">
            <div className="grid size-9 shrink-0 place-items-center rounded-xl bg-indigo-600 text-white shadow">
              <Icon name="bolt" size={20} />
            </div>
            <div className="min-w-0">
              <p className="truncate text-lg font-extrabold tracking-tight">NoticeFlow</p>
              <p className="truncate text-xs text-slate-500">AI &amp; DS Dept.</p>
            </div>
            <button
              className="ml-auto rounded-lg p-1.5 text-slate-500 hover:bg-slate-100 lg:hidden"
              aria-label="Close sidebar"
              onClick={() => setSideOpen(false)}
            >
              <Icon name="close" size={16} />
            </button>
          </div>

          {/* Nav */}
          <nav className="space-y-0.5 px-2.5 pt-4">
            <p className="mb-1 px-2 text-[10px] font-bold uppercase tracking-widest text-slate-400">Workspace</p>
            {NAV_ITEMS.map(NavBtn)}
          </nav>

          {admin && (
            <nav className="mt-5 space-y-0.5 px-2.5">
              <p className="mb-1 px-2 text-[10px] font-bold uppercase tracking-widest text-slate-400">Administration</p>
              {ADMIN_NAV_ITEMS.map(NavBtn)}
            </nav>
          )}

          {/* Bot status */}
          <div className="mt-auto p-3">
            <div className={`rounded-xl border p-3 ${botOnline ? 'border-emerald-100 bg-emerald-50' : 'border-slate-100 bg-slate-50'}`}>
              <div className={`flex items-center gap-2 text-sm font-semibold ${botOnline ? 'text-emerald-800' : 'text-slate-500'}`}>
                <span className={`relative size-2 rounded-full ${botOnline ? 'bg-emerald-500' : 'bg-slate-300'}`}>
                  {botOnline && <span className="absolute inset-0 animate-ping rounded-full bg-emerald-400 opacity-75" />}
                </span>
                WhatsApp Bot {botOnline ? 'Online' : 'Offline'}
              </div>
              {health?.last_synced_at && (
                <p className={`mt-1 ${mono} text-slate-400`}>Synced {ago(health.last_synced_at)}</p>
              )}
              {healthErr && (
                <p className={`mt-1 ${mono} text-rose-500`}>Backend unreachable</p>
              )}
            </div>
          </div>
        </aside>

        {/* Sidebar backdrop */}
        {sideOpen && (
          <button
            aria-label="Close sidebar"
            className="fixed inset-0 z-20 bg-slate-900/30 lg:hidden"
            onClick={() => setSideOpen(false)}
          />
        )}

        {/* ════════════════════════ MAIN ════════════════════════════════ */}
        <div className="flex min-w-0 flex-1 flex-col">

          {/* ── Header ────────────────────────────────────────────────── */}
          <header className="sticky top-0 z-10 flex h-[72px] items-center gap-2 border-b border-slate-200 bg-white px-4 lg:px-6">

            {/* Sidebar toggle */}
            <button
              className={`${btn} text-slate-600`}
              aria-label="Toggle sidebar"
              aria-expanded={sideOpen}
              onClick={() => setSideOpen(s => !s)}
            >
              <Icon name="feed" />
            </button>

            {/* Search */}
            <div className="flex min-w-0 flex-1 items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 text-slate-500 focus-within:border-indigo-300 focus-within:bg-white focus-within:ring-2 focus-within:ring-indigo-100">
              <Icon name="search" size={16} />
              <input
                ref={searchRef}
                aria-label="Search notices"
                placeholder="Search notices, text, sender, group… (Ctrl K)"
                value={searchRaw}
                onChange={e => handleSearchChange(e.target.value)}
                className="min-h-11 min-w-0 flex-1 bg-transparent text-sm text-slate-900 placeholder:text-slate-400 focus:outline-none"
              />
              {searchRaw ? (
                <button
                  aria-label="Clear search"
                  className="rounded p-0.5 hover:bg-slate-200"
                  onClick={() => { handleSearchChange(''); searchRef.current?.focus() }}
                >
                  <Icon name="close" size={14} />
                </button>
              ) : (
                <kbd className="hidden rounded border border-slate-200 bg-white px-1.5 py-0.5 text-xs text-slate-400 xl:block">Ctrl K</kbd>
              )}
            </div>

            {/* Admin toggle */}
            <button
              className={`${btn} ${admin ? 'border border-indigo-200 bg-indigo-50 text-indigo-700' : 'border border-slate-200'}`}
              aria-pressed={admin}
              onClick={switchToAdmin}
            >
              <Icon name="shield" size={15} />
              <span className="hidden sm:inline">{admin ? 'Admin' : 'Student'}</span>
            </button>

            {/* Bell */}
            <div className="relative">
              <button
                className={`${btn} relative text-slate-600`}
                aria-label={`Notifications — ${unread.length} unread`}
                aria-expanded={bellOpen}
                onClick={() => { setBellOpen(b => !b); setProfOpen(false) }}
              >
                <Icon name="bell" size={20} />
                {unread.length > 0 && (
                  <span className="absolute -right-0.5 -top-0.5 min-w-5 rounded-full bg-indigo-600 px-1 text-center text-xs font-bold text-white leading-5">
                    {unread.length > 99 ? '99+' : unread.length}
                  </span>
                )}
              </button>

              {bellOpen && (
                <div className={`${card} animate-fade-in absolute right-0 top-full mt-1 w-80 max-h-[70vh] overflow-y-auto shadow-xl`}>
                  <div className="flex items-center justify-between border-b border-slate-100 px-4 py-2">
                    <h2 className="font-semibold">Notifications</h2>
                    <button
                      className="text-xs font-semibold text-indigo-600 hover:text-indigo-700"
                      onClick={() => { markCat(); setBellOpen(false) }}
                    >
                      Mark all read
                    </button>
                  </div>
                  {unread.length === 0 && (
                    <p className="px-4 py-6 text-center text-sm text-slate-400">You're all caught up.</p>
                  )}
                  {unread.slice(0, 15).map(n => (
                    <button
                      key={n.id}
                      className="flex w-full items-start gap-3 border-b border-slate-100 px-4 py-3 text-left last:border-0 hover:bg-slate-50"
                      onClick={() => { setBellOpen(false); openNotice(n) }}
                    >
                      <span className="mt-1.5 size-2 shrink-0 rounded-full" style={{ background: CATS[n.ci][3] }} />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium">
                          {(n.raw_text ?? n.extracted_text ?? '(media notice)').slice(0, 65)}
                        </span>
                        <span className={`${mono} text-slate-400`}>{ago(n.received_at)}</span>
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </div>

            {/* Profile */}
            <div className="relative">
              <button
                ref={profTrigRef}
                className={`${btn} gap-2 text-slate-700`}
                aria-label="User menu"
                aria-expanded={profOpen}
                onClick={() => { setProfOpen(p => !p); setBellOpen(false) }}
              >
                <span className="grid size-8 shrink-0 place-items-center rounded-full bg-indigo-100 text-sm font-bold text-indigo-700">
                  {admin ? 'DA' : 'JG'}
                </span>
                <span className="hidden text-left lg:block">
                  <span className="block text-sm font-semibold">{admin ? 'Dept. Admin' : 'Jay Gavali'}</span>
                  <span className="block text-xs text-slate-400">{admin ? 'Administrator' : 'BE AI & DS'}</span>
                </span>
              </button>

              {profOpen && (
                <div ref={profRef} className={`${card} animate-fade-in absolute right-0 top-full mt-1 w-56 p-3 shadow-xl`}>
                  <p className="font-semibold">{admin ? 'Dept. Admin' : 'Jay Gavali'}</p>
                  <p className="mt-0.5 text-xs text-slate-400">AI &amp; DS · {health ? 'Live backend' : 'Demo mode'}</p>
                  <p className={`mt-2 ${mono} text-slate-400`}>ID: {USER_ID.slice(0, 20)}…</p>
                </div>
              )}
            </div>
          </header>

          {/* ── Page content ───────────────────────────────────────────── */}
          <main className="mx-auto w-full max-w-screen-2xl flex-1 px-4 py-6 lg:px-8">

            {/* ══════════════ DASHBOARD ══════════════════════════════════ */}
            {!isListing && page === 'Dashboard' && (
              <>
                {/* Welcome + date */}
                <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
                  <div>
                    <p className="mb-1 text-xs font-bold uppercase tracking-widest text-indigo-500">Department Workspace</p>
                    <h1 className="text-3xl font-extrabold tracking-tight">
                      Welcome back, {admin ? 'Admin' : 'Jay'} 👋
                    </h1>
                    <p className="mt-1 text-sm text-slate-500">Here's what's happening across your department.</p>
                  </div>
                  <span className="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-500">
                    {new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric' })}
                  </span>
                </div>

                {/* Error banner */}
                {summaryErr && (
                  <div className="mb-4">
                    <ErrorBanner message={summaryErr} onRetry={refreshSummary} />
                  </div>
                )}

                {/* KPI pills */}
                <div className="mb-5 grid grid-cols-2 gap-3 sm:grid-cols-4">
                  {summaryLoading && !summary ? (
                    Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-20 rounded-xl" />)
                  ) : (
                    ([
                      ['Published Today', publishedToday, 'feed', 1],
                      ['Unseen Notices',  unread.length,  'bell', 4],
                      ['Auto-Published',  `${autoRatio}%`,'bolt', 2],
                      ['Pending Review',  pending.length, 'clock',4],
                    ] as const).map(([label, value, icon, ci], idx) => (
                      <div key={label} className={`${card} flex items-center gap-3 p-4`}>
                        <div
                          className="grid size-10 shrink-0 place-items-center rounded-xl"
                          style={{ background: CATS[ci as number][4], color: CATS[ci as number][3] }}
                        >
                          <Icon name={icon as string} size={18} />
                        </div>
                        <div>
                          <p className="text-xs text-slate-500">{label}</p>
                          {idx === 3 && admin ? (
                            <button
                              className="text-xl font-extrabold text-indigo-600 hover:underline"
                              onClick={() => go('Admin Review Queue')}
                            >
                              {value}
                            </button>
                          ) : (
                            <p className="text-xl font-extrabold">{value}</p>
                          )}
                        </div>
                      </div>
                    ))
                  )}
                </div>

                {/* Urgent banner */}
                {urgent && (
                  <div className="mb-5 flex flex-wrap items-center gap-3 rounded-xl border border-rose-200 bg-rose-50 px-4 py-3">
                    <Icon name="alert" size={18} className="shrink-0 text-rose-600" />
                    <span className="rounded bg-rose-100 px-2 py-0.5 text-xs font-bold uppercase tracking-wide text-rose-700">Urgent</span>
                    <span className="min-w-0 flex-1 truncate text-sm font-semibold text-rose-900">
                      {(urgent.raw_text ?? urgent.extracted_text ?? '').slice(0, 100)}
                    </span>
                    <button
                      className="shrink-0 rounded-lg bg-rose-600 px-3 py-1.5 text-sm font-semibold text-white hover:bg-rose-700"
                      onClick={() => openNotice(urgent)}
                    >
                      View Now →
                    </button>
                  </div>
                )}

                {/* Category cards */}
                <div className="mb-3 flex items-center justify-between">
                  <h2 className="text-xl font-extrabold tracking-tight">Notice Categories</h2>
                  <button className={`${btn} text-indigo-600`} onClick={() => go('All Notices Feed')}>
                    View all <Icon name="arrow" size={15} />
                  </button>
                </div>

                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {summaryLoading && !summary
                    ? Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-48 rounded-xl" />)
                    : CATS.map(([name, desc, icon, color, tint], ci) => {
                        const s   = sumFor(ci)
                        const cnt = s?.unseen_count ?? 0
                        const tot = s?.total_published ?? 0
                        return (
                          <article
                            key={name}
                            className={`${card} flex flex-col overflow-hidden transition-transform hover:-translate-y-0.5 hover:shadow-md`}
                            style={{ borderTop: `3px solid ${color}` }}
                          >
                            <button
                              className="flex w-full items-start gap-3 p-4 pb-3 text-left"
                              onClick={() => go(`cat-${ci}`)}
                            >
                              <span
                                className="grid size-10 shrink-0 place-items-center rounded-xl"
                                style={{ color, background: tint }}
                              >
                                <Icon name={icon} size={20} />
                              </span>
                              <span className="min-w-0 flex-1">
                                <span className="flex flex-wrap items-center justify-between gap-1">
                                  <strong className="text-base">{name}</strong>
                                  {cnt > 0 && (
                                    <span
                                      className="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-bold"
                                      style={{ color, background: tint }}
                                    >
                                      <span className="relative size-1.5 rounded-full bg-current">
                                        <span className="absolute inset-0 animate-ping rounded-full bg-current opacity-75" />
                                      </span>
                                      {cnt} New
                                    </span>
                                  )}
                                </span>
                                <span className="mt-0.5 block text-sm text-slate-500">{desc}</span>
                              </span>
                            </button>

                            <div className="mx-4 mb-2 flex items-center justify-between border-t border-slate-100 pt-2 text-xs text-slate-400">
                              <span>{tot} published</span>
                              <span className="font-semibold tracking-wide">LATEST</span>
                            </div>

                            <div className="mx-4 mb-3 space-y-1">
                              {(s?.preview_notices ?? []).slice(0, 2).map(p => (
                                <div
                                  key={p.id}
                                  className="rounded-lg bg-slate-50 px-3 py-2 text-sm text-slate-600"
                                >
                                  <span className="line-clamp-1">
                                    {p.raw_text?.slice(0, 70) ?? '(media notice)'}
                                  </span>
                                  <span className={`${mono} text-slate-400`}>{ago(p.received_at)}</span>
                                </div>
                              ))}
                              {!s && (
                                <div className="space-y-1">
                                  <Skeleton className="h-9 rounded-lg" />
                                  <Skeleton className="h-9 rounded-lg" />
                                </div>
                              )}
                            </div>

                            <div className="flex items-center justify-between border-t border-slate-100 px-2">
                              <button
                                className={`${btn} text-sm`}
                                style={{ color }}
                                onClick={() => go(`cat-${ci}`)}
                              >
                                Open <Icon name="arrow" size={14} />
                              </button>
                              <button
                                className={`${btn} text-slate-500`}
                                aria-label={`Mark ${name} as read`}
                                title="Mark all as read"
                                onClick={() => markCat(ci)}
                              >
                                <Icon name="check" size={17} />
                              </button>
                            </div>
                          </article>
                        )
                      })}
                </div>
              </>
            )}

            {/* ══════════════ LISTING (feed / cat / search / bookmarks) ══ */}
            {isListing && (
              <>
                <button
                  className={`${btn} -ml-2 mb-3 text-indigo-600`}
                  onClick={() => go('Dashboard')}
                >
                  Dashboard <span className="text-slate-400">/</span>{' '}
                  {isSearch ? 'Search' : cat >= 0 ? CATS[cat][0] : page}
                </button>

                <div
                  className={`${card} mb-4 flex flex-wrap items-center justify-between gap-3 p-5`}
                  style={cat >= 0 && !isSearch ? { background: CATS[cat][4] } : {}}
                >
                  <div>
                    <h1 className="text-2xl font-extrabold">
                      {isSearch ? `Results for "${searchRaw}"` : cat >= 0 ? CATS[cat][0] : page}
                    </h1>
                    <p className="mt-0.5 text-sm text-slate-500">
                      {isSearch || noticesLoading ? '' : `${liveList.length} notices`}
                    </p>
                  </div>
                  {cat >= 0 && !isSearch && (
                    <button className={`${btn} bg-white`} onClick={() => markCat(cat)}>
                      <Icon name="check" size={15} /> Mark all read
                    </button>
                  )}
                </div>

                {/* Filters */}
                <div className="mb-4 flex flex-wrap gap-2">
                  {FILTERS.map(f => (
                    <button
                      key={f}
                      aria-pressed={filter === f}
                      onClick={() => setFilter(f)}
                      className={`min-h-9 rounded-lg border px-3 text-sm font-semibold transition-colors ${filter === f ? 'border-indigo-200 bg-indigo-50 text-indigo-700' : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'}`}
                    >
                      {f}
                    </button>
                  ))}
                  <select
                    aria-label="Sort notices"
                    value={sort}
                    onChange={e => setSort(e.target.value as 'newest' | 'confidence')}
                    className="ml-auto min-h-9 rounded-lg border border-slate-200 bg-white px-3 text-sm text-slate-600"
                  >
                    <option value="newest">Newest First</option>
                    <option value="confidence">Highest Confidence</option>
                  </select>
                </div>

                {/* Error */}
                {(noticesErr && !isSearch) && (
                  <div className="mb-4">
                    <ErrorBanner message={noticesErr} onRetry={refreshNotices} />
                  </div>
                )}

                {/* Skeletons while loading */}
                {(noticesLoading || searchLoading) && liveList.length === 0 && (
                  <div className="space-y-3">
                    {Array.from({ length: 5 }).map((_, i) => <CardSkeleton key={i} />)}
                  </div>
                )}

                {/* Notice list */}
                <div className="space-y-3">
                  {liveList.map(n => (
                    <article
                      key={n.id}
                      className={`${card} overflow-hidden`}
                      style={!n.read ? { borderLeft: `4px solid ${CATS[n.ci][3]}` } : {}}
                    >
                      <button
                        className="block w-full p-4 pb-2 text-left hover:bg-slate-50/80"
                        onClick={() => openNotice(n)}
                      >
                        <div className="mb-1.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
                          <Badge ci={1}>{n.source_group ?? 'WhatsApp'}</Badge>
                          <span>{n.sender_name}</span>
                          <time dateTime={n.received_at} className={mono}>{new Date(n.received_at).toLocaleString()}</time>
                          {!n.read && (
                            <span className="rounded-full bg-indigo-100 px-2 py-0.5 text-xs font-bold text-indigo-700">NEW</span>
                          )}
                          {n.is_edited && (
                            <span
                              title={n.edited_at ? `Edited ${new Date(n.edited_at).toLocaleString()}` : 'Edited'}
                              className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500"
                            >
                              Edited
                            </span>
                          )}
                        </div>
                        <p className="line-clamp-2 text-sm font-medium">
                          {(n.raw_text ?? n.extracted_text ?? '').slice(0, 150) || '(media notice)'}
                        </p>
                        <div className="mt-1.5 flex flex-wrap gap-1.5 empty:hidden">
                          <MediaChip n={n} />
                        </div>
                      </button>

                      {/* Quoted reply preview */}
                      {n.quoted_text && (
                        <div className="px-4 pb-0">
                          <QuotedReply text={n.quoted_text} />
                        </div>
                      )}

                      {/* Inline media thumbnail (card, not full) */}
                      <div className="px-4 pb-3 empty:hidden">
                        <NoticeMedia
                          n={n}
                          full={false}
                          onZoom={n.media_url && mediaKind(n) === 'IMAGE' ? () => setZoomSrc(n.media_url!) : undefined}
                        />
                      </div>

                      {/* Footer */}
                      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 px-4 py-2">
                        <Badge ci={n.ci} />
                        {n.ci2 !== undefined && <Badge ci={n.ci2} />}
                        <span className="ml-auto flex gap-1">
                          <button
                            className={`${btn} text-xs text-slate-500 hover:text-indigo-600`}
                            aria-label={n.saved ? 'Remove bookmark' : 'Bookmark'}
                            aria-pressed={n.saved}
                            onClick={() => toggleBm(n.id, n.saved)}
                          >
                            <Icon name="save" size={15} />
                            {n.saved ? 'Saved' : 'Save'}
                          </button>
                        </span>
                      </div>
                    </article>
                  ))}

                  {!noticesLoading && !searchLoading && liveList.length === 0 && (
                    <div className={`${card} p-10 text-center text-slate-400`}>
                      No notices match this view.
                    </div>
                  )}
                </div>
              </>
            )}

            {/* ══════════════ ADMIN QUEUE ════════════════════════════════ */}
            {!isListing && admin && page === 'Admin Review Queue' && (
              <>
                <h1 className="mb-2 text-3xl font-extrabold">Admin Review Queue</h1>
                <p className="mb-4 rounded-xl border border-indigo-100 bg-indigo-50 px-4 py-3 text-sm text-indigo-800">
                  Messages below 60% AI confidence and bypassed messages are held here until manually reviewed.
                </p>

                {queueErr && (
                  <div className="mb-4">
                    <ErrorBanner message={queueErr} onRetry={refreshQueue} />
                  </div>
                )}

                <div className="grid gap-4 xl:grid-cols-[280px_1fr]">
                  {/* Queue sidebar */}
                  <section className={`${card} h-fit p-3`}>
                    <h2 className="mb-2 px-1 font-semibold">
                      Pending <Badge ci={4}>{pending.length}</Badge>
                    </h2>
                    {queueLoading && !queueData && (
                      <div className="space-y-2">
                        {Array.from({ length: 3 }).map((_, i) => <Skeleton key={i} className="h-16 rounded-lg" />)}
                      </div>
                    )}
                    {pending.map(n => (
                      <button
                        key={n.id}
                        aria-pressed={reviewItem?.id === n.id}
                        className={`mt-1.5 flex w-full items-start gap-2 rounded-xl border p-3 text-left text-sm transition-colors ${reviewItem?.id === n.id ? 'border-indigo-200 bg-indigo-50' : 'border-slate-100 hover:bg-slate-50'}`}
                        onClick={() => setQueueSel(n.id)}
                      >
                        <span className="min-w-0 flex-1">
                          <strong className="line-clamp-2 font-medium">
                            {(n.raw_text ?? n.extracted_text ?? '(media)').slice(0, 55)}
                          </strong>
                          <span className={`${mono} mt-0.5 block text-slate-400`}>
                            {n.message_type} · {ago(n.received_at)}
                          </span>
                        </span>
                        <span className="shrink-0 rounded-md bg-amber-50 px-1.5 py-0.5 text-xs font-bold text-amber-700">
                          {n.model_used === 'BYPASSED' ? 'BYP' : `${n.top_confidence.toFixed(0)}%`}
                        </span>
                      </button>
                    ))}
                    {!queueLoading && pending.length === 0 && (
                      <p className="px-2 py-4 text-center text-sm text-slate-400">Queue is clear ✓</p>
                    )}
                  </section>

                  {/* Review pane */}
                  {reviewItem ? (
                    <section className={`${card} space-y-5 p-5`}>
                      <div>
                        <p className="mb-1 text-xs font-bold uppercase tracking-widest text-indigo-500">Original Message</p>
                        <p className="mt-2 text-sm leading-relaxed">
                          {reviewItem.raw_text ?? '(no caption)'}
                        </p>
                        {reviewItem.is_edited && (
                          <span className="mt-1 inline-block rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-500">Edited</span>
                        )}
                        <QuotedReply text={reviewItem.quoted_text} />
                      </div>

                      <div className="grid gap-4 md:grid-cols-2">
                        <NoticeMedia n={reviewItem} full onZoom={
                          reviewItem.media_url && mediaKind(reviewItem) === 'IMAGE'
                            ? () => setZoomSrc(reviewItem.media_url!)
                            : undefined
                        } />
                        <ExtractedText text={reviewItem.extracted_text} />
                      </div>

                      {/* AI diagnostics */}
                      <div className={`${card} p-4`}>
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                          <h3 className="font-semibold">AI Diagnostics</h3>
                          <span className="rounded-full border border-slate-200 px-2 py-0.5 text-xs font-semibold text-slate-600">
                            {MODEL_LABEL[reviewItem.model_used] ?? reviewItem.model_used}
                          </span>
                        </div>

                        {reviewItem.model_used === 'BYPASSED' || !reviewItem.model_probabilities ? (
                          <div className="rounded-xl border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
                            <strong className="mb-1 block">ML Bypassed — Manual Review Required</strong>
                            <p>{reviewItem.routing_reason ?? 'The classifier skipped this message.'}</p>
                          </div>
                        ) : (
                          <>
                            <p className="mb-3 rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-800">
                              {reviewItem.routing_reason ?? `Top score ${reviewItem.top_confidence.toFixed(1)}% — below 60% auto-publish threshold.`}
                            </p>
                            <ConfidenceBars probs={reviewItem.model_probabilities} />
                          </>
                        )}
                      </div>

                      {/* Category assignment */}
                      <div>
                        <h3 className="mb-1 font-semibold">Assign Categories</h3>
                        <p className="mb-3 text-sm text-slate-500">
                          {reviewItem.model_used === 'BYPASSED'
                            ? 'Choose where this notice should appear.'
                            : `AI suggestion: ${CATS[reviewItem.ci][0]}`}
                        </p>
                        <CategoryPicker value={assignment} onChange={setAssignment} />
                      </div>

                      {/* Actions */}
                      <div className="flex flex-wrap gap-2">
                        <button
                          className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-semibold text-white hover:bg-emerald-700"
                          onClick={() => decide(reviewItem, 'approve')}
                        >
                          <Icon name="check" size={15} /> Approve &amp; Publish
                        </button>
                        <button
                          className={`${btn} border border-rose-200 text-rose-700 hover:bg-rose-50`}
                          onClick={() => decide(reviewItem, 'reject')}
                        >
                          Reject
                        </button>
                        <button
                          className={`${btn} border border-slate-200`}
                          onClick={() => decide(reviewItem, 'archive')}
                        >
                          Archive
                        </button>
                      </div>
                    </section>
                  ) : (
                    !queueLoading && (
                      <div className={`${card} flex items-center justify-center p-10 text-slate-400`}>
                        Select a notice from the queue to review.
                      </div>
                    )
                  )}
                </div>
              </>
            )}

            {/* ══════════════ REJECTED & ARCHIVED ═══════════════════════ */}
            {!isListing && admin && page === 'Rejected & Archived' && (
              <ArchivePanel
                notices={archived}
                loading={archiveLoading}
                onRestore={async n => {
                  try {
                    const catName = Object.keys(CAT_INDEX).find(k => CAT_INDEX[k] === n.ci) ?? 'OTHER'
                    await reviewNotice(n.id, 'approve', 'admin', [catName])
                    tell('Notice restored and published')
                    refreshArchive(); refreshNotices(); refreshSummary()
                  } catch (e) {
                    tell(e instanceof Error ? e.message : 'Restore failed', 'err')
                  }
                }}
              />
            )}

            {/* ══════════════ ANALYTICS ══════════════════════════════════ */}
            {!isListing && admin && page === 'Routing Analytics' && (
              <>
                <div className="mb-6 flex items-center justify-between">
                  <h1 className="text-3xl font-extrabold">Routing Analytics</h1>
                  <button className={`${btn} border border-slate-200`} onClick={refreshAnalytics}>
                    <Icon name="refresh" size={15} /> Refresh
                  </button>
                </div>

                {analyticsLoading && !analytics && (
                  <div className="grid gap-4 lg:grid-cols-2">
                    <Skeleton className="h-64 rounded-xl" />
                    <Skeleton className="h-64 rounded-xl" />
                  </div>
                )}

                {analytics && (
                  <div className="grid gap-4 lg:grid-cols-2">
                    <section className={`${card} p-5`}>
                      <h2 className="mb-4 font-semibold">Published by Category</h2>
                      <AnalyticsBars
                        values={CATS.map(([label], i) => [label, catBarValues[i]])}
                        color="#5046e5"
                      />
                    </section>

                    <section className={`${card} p-5`}>
                      <h2 className="mb-4 font-semibold">Routing Pipeline</h2>
                      <AnalyticsBars values={pipelineValues} color="#059669" />
                      <div className="mt-4 border-t border-slate-100 pt-4 text-sm">
                        <div className="flex justify-between">
                          <span>Auto-Published</span>
                          <strong>{analytics.auto_published}</strong>
                        </div>
                        <div className="mt-1 flex justify-between">
                          <span>Admin Reviewed &amp; Published</span>
                          <strong>{analytics.admin_reviewed}</strong>
                        </div>
                        <div className="mt-1 flex justify-between text-slate-500">
                          <span>Auto-publish rate</span>
                          <span>
                            {analytics.auto_published + analytics.admin_reviewed > 0
                              ? `${Math.round((analytics.auto_published / (analytics.auto_published + analytics.admin_reviewed)) * 100)}%`
                              : '—'}
                          </span>
                        </div>
                      </div>
                    </section>

                    <section className={`${card} p-5`}>
                      <h2 className="mb-3 font-semibold">Today's Activity</h2>
                      <div className="text-4xl font-extrabold text-indigo-600">
                        {analytics.published_today}
                      </div>
                      <p className="mt-1 text-sm text-slate-500">notices published today</p>
                    </section>

                    <section className={`${card} p-5`}>
                      <h2 className="mb-3 font-semibold">Total Processed</h2>
                      <div className="text-4xl font-extrabold text-slate-700">
                        {analytics.total_notices}
                      </div>
                      <p className="mt-1 text-sm text-slate-500">notices in database</p>
                    </section>
                  </div>
                )}
              </>
            )}

            <footer className="mt-8 border-t border-slate-200 py-4 text-xs text-slate-400 flex items-center justify-between">
              <span>NoticeFlow · AI &amp; DS Department</span>
              <span>{health ? '● Live backend' : '○ No backend — start FastAPI first'}</span>
            </footer>

          </main>
        </div>
      </div>

      {/* ════════════════ NOTICE DETAIL DRAWER ════════════════════════════ */}
      <dialog
        ref={dialogRef}
        aria-labelledby="notice-title"
        onCancel={e => { e.preventDefault(); setDetailId(undefined) }}
        onClick={e => { if (e.target === e.currentTarget) setDetailId(undefined) }}
        className="fixed inset-y-0 left-auto right-0 m-0 h-dvh w-full max-w-[600px] overflow-y-auto bg-white p-0 shadow-2xl open:animate-slide-in"
      >
        {detailNotice && (
          <div className="flex h-full flex-col">
            {/* Drawer header */}
            <div className="sticky top-0 z-10 flex items-center justify-between border-b border-slate-200 bg-white px-5 py-3">
              <span className="font-semibold text-slate-700">Notice details</span>
              <button className={`${btn} text-slate-500`} aria-label="Close" onClick={() => setDetailId(undefined)}>
                <Icon name="close" />
              </button>
            </div>

            {/* Drawer body */}
            <div className="flex-1 space-y-5 overflow-y-auto p-5">

              {/* Source */}
              <div className="flex flex-wrap items-center gap-2">
                <Badge ci={1}>{detailNotice.source_group ?? 'WhatsApp'}</Badge>
                <span className="text-sm text-slate-500">{detailNotice.sender_name}</span>
                {detailNotice.is_edited && (
                  <span
                    title={detailNotice.edited_at ? `Edited ${new Date(detailNotice.edited_at).toLocaleString()}` : undefined}
                    className="rounded-full bg-slate-100 px-2 py-0.5 text-xs text-slate-500"
                  >
                    Edited
                  </span>
                )}
              </div>

              {/* Title */}
              <h2 id="notice-title" className="text-2xl font-extrabold leading-tight">
                {(detailNotice.raw_text ?? detailNotice.extracted_text ?? '').slice(0, 140) || '(media notice)'}
              </h2>

              {/* Timestamp + read toggle */}
              <div className="flex flex-wrap items-center justify-between gap-2">
                <time className={`${mono} text-slate-400`} dateTime={detailNotice.received_at}>
                  {new Date(detailNotice.received_at).toLocaleString()}
                </time>
                <button
                  className={`${btn} border border-slate-200 text-xs`}
                  onClick={() => setRead(detailNotice.id, !detailNotice.read)}
                >
                  {detailNotice.read ? 'Mark Unread' : 'Mark Read'}
                </button>
              </div>

              {/* Categories + confidence */}
              <div className="flex flex-wrap gap-2">
                <Badge ci={detailNotice.ci}>Primary · {CATS[detailNotice.ci][0]}</Badge>
                {detailNotice.ci2 !== undefined && (
                  <Badge ci={detailNotice.ci2}>Secondary · {CATS[detailNotice.ci2][0]}</Badge>
                )}
                <span className="inline-flex items-center rounded-full border border-slate-200 px-2 py-0.5 text-xs font-semibold text-slate-600">
                  {detailNotice.reviewed_by
                    ? `✓ Admin Verified`
                    : `AI ${detailNotice.top_confidence.toFixed(1)}%`}
                </span>
                <span className="inline-flex items-center rounded-full border border-slate-200 px-2 py-0.5 text-xs font-semibold text-slate-500">
                  {MODEL_LABEL[detailNotice.model_used] ?? detailNotice.model_used}
                </span>
                <MediaChip n={detailNotice} />
              </div>

              {/* Quoted reply */}
              <QuotedReply text={detailNotice.quoted_text} />

              {/* Body text */}
              {detailNotice.raw_text && (
                <p className="whitespace-pre-wrap break-words text-sm leading-7 text-slate-800">
                  {detailNotice.raw_text.split(/(https?:\/\/\S+)/g).map((part, i) =>
                    i % 2 === 1 ? (
                      <a key={i} href={part} target="_blank" rel="noreferrer" className="text-indigo-600 underline">
                        {part}
                      </a>
                    ) : part,
                  )}
                </p>
              )}

              {/* Media */}
              <NoticeMedia
                n={detailNotice}
                full
                onZoom={detailNotice.media_url && mediaKind(detailNotice) === 'IMAGE'
                  ? () => setZoomSrc(detailNotice.media_url!)
                  : undefined}
              />

              {/* Extracted text */}
              <ExtractedText text={detailNotice.extracted_text} />

              {/* Actions */}
              <div className="flex flex-wrap gap-2 border-t border-slate-100 pt-4">
                <button
                  className={`${btn} border border-slate-200 text-xs`}
                  onClick={() =>
                    navigator.clipboard
                      .writeText(detailNotice.raw_text ?? '')
                      .then(() => tell('Copied'))
                      .catch(() => tell('Clipboard unavailable', 'err'))
                  }
                >
                  Copy text
                </button>
                <button
                  className={`${btn} border border-slate-200 text-xs`}
                  aria-pressed={detailNotice.saved}
                  onClick={() => toggleBm(detailNotice.id, detailNotice.saved)}
                >
                  <Icon name="save" size={14} />
                  {detailNotice.saved ? 'Bookmarked' : 'Bookmark'}
                </button>
                {admin && (
                  <button
                    className={`${btn} border border-rose-200 text-xs text-rose-700 hover:bg-rose-50`}
                    onClick={() => decide(detailNotice, 'archive')}
                  >
                    Archive
                  </button>
                )}
              </div>

              {/* Toast inline in drawer */}
              {toast && (
                <div
                  role="status"
                  className={`rounded-xl px-4 py-3 text-sm font-medium text-white ${toast.kind === 'err' ? 'bg-rose-600' : 'bg-slate-800'}`}
                >
                  {toast.text}
                </div>
              )}

            </div>
          </div>
        )}
      </dialog>

      {/* ════════════════ GLOBAL TOAST ════════════════════════════════════ */}
      {toast && !detailNotice && (
        <div
          role="status"
          aria-live="polite"
          className={`animate-fade-in fixed bottom-5 right-5 z-40 flex max-w-sm items-center gap-3 rounded-xl px-4 py-3 text-sm font-medium text-white shadow-xl ${toast.kind === 'err' ? 'bg-rose-600' : 'bg-slate-800'}`}
        >
          <Icon name={toast.kind === 'err' ? 'alert' : 'check'} size={16} />
          {toast.text}
          <button
            aria-label="Dismiss"
            className="ml-1 opacity-70 hover:opacity-100"
            onClick={() => setToast(undefined)}
          >
            <Icon name="close" size={14} />
          </button>
        </div>
      )}

    </div>
  )
}

// ── Archive panel ──────────────────────────────────────────────────────────
function ArchivePanel({
  notices,
  loading,
  onRestore,
}: { notices: UINotice[]; loading: boolean; onRestore: (n: UINotice) => void }) {
  const [q,      setQ]      = useState('')
  const [status, setStatus] = useState('all')

  const rows = notices.filter(n =>
    ['REJECTED', 'ARCHIVED'].includes(n.status) &&
    (status === 'all' || n.status.toLowerCase() === status) &&
    `${n.raw_text ?? ''} ${n.extracted_text ?? ''}`.toLowerCase().includes(q.toLowerCase()),
  )

  return (
    <>
      <h1 className="mb-4 text-3xl font-extrabold">Rejected &amp; Archived</h1>
      <div className="mb-4 flex flex-wrap gap-2">
        <input
          aria-label="Search archive"
          placeholder="Search…"
          value={q}
          onChange={e => setQ(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm"
        />
        <select
          aria-label="Filter by status"
          value={status}
          onChange={e => setStatus(e.target.value)}
          className="min-h-10 rounded-lg border border-slate-200 bg-white px-3 text-sm"
        >
          <option value="all">All</option>
          <option value="rejected">Rejected</option>
          <option value="archived">Archived</option>
        </select>
      </div>

      {loading && rows.length === 0 && (
        <div className="space-y-3">
          {Array.from({ length: 4 }).map((_, i) => <Skeleton key={i} className="h-14 rounded-xl" />)}
        </div>
      )}

      <div className="rounded-xl border border-slate-200 bg-white overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="bg-slate-50">
            <tr>
              {['Notice', 'Type', 'Status', 'Reviewed by', 'Action'].map(h => (
                <th key={h} className="px-4 py-3 font-semibold text-slate-600">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(n => (
              <tr key={n.id} className="border-t border-slate-100">
                <td className="max-w-xs px-4 py-3">
                  <p className="line-clamp-2 font-medium">{n.raw_text?.slice(0, 80) ?? '(no text)'}</p>
                </td>
                <td className="px-4 py-3 text-xs text-slate-500">{n.message_type}</td>
                <td className="px-4 py-3">
                  <Badge ci={n.status === 'REJECTED' ? 4 : 5}>{n.status}</Badge>
                </td>
                <td className="px-4 py-3 text-xs text-slate-500">{n.reviewed_by ?? '—'}</td>
                <td className="px-4 py-3">
                  <button
                    className="rounded-lg border border-indigo-200 bg-indigo-50 px-3 py-1.5 text-xs font-semibold text-indigo-700 hover:bg-indigo-100"
                    onClick={() => onRestore(n)}
                  >
                    Restore
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {!loading && rows.length === 0 && (
          <p className="p-8 text-center text-sm text-slate-400">No notices match this filter.</p>
        )}
      </div>
    </>
  )
}
