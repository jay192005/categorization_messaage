import { defineConfig, type HtmlTagDescriptor, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import fs from 'node:fs'
import path from 'node:path'

import siteConfiguration from './.noticeflow/make/site.json'


// Vite config — https://vitejs.dev/config/
export default defineConfig(({ mode }) => {
  const emitSourcemaps = mode === 'development'

  return {
    base: process.env.APP_PUBLIC_URL ? `${process.env.APP_PUBLIC_URL}/` : '/',
    build: {
      sourcemap: emitSourcemaps ? 'inline' : false,
      minify: !emitSourcemaps,
    },
    plugins: [
      react(),
      tailwindcss(),
      appSiteConfiguration(siteConfiguration),
      appPublicDirSync(),
      appErrorOverlayReplay(),
      appMissedUpdateReload(),
      appReactRefreshBoundaryFallback(),
      appLinkedPackageSourcemaps(),
    ],
    resolve: {
      alias: {
        '@': path.resolve(__dirname, './src'),
      },
    },
    server: {
      host: process.env.APP_DEV_SERVER_HOST || '0.0.0.0',
      port: parseInt(process.env.PORT || '8443'),
      strictPort: true,
      watch: {
        ignored: ['**/.noticeflow/**'],
      },
      // Dev proxy: forward /api and /uploads to the FastAPI backend
      proxy: {
        '/api': {
          target: process.env.VITE_API_TARGET || 'http://127.0.0.1:8000',
          changeOrigin: true,
          secure: false,
        },
        '/uploads': {
          target: process.env.VITE_API_TARGET || 'http://127.0.0.1:8000',
          changeOrigin: true,
          secure: false,
        },
      },
    },
    preview: {
      host: process.env.APP_DEV_SERVER_HOST || '0.0.0.0',
      port: parseInt(process.env.PORT || '8443'),
    },
  }
})

type AppSiteConfiguration = {
  title?: string
  description?: string
  language?: string
  robots?: { index?: boolean }
  icons?: { icon?: string }
  openGraph?: { image?: string }
  analytics?: { googleAnalyticsId?: string }
  customScripts?: {
    headStart?: string
    headEnd?: string
    bodyStart?: string
    bodyEnd?: string
  }
  accessibility?: { addBypassLinks?: boolean }
}

/** Applies /.noticeflow/make/site.json to the generated document shell. */
function appSiteConfiguration(config: AppSiteConfiguration): Plugin {
  function sanitizeHtmlValue(value: string | undefined): string {
    return value?.replace(/[^a-zA-Z0-9_-]/g, '') || ''
  }
  function escapeHtmlText(value: string): string {
    return value.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  }

  const title       = config.title ?? 'NoticeFlow'
  const description = config.description ?? ''
  const favicon     = config.icons?.icon ?? '/favicon.png'
  const socialImage = config.openGraph?.image ?? ''
  const language    = sanitizeHtmlValue(config.language) || 'en'
  const googleAnalyticsId = sanitizeHtmlValue(config.analytics?.googleAnalyticsId)
  const robotsTxt   = config.robots?.index === false ? 'User-agent: *\nDisallow: /\n' : ''

  return {
    name: 'app-site-configuration',
    configureServer(server) {
      server.middlewares.use((req, res, next) => {
        if (!robotsTxt || req.url?.split('?')[0] !== '/robots.txt') return next()
        res.setHeader('Content-Type', 'text/plain; charset=utf-8')
        res.end(robotsTxt)
      })
    },
    generateBundle() {
      if (!robotsTxt) return
      this.emitFile({ type: 'asset', fileName: 'robots.txt', source: robotsTxt })
    },
    transformIndexHtml: {
      order: 'pre',
      handler(html) {
        const tags: HtmlTagDescriptor[] = []
        if (description) {
          tags.push({ tag: 'meta', attrs: { name: 'description', content: description }, injectTo: 'head' })
        }
        if (config.robots?.index === false) {
          tags.push({ tag: 'meta', attrs: { name: 'robots', content: 'noindex, nofollow' }, injectTo: 'head' })
        }
        if (favicon) {
          tags.push({ tag: 'link', attrs: { rel: 'icon', href: favicon }, injectTo: 'head' })
        }
        if (title) {
          tags.push({ tag: 'meta', attrs: { property: 'og:title', content: title }, injectTo: 'head' })
        }
        if (description) {
          tags.push({ tag: 'meta', attrs: { property: 'og:description', content: description }, injectTo: 'head' })
        }
        if (socialImage) {
          tags.push(
            { tag: 'meta', attrs: { property: 'og:image', content: socialImage }, injectTo: 'head' },
            { tag: 'meta', attrs: { name: 'twitter:card', content: 'summary_large_image' }, injectTo: 'head' },
            { tag: 'meta', attrs: { name: 'twitter:image', content: socialImage }, injectTo: 'head' },
          )
        }
        if (googleAnalyticsId) {
          tags.push(
            { tag: 'script', attrs: { async: true, src: `https://www.googletagmanager.com/gtag/js?id=${googleAnalyticsId}` }, injectTo: 'head' },
            { tag: 'script', children: `window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}gtag('js',new Date());gtag('config',${JSON.stringify(googleAnalyticsId)});`, injectTo: 'head' },
          )
        }
        if (config.accessibility?.addBypassLinks) {
          tags.push(
            { tag: 'style', children: `.app-bypass-link{position:fixed;top:8px;left:8px;z-index:2147483647;transform:translateY(-150%);border-radius:6px;background:#111827;color:#fff;padding:8px 12px;font:600 14px/1.2 system-ui,sans-serif;text-decoration:none;}.app-bypass-link:focus{transform:translateY(0);}`, injectTo: 'head' },
            { tag: 'a', attrs: { class: 'app-bypass-link', href: '#root' }, children: 'Skip to content', injectTo: 'body-prepend' },
          )
        }
        return { html, tags }
      },
    },
  }
}

function appErrorOverlayReplay(): Plugin {
  return {
    name: 'app-error-overlay-replay',
    apply: 'serve',
    configureServer(server) {
      let lastError: object | null = null
      const origSend = server.ws.send.bind(server.ws) as (...args: any[]) => void
      server.ws.send = ((...args: any[]) => {
        const payload = args[0]
        if (payload && typeof payload === 'object' && !Array.isArray(payload)) {
          const type = (payload as { type?: string }).type
          if (type === 'error') lastError = payload as object
          else if (type === 'update' || type === 'full-reload') lastError = null
        }
        return origSend(...args)
      }) as typeof server.ws.send
      server.ws.on('connection', (socket) => {
        if (lastError !== null) socket.send(JSON.stringify(lastError))
      })
    },
  }
}

function appMissedUpdateReload(): Plugin {
  const event          = 'app:missed-update-check'
  const servedAtGlobal = '__APP_HTML_SERVED_AT__'
  const moduleId       = 'virtual:app-missed-update-check'
  const resolvedId     = '\0' + moduleId
  let lastChangeAt     = 0

  return {
    name: 'app-missed-update-reload',
    apply: 'serve',
    configureServer(server) {
      server.watcher.on('all', () => { lastChangeAt = Date.now() })
      server.ws.on(event, (data: unknown, client) => {
        const servedAt = (data as { servedAt?: unknown } | null)?.servedAt
        if (typeof servedAt === 'number' && lastChangeAt >= servedAt) {
          client.send({ type: 'full-reload', path: '*' })
        }
      })
    },
    resolveId(id) { return id === moduleId ? resolvedId : undefined },
    load(id) {
      if (id !== resolvedId) return undefined
      return `const servedAt=window[${JSON.stringify(servedAtGlobal)}]
if(import.meta.hot&&typeof servedAt==='number'){
  const hot=import.meta.hot
  const send=()=>hot.send(${JSON.stringify(event)},{servedAt})
  if(document.readyState==='complete'){send()}
  else{const onReady=()=>{document.removeEventListener('DOMContentLoaded',onReady);window.removeEventListener('load',onReady);send()};document.addEventListener('DOMContentLoaded',onReady,{once:true});window.addEventListener('load',onReady,{once:true})}
}`
    },
    transformIndexHtml: {
      order: 'pre',
      handler() {
        return [
          { tag: 'script', children: `window[${JSON.stringify(servedAtGlobal)}]=${Date.now()}`, injectTo: 'head-prepend' },
          { tag: 'script', attrs: { type: 'module' }, children: `import ${JSON.stringify(moduleId)}`, injectTo: 'head' },
        ]
      },
    },
  }
}

function appReactRefreshBoundaryFallback(): Plugin {
  type ModuleNode = import('vite').ModuleNode
  const hadRefreshBoundary    = new Map<string, boolean>()
  const lostRefreshBoundaries = new Set<string>()
  let sendFullReload: (() => void) | null = null

  return {
    name: 'app-react-refresh-boundary-fallback',
    apply: 'serve',
    enforce: 'post',
    configureServer(server) {
      sendFullReload = () => server.ws.send({ type: 'full-reload', path: '*' })
    },
    handleHotUpdate({ modules, server, timestamp }) {
      if (lostRefreshBoundaries.size === 0) return
      const visited = new Set<ModuleNode>()
      const pending = [...modules]
      while (pending.length > 0) {
        const current = pending.pop()
        if (!current || visited.has(current)) continue
        visited.add(current)
        const moduleId = current.id?.split('?')[0]
        if (moduleId && lostRefreshBoundaries.has(moduleId)) {
          const invalidated = new Set<ModuleNode>()
          for (const m of modules) server.moduleGraph.invalidateModule(m, invalidated, timestamp, true)
          sendFullReload?.()
          return []
        }
        pending.push(...current.importers)
      }
    },
    transform(code, id) {
      if (!/\.[jt]sx?(?:\?|$)/.test(id) || id.includes('/node_modules/')) return null
      const moduleId = id.split('?')[0] ?? id
      const hasRefresh = code.includes('registerExportsForReactRefresh')
      const prev = hadRefreshBoundary.get(moduleId)
      hadRefreshBoundary.set(moduleId, hasRefresh)
      if (hasRefresh) lostRefreshBoundaries.delete(moduleId)
      if (prev && !hasRefresh) { lostRefreshBoundaries.add(moduleId); queueMicrotask(() => sendFullReload?.()) }
      return null
    },
  }
}

function appLinkedPackageSourcemaps(): Plugin {
  const packageJson = JSON.parse(fs.readFileSync(path.resolve(__dirname, 'package.json'), 'utf8'))
  const linkedPackages = Object.keys({ ...packageJson.dependencies, ...packageJson.devDependencies }).flatMap((name) => {
    const installedDir = path.resolve(__dirname, 'node_modules', name)
    try {
      const realDir = fs.realpathSync(installedDir)
      return realDir.split(path.sep).includes('node_modules') ? [] : [{ installedDir, realDir }]
    } catch { return [] }
  })
  const sourceMappingUrl = /\/\/# sourceMappingURL=(\S+)\s*$/

  function installedPath(file: string) {
    const linked = linkedPackages.find(({ realDir }) => file.startsWith(realDir + path.sep))
    return linked && path.join(linked.installedDir, path.relative(linked.realDir, file))
  }
  function readSourceMap(file: string, code: string) {
    const url = sourceMappingUrl.exec(code)?.[1]
    try {
      if (url?.startsWith('data:')) return { map: JSON.parse(Buffer.from(url.split(',')[1], 'base64').toString()), mapDir: path.dirname(file) }
      if (url) { const mapFile = path.resolve(path.dirname(file), url); return { map: JSON.parse(fs.readFileSync(mapFile, 'utf8')), mapDir: path.dirname(mapFile) } }
    } catch {}
    const mappings = code.split('\n').map((_, i) => (i ? 'AACA' : 'AAAA'))
    return { map: { version: 3, sources: [file], sourcesContent: [code], names: [], mappings: mappings.join(';') }, mapDir: path.dirname(file) }
  }

  return {
    name: 'app-linked-package-sourcemaps',
    enforce: 'pre',
    load(id) {
      if (id.includes('?') || !/\.[cm]?[jt]sx?$/.test(id) || !installedPath(id)) return null
      const code = fs.readFileSync(id, 'utf8')
      const { map, mapDir } = readSourceMap(id, code)
      const sourceRoot = path.resolve(mapDir, map.sourceRoot ?? '')
      map.sources = map.sources.map((source: string) => {
        const original = path.resolve(sourceRoot, source)
        return installedPath(original) ?? original
      })
      delete map.sourceRoot
      return { code: code.replace(sourceMappingUrl, ''), map }
    },
  }
}

function appPublicDirSync(): Plugin {
  return {
    name: 'app-public-dir-sync',
    apply: 'serve',
    configureServer(server) {
      const publicDir = server.config.publicDir
      if (!publicDir) return
      const resolvedPublicDir = path.resolve(publicDir)
      const base = server.config.base || '/'
      const seenFiles = new Set<string>()
      const inFlightSyncs = new Map<string, Promise<void>>()

      function seedExisting(dir: string) {
        try {
          for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
            const full = path.join(dir, entry.name)
            if (entry.isDirectory()) seedExisting(full)
            else if (entry.isFile()) seenFiles.add(full)
          }
        } catch {}
      }
      seedExisting(resolvedPublicDir)

      const onAdd = (file: string) => {
        const resolved = path.resolve(file)
        if (resolved.startsWith(resolvedPublicDir + path.sep)) seenFiles.add(resolved)
      }
      server.watcher.on('add', onAdd)
      server.watcher.on('unlink', (file: string) => { seenFiles.delete(path.resolve(file)) })

      server.middlewares.use(async (req, _res, next) => {
        if (req.method !== 'GET' && req.method !== 'HEAD') return next()
        const rawUrl = req.url?.split('?')[0]
        if (!rawUrl || !rawUrl.startsWith(base)) return next()
        let relPath: string
        try { relPath = decodeURIComponent(rawUrl.slice(base.length)) } catch { return next() }
        if (!relPath || relPath.endsWith('/')) return next()
        const candidate = path.resolve(resolvedPublicDir, relPath)
        if (!candidate.startsWith(resolvedPublicDir + path.sep)) return next()
        if (seenFiles.has(candidate)) return next()
        try {
          if (fs.statSync(candidate).isFile()) {
            let sync = inFlightSyncs.get(candidate)
            if (!sync) {
              const listeners = server.watcher.listeners('add').filter((fn) => fn !== onAdd)
              sync = Promise.allSettled(listeners.map((fn) => (fn as (file: string) => unknown)(candidate)))
                .then(() => { seenFiles.add(candidate) })
                .finally(() => { inFlightSyncs.delete(candidate) })
              inFlightSyncs.set(candidate, sync)
            }
            await sync
          }
        } catch {}
        next()
      })
    },
  }
}
