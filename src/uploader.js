'use strict';
/**
 * src/uploader.js — HTTP uploader with multipart streaming, dedup cache,
 *                   size/extension firewall, and single backoff retry.
 *
 * Routes (all under /api):
 *   POST  /api/classify_multipart  (with binary file — saves to DB)
 *   POST  /api/classify_payload    (JSON only, no file — saves to DB)
 *   PATCH /api/notices/edit
 *   PATCH /api/notices/revoke
 *   POST  /api/bot/heartbeat     (sent every 30 s — keeps sidebar "Bot Online" green)
 */

const fs       = require('fs');
const path     = require('path');
const FormData = require('form-data');
const axios    = require('axios');

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------
const FASTAPI_URL  = (process.env.FASTAPI_URL || 'http://127.0.0.1:8000').replace(/\/$/, '');
const BOT_TOKEN    = process.env.BOT_TOKEN  || '';
const MAX_MEDIA_MB = parseInt(process.env.MAX_MEDIA_MB  || '5',  10);
const MAX_VIDEO_MB = parseInt(process.env.MAX_VIDEO_MB  || '10',  10);
const MAX_AUDIO_MB = parseInt(process.env.MAX_AUDIO_MB  || '10',  10);
const DEDUP_LIMIT  = 2000;

const BLOCKED_EXTS = new Set(['.exe', '.apk', '.bat', '.msi', '.sh', '.dll', '.cmd',
                               '.scr', '.vbs', '.ps1', '.com', '.pif']);

// ---------------------------------------------------------------------------
// Dedup cache
// ---------------------------------------------------------------------------
const _seenIds = new Set();

function isDuplicate(messageId) { return _seenIds.has(messageId); }

function markSeen(messageId) {
    _seenIds.add(messageId);
    if (_seenIds.size > DEDUP_LIMIT)
        _seenIds.delete(_seenIds.values().next().value);
}

// ---------------------------------------------------------------------------
// Size & extension firewall
// ---------------------------------------------------------------------------
function inspectMediaHeaders(msg) {
    const mime    = msg._data?.mimetype || '';
    const fname   = msg._data?.filename || msg._data?.displayName || '';
    const ext     = path.extname(fname).toLowerCase();
    const bytes   = msg._data?.fileSize || (msg._data?.fileLength ? parseInt(msg._data.fileLength, 10) : 0);
    const mb      = bytes / (1024 * 1024);
    const caption = (msg.body || '').trim();

    if (BLOCKED_EXTS.has(ext)) {
        const note = `Blocked extension ${ext} — binary not transferred`;
        return caption ? { action: 'caption_only', note } : { action: 'bypass', note };
    }
    if (mime.startsWith('video/') || msg.type === 'video') {
        if (mb > MAX_VIDEO_MB) {
            const note = `Video exceeds ${MAX_VIDEO_MB} MB — binary skipped, caption only`;
            return caption ? { action: 'caption_only', note }
                           : { action: 'bypass', note: `Video ${mb.toFixed(1)} MB, no caption — BYPASSED` };
        }
        if (!caption) return { action: 'bypass', note: 'Video without caption — BYPASSED' };
    }
    if (mime.startsWith('audio/') || msg.type === 'ptt' || msg.type === 'audio') {
        if (bytes > 0 && mb > MAX_AUDIO_MB) {
            const note = `Voice note exceeds ${MAX_AUDIO_MB} MB — binary skipped`;
            return caption ? { action: 'caption_only', note } : { action: 'bypass', note };
        }
        // Small voice note — download & upload so the Admin Queue can play it
        return { action: 'download' };
    }
    if (bytes > 0 && mb > MAX_MEDIA_MB) {
        const note = `File ${mb.toFixed(1)} MB exceeds MAX_MEDIA_MB ${MAX_MEDIA_MB} — binary skipped`;
        return caption ? { action: 'caption_only', note } : { action: 'bypass', note };
    }
    return { action: 'download' };
}

// ---------------------------------------------------------------------------
// Axios instance (keep-alive, 30 s timeout, optional bot token header)
// ---------------------------------------------------------------------------
const _commonHeaders = BOT_TOKEN ? { 'X-Bot-Token': BOT_TOKEN } : {};

const _http = axios.create({
    baseURL:   FASTAPI_URL,
    timeout:   120_000,  // 120 s — covers ARM64 Oracle Cloud where OCR runs ~2× slower than x86
    headers:   _commonHeaders,
    httpAgent:  new (require('http').Agent)({ keepAlive: true }),
    httpsAgent: new (require('https').Agent)({ keepAlive: true }),
});

// ---------------------------------------------------------------------------
// Backoff retry
// ---------------------------------------------------------------------------
async function _post(urlPath, data, extraHeaders = {}, retries = 1) {
    try {
        return await _http.post(urlPath, data, { headers: extraHeaders });
    } catch (err) {
        const transient = err.code === 'ECONNRESET' || err.code === 'ECONNREFUSED' ||
                          (err.response && err.response.status >= 500);
        if (retries > 0 && transient) {
            console.warn(`  [Upload] transient error (${err.code || err.response?.status}), retrying in 2 s…`);
            await new Promise(r => setTimeout(r, 2000));
            return _post(urlPath, data, extraHeaders, retries - 1);
        }
        throw err;
    }
}

// ---------------------------------------------------------------------------
// Heartbeat — call every 30 s to keep "Bot Online" green in the dashboard
// ---------------------------------------------------------------------------
async function sendHeartbeat() {
    try {
        await _post('/api/bot/heartbeat', {});
        console.log('  [Heartbeat] ✓');
    } catch {
        // silent — bot continues even if backend is briefly unreachable
    }
}

// ---------------------------------------------------------------------------
// Main upload
// ---------------------------------------------------------------------------
async function uploadMessage(params) {
    const {
        message_id, sender_name, source_group_id, source_group,
        timestamp, message_type, text, quoted_text,
        media_saved_path, media_mime_type, media_filename,
        media_size_bytes, bypass_reason,
    } = params;

    if (isDuplicate(message_id))
        return { duplicate: true, message_id, source: 'local_cache' };

    const hasDisk = media_saved_path && fs.existsSync(media_saved_path);

    if (hasDisk) {
        const form = new FormData();
        form.append('message_id',       message_id);
        form.append('sender_name',      sender_name);
        form.append('timestamp',        String(timestamp));
        form.append('message_type',     message_type);
        if (source_group_id)  form.append('source_group_id',  source_group_id);
        if (source_group)     form.append('source_group',     source_group);
        if (text)             form.append('text',             text);
        if (quoted_text)      form.append('quoted_text',      quoted_text);
        if (media_filename)   form.append('media_filename',   media_filename);
        if (media_mime_type)  form.append('media_mime_type',  media_mime_type);
        if (media_size_bytes) form.append('media_size_bytes', String(media_size_bytes));
        if (bypass_reason)    form.append('bypass_reason',    bypass_reason);
        form.append('file', fs.createReadStream(media_saved_path), {
            filename:    media_filename || path.basename(media_saved_path),
            contentType: media_mime_type || 'application/octet-stream',
        });
        const resp = await _post('/api/classify_multipart', form, form.getHeaders());
        // Delete the local temp file — main.py has already streamed its own
        // permanent copy into uploads/. Keeping the decryptor copy is redundant.
        try { fs.unlinkSync(media_saved_path); } catch { /* ignore */ }
        if (resp.data?.duplicate) return { duplicate: true, message_id, source: 'server' };
        markSeen(message_id);
        return resp.data;
    } else {
        const payload = {
            message_id, sender_name, source_group_id, source_group,
            timestamp, message_type,
            text:             text             || '',
            quoted_text:      quoted_text      || null,
            media_filename:   media_filename   || null,
            media_mime_type:  media_mime_type  || null,
            media_size_bytes: media_size_bytes || null,
            media_path:       null,
            bypass_reason:    bypass_reason    || null,
        };
        const resp = await _post('/api/classify_payload', payload);
        if (resp.data?.duplicate) return { duplicate: true, message_id, source: 'server' };
        markSeen(message_id);
        return resp.data;
    }
}

// ---------------------------------------------------------------------------
// Patch helpers used by index.js revoke/edit handlers
// ---------------------------------------------------------------------------
async function sendEdit(whatsapp_message_id, new_text) {
    return _http.patch('/api/notices/edit', { whatsapp_message_id, new_text });
}

async function sendRevoke(whatsapp_message_id) {
    return _http.patch('/api/notices/revoke', { whatsapp_message_id });
}

module.exports = {
    uploadMessage, inspectMediaHeaders, isDuplicate, markSeen,
    sendHeartbeat, sendEdit, sendRevoke,
    FASTAPI_URL,
};
