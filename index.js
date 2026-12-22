'use strict';
/**
 * index.js — Stage 1 WhatsApp Perimeter Gatekeeper
 * -------------------------------------------------
 * Wires whatsapp-web.js to src/prefilter.js (noise drop) and
 * src/uploader.js (size firewall + multipart streaming + dedup cache).
 *
 * All 7 bandwidth/resource optimization rules are enforced here and in src/.
 * No base64 JSON, no media download before pre-checks pass.
 */

require('dotenv').config();
const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode    = require('qrcode-terminal');
const path      = require('path');
const fs        = require('fs');

const { preFilter, ALLOWED_GROUP_IDS } = require('./src/prefilter');
const { uploadMessage, inspectMediaHeaders, markSeen,
        sendHeartbeat, sendEdit, sendRevoke } = require('./src/uploader');
const { decryptWhatsAppMedia } = require('./mediaDecryptor');

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------
const UPLOADS_DIR  = path.join(__dirname, 'uploads');
const LOG_GROUP_IDS = (process.env.LOG_GROUP_IDS || 'false').toLowerCase() === 'true';
fs.mkdirSync(UPLOADS_DIR, { recursive: true });

// ---------------------------------------------------------------------------
// Survival guards — whatsapp-web.js occasionally leaves unhandled promise
// rejections ("auth timeout", protocol races). Log and keep running instead
// of crashing the whole bot (which also stops heartbeats/classification).
// ---------------------------------------------------------------------------
process.on('unhandledRejection', r =>
    console.error('⚠️  Unhandled rejection (ignored):', (r && r.message) || r));
process.on('uncaughtException', e =>
    console.error('⚠️  Uncaught exception (ignored):', (e && e.message) || e));

// Per-message dedup: 'message' and 'message_create' both fire for incoming
// messages in wwebjs 1.34.x, so every image was processed twice.
const _processed = new Set();
const _PROCESSED_CAP = 5000;

// ---------------------------------------------------------------------------
// WhatsApp type → DB message_type ENUM
// ---------------------------------------------------------------------------
function waTypeToEnum(waType) {
    switch ((waType || '').toLowerCase()) {
        case 'chat':                     return 'TEXT';
        case 'image':                    return 'IMAGE';
        case 'video':                    return 'VIDEO';
        case 'audio': case 'ptt':        return 'AUDIO';
        case 'document':                 return 'DOCUMENT';
        case 'poll_creation':
        case 'poll':                     return 'POLL';
        case 'vcard': case 'multi_vcard':
        case 'location':                 return 'OTHER';
        default:                         return 'OTHER';
    }
}

// ---------------------------------------------------------------------------
// Media download — 3-method fallback chain (image + documents only)
// ---------------------------------------------------------------------------
function isExtractableMime(mime) {
    return Boolean(mime) && (
        mime.startsWith('image/') ||
        mime.startsWith('audio/') ||
        mime.startsWith('application/') ||
        mime.startsWith('text/')
    );
}

function getMediaFields(msg) {
    const d = msg._data;
    if (!d) return null;
    const directPath = d.directPath || null;
    let mediaKey     = d.mediaKey || msg.mediaKey || null;
    const mimetype   = d.mimetype || null;
    if (!directPath || !mediaKey) return null;
    if (!isExtractableMime(mimetype)) return null;

    // whatsapp-web.js sometimes gives mediaKey as a byte-array object instead
    // of a base64 string — normalise it so the decryptor always gets a string.
    if (typeof mediaKey !== 'string') {
        try {
            const buf = Buffer.isBuffer(mediaKey)
                ? mediaKey
                : Buffer.from(Object.values(mediaKey));
            mediaKey = buf.toString('base64');
        } catch (e) {
            console.error('  [Media] mediaKey normalisation failed:', e.message);
            return null;
        }
    }

    return { directPath, mediaKey, mimetype, mediaType: msg.type === 'ptt' ? 'audio' : (msg.type || 'image') };
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function tryDirectDecrypt(msg) {
    const fields = getMediaFields(msg);
    if (!fields) {
        const d = msg._data || {};
        console.log(`  [Media] M1 skip — directPath=${!!d.directPath} mediaKey=${!!( d.mediaKey||msg.mediaKey)} mime=${d.mimetype||'?'}`);
        return null;
    }
    try {
        const r = await decryptWhatsAppMedia({ ...fields, messageId: msg.id.id, outputDir: UPLOADS_DIR });
        if (r?.data?.length > 100) return r;
        console.log('  [Media] M1 decrypt returned empty data');
    } catch (e) { console.error('  [Media] M1 error:', e.message); }
    return null;
}

async function tryPuppeteerFields(msg, pupPage) {
    try {
        const fields = await pupPage.evaluate(id => {
            try {
                const m = window.require('WAWebCollections').Msg.get(id);
                if (!m) return null;
                return { directPath: m.directPath || null, mediaKey: m.mediaKey || null,
                         mimetype: m.mimetype || null, mediaType: m.type === 'ptt' ? 'audio' : (m.type || 'image') };
            } catch { return null; }
        }, msg.id._serialized);

        if (!fields?.directPath || !fields?.mediaKey) return null;
        if (!isExtractableMime(fields.mimetype)) return { skip: true };
        const r = await decryptWhatsAppMedia({ ...fields, messageId: msg.id.id, outputDir: UPLOADS_DIR });
        if (r?.data?.length > 100) return r;
    } catch (e) { console.error('  [Media] M2 error:', e.message); }
    return null;
}

async function tryBuiltinDownload(msg) {
    try {
        const media = await msg.downloadMedia();
        if (!media?.data || !media?.mimetype) return null;
        if (!isExtractableMime(media.mimetype)) return { skip: true };
        const ext  = (media.mimetype.split('/')[1] || 'bin').split(';')[0];
        const name = msg.id.id.replace(/[^a-zA-Z0-9_-]/g, '_');
        const fp   = path.join(UPLOADS_DIR, `${name}.${ext}`);
        require('fs').writeFileSync(fp, Buffer.from(media.data, 'base64'));
        return { data: media.data, mimetype: media.mimetype, savedPath: fp };
    } catch (e) { console.error('  [Media] M3 error:', e.message); }
    return null;
}

async function downloadMedia(msg, pupPage) {
    await sleep(2000);
    const m1 = await tryDirectDecrypt(msg);
    if (m1?.skip) return null;
    if (m1?.data) return m1;

    await sleep(1500);
    const m2 = await tryPuppeteerFields(msg, pupPage);
    if (m2?.skip) return null;
    if (m2?.data) return m2;

    await sleep(1500);
    const m3 = await tryBuiltinDownload(msg);
    if (m3?.skip) return null;
    if (m3?.data) return m3;

    console.error('  [Media] ❌ All methods failed');
    return null;
}

// ---------------------------------------------------------------------------
// WhatsApp Client
// ---------------------------------------------------------------------------
const client = new Client({
    authStrategy: new LocalAuth(),
    puppeteer: {
        headless: true,
        executablePath: 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
        defaultViewport: null,
        args: [
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-blink-features=AutomationControlled',
            '--disable-dev-shm-usage',
            '--no-proxy-server',
            '--ignore-certificate-errors',
            '--disable-web-security',
        ],
    },
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
});

client.on('qr', qr => {
    console.log('📱 Scan the QR code:');
    qrcode.generate(qr, { small: true });
});

client.on('ready', async () => {
    console.log('✅ WhatsApp client ready.');
    console.log(`   Allowed groups: ${ALLOWED_GROUP_IDS.length ? ALLOWED_GROUP_IDS.join(', ') : '(all)'}`);
    console.log(`   Uploads dir   : ${UPLOADS_DIR}`);

    if (LOG_GROUP_IDS) {
        console.log('   Waiting 8s for chat sync before listing groups…');
        await new Promise(r => setTimeout(r, 8000));
        try {
            const probeResult = await client.pupPage.evaluate(() => {
                try {
                    const store = window.require('WAWebCollections');
                    const col = store.Chat;
                    const arr = typeof col.getModelsArray === 'function' ? col.getModelsArray()
                              : typeof col.models !== 'undefined'        ? [...col.models]
                              : [];
                    if (arr.length === 0) return { error: 'empty array' };

                    // Sample first item to see what properties are available
                    const sample = arr[0];
                    const sampleKeys = Object.keys(sample).slice(0, 30);
                    const sampleId   = sample.id?._serialized || String(sample.id);

                    // Find groups by ID pattern (@g.us) since isGroup may not exist
                    const groups = arr
                        .filter(c => {
                            const id = c.id?._serialized || String(c.id);
                            return id.endsWith('@g.us');
                        })
                        .map(c => ({
                            name: c.name || c.formattedTitle || c.id?._serialized || '',
                            id:   c.id?._serialized || String(c.id),
                        }));

                    return { total: arr.length, sampleKeys, sampleId, groups };
                } catch (e) {
                    return { error: e.message };
                }
            });

            if (probeResult?.error) {
                console.error('   Probe error:', probeResult.error);
            } else if (Array.isArray(probeResult?.groups) && probeResult.groups.length > 0) {
                console.log('\n📋 Joined groups (copy the ID → ALLOWED_GROUP_IDS in .env):');
                probeResult.groups.forEach(g => console.log(`   "${g.name}"  →  ${g.id}`));
            } else {
                console.log(`   total chats=${probeResult?.total}, sample id=${probeResult?.sampleId}`);
                console.log('   sample keys:', probeResult?.sampleKeys?.join(', '));
                console.log('   Send any message from your target group — the ID will appear below.');
            }
        } catch (e) {
            console.error('   Probe failed:', e.message);
        }
    }

    // Heartbeat — keeps "Bot Online" green in the NoticeFlow dashboard
    sendHeartbeat();
    setInterval(sendHeartbeat, 30_000);
});

// ---------------------------------------------------------------------------
// MESSAGE HANDLER — only processes messages from the target group
// ---------------------------------------------------------------------------
const _handleMessage = async msg => {

    // ── Early exit: ignore own messages immediately ───────────────────────
    if (msg.fromMe) return;

    // ── Early exit: check group ID directly from msg.from ────────────────
    // msg.from is the group JID for group messages — no API call needed.
    // This filters out ALL non-target messages before any async work.
    const remoteId = msg.from || msg.id?.remote?._serialized || '';
    if (!remoteId.endsWith('@g.us')) return; // not a group message
    if (ALLOWED_GROUP_IDS.length > 0 && !ALLOWED_GROUP_IDS.includes(remoteId)) {
        return; // wrong group — silently ignore
    }

    // ── Dedup: 'message' + 'message_create' both deliver incoming messages.
    //    Process each WhatsApp message id exactly once.
    const msgKey = msg.id?.id;
    if (!msgKey || _processed.has(msgKey)) return;
    _processed.add(msgKey);
    if (_processed.size > _PROCESSED_CAP)
        _processed.delete(_processed.values().next().value);

    // ── Resolve chat object (needed for preFilter & sender name) ─────────
    let chat;
    try {
        chat = await msg.getChat();
    } catch (e) {
        // whatsapp-web.js v1.34 throws "r" on getChat() — use fallback
        chat = {
            id:      { _serialized: remoteId },
            name:    'Department Group',
            isGroup: true,
        };
    }

    console.log(`\n🔍 TARGET GROUP MSG  id=${remoteId}  type=${msg.type}  body="${(msg.body||'').slice(0,60)}"`);

    // ── preFilter: noise types, status/broadcast, filler text ────────────
    const { pass, reason } = preFilter(msg, chat);
    if (!pass) {
        console.log(`⏭  Dropped [${msg.type}] — ${reason}`);
        return;
    }

    console.log(`\n📨 MESSAGE  type=${msg.type}  hasMedia=${msg.hasMedia}  body="${(msg.body||'').slice(0,70)}"`);

    // ── Sender name ───────────────────────────────────────────────────────
    const contact    = await msg.getContact().catch(() => null);
    const senderName = contact?.pushname || contact?.name || msg.author || msg.from || 'unknown';

    // ── Quoted parent text (try/catch — may be uncached) ─────────────────
    let quotedText = null;
    if (msg.hasQuotedMsg) {
        try {
            const q = await msg.getQuotedMessage();
            if (q?.body) quotedText = q.body;
        } catch { /* uncached parent — skip */ }
    }

    // ── Poll / scheduled event → format into raw_text ────────────────────
    let rawText    = msg.body || '';
    let waTypeHint = waTypeToEnum(msg.type);

    if (msg.type === 'poll_creation') {
        const poll = msg._data?.pollCreationMessageV3 || msg._data?.poll || {};
        const question = poll.name || poll.question || '';
        const options  = (poll.options || []).map(o => o.name || o).join(', ');
        rawText    = `Poll: ${question}${options ? ' | Options: ' + options : ''}`;
        waTypeHint = 'POLL';
    }
    if (msg.type === 'scheduled_event_creation') {
        const ev = msg._data?.scheduledEvent || {};
        rawText    = `Event: ${ev.name || ''} ${ev.description ? '— ' + ev.description : ''}`.trim();
        waTypeHint = 'POLL';   // DB ENUM has POLL; scheduled events map here
    }

    // ── vcard / location → extract readable text ─────────────────────────
    let eventHint = null;
    if (msg.type === 'vcard' || msg.type === 'multi_vcard') {
        const vcard  = msg._data?.vcardList?.[0] || {};
        rawText    = `Contact: ${vcard.displayName || vcard.name || ''}`.trim();
        eventHint  = 'CONTACT_OR_LOCATION';
    }
    if (msg.type === 'location') {
        const loc  = msg._data?.loc || {};
        rawText    = `Location: ${loc.name || loc.address || `${loc.lat},${loc.lng}` || ''}`.trim();
        eventHint  = 'CONTACT_OR_LOCATION';
    }

    // ── R2 + R5: Pre-download size / extension firewall ──────────────────
    let firewall = { action: 'download' };
    if (msg.hasMedia) {
        firewall = inspectMediaHeaders(msg);
        console.log(`   [Firewall] action=${firewall.action}${firewall.note ? '  — ' + firewall.note : ''}`);
    }

    // ── Media download (only if firewall says 'download') ─────────────────
    let mediaSavedPath = null;
    let mediaMime      = null;
    let mediaName      = msg._data?.filename || msg._data?.displayName || null;
    if (!mediaName && (msg.type === 'audio' || msg.type === 'ptt')) {
        mediaName = `voicenote_${(msg.id.id || '').replace(/[^a-zA-Z0-9]/g, '').slice(-12)}.ogg`;
    }
    let mediaSize      = msg._data?.fileSize
                      || (msg._data?.fileLength ? parseInt(msg._data.fileLength, 10) : null);

    if (msg.hasMedia && firewall.action === 'download') {
        const media = await downloadMedia(msg, client.pupPage);
        if (media?.savedPath) {
            mediaSavedPath = media.savedPath;
            mediaMime      = media.mimetype || null;
            console.log(`   Media saved → ${mediaSavedPath}`);
        } else {
            console.log('   Media unavailable — classifying by caption only');
        }
    }

    // ── Build upload params ───────────────────────────────────────────────
    const params = {
        message_id:       msg.id.id,
        sender_name:      senderName,
        source_group_id:  chat.id._serialized,
        source_group:     chat.name || chat.id._serialized,
        timestamp:        msg.timestamp,
        message_type:     waTypeHint,
        text:             rawText,
        quoted_text:      quotedText,
        media_saved_path: mediaSavedPath,
        media_mime_type:  mediaMime,
        media_filename:   mediaName,
        media_size_bytes: mediaSize,
        bypass_reason:    firewall.action === 'bypass'       ? firewall.note
                        : firewall.action === 'caption_only' ? firewall.note
                        : null,
    };

    // ── Adjust message_type for mixed (caption + media) ──────────────────
    if (mediaSavedPath && rawText.trim()) params.message_type = 'MIXED';

    // ── Empty-content guard ────────────────────────────────────────────────
    // Media messages whose binary could NOT be downloaded (CDN unreachable,
    // decrypt failure) are still forwarded with a bypass_reason so the backend
    // stores them (BYPASSED → PENDING_REVIEW) and they appear in the Admin
    // Queue — never silently dropped. Truly empty text messages are skipped.
    if (!params.text.trim() && !params.media_saved_path && !quotedText && !eventHint) {
        if (msg.hasMedia) {
            params.bypass_reason =
                `Media download failed (${params.message_type}) — CDN unreachable; review in WhatsApp`;
            console.log('   ⚠️  Media not retrieved — forwarding to Admin Queue');
        } else {
            console.log('   ⚠️  Nothing to classify — skipping');
            return;
        }
    }

    console.log(`   → FastAPI  type=${params.message_type}  binary=${mediaSavedPath ? 'yes' : 'no'}`);

    // ── Upload ────────────────────────────────────────────────────────────
    try {
        const data = await uploadMessage(params);

        if (data?.duplicate) {
            console.log('   ♻️  Duplicate — already in DB');
        } else if (data?.routing) {
            const r = data.routing;
            console.log(
                `   ✅ Saved → action=${r.action}` +
                ` | cats=${JSON.stringify(r.categories || [])}` +
                ` | conf=${r.top_confidence}%` +
                ` | model=${r.model_used}` +
                ` | status=${r.status}`
            );
        } else {
            console.log('   Response:', JSON.stringify(data));
        }

    } catch (err) {
        if (err.response) {
            console.error(`   ❌ FastAPI ${err.response.status}:`,
                err.response.data?.detail || JSON.stringify(err.response.data));
        } else if (err.code === 'ECONNREFUSED') {
            console.error('   ❌ FastAPI not running — start: python main.py');
        } else {
            console.error('   ❌ Upload error:', err.message);
        }
    }
};

// Register on both events — 'message' catches incoming from others,
// 'message_create' catches self-sent (dropped by fromMe guard anyway).
client.on('message',        _handleMessage);
client.on('message_create', _handleMessage);

// ---------------------------------------------------------------------------
// Live Edit & Revoke Sync
// ---------------------------------------------------------------------------
client.on('message_revoke_everyone', async (after, before) => {
    const targetId = before?.id?._serialized || after?.id?._serialized;
    if (!targetId) return;

    // Allowlist check for the revoke chat
    try {
        const chat = before
            ? await client.getChatById(before.id.remote)
            : null;
        if (chat && ALLOWED_GROUP_IDS.length > 0 &&
            !ALLOWED_GROUP_IDS.includes(chat.id._serialized)) return;
    } catch { /* chat lookup failed — proceed anyway */ }

    console.log(`\n🗑  REVOKE  ${targetId}`);
    try {
        const msgId = targetId.split('_')[2] || targetId;
        await sendRevoke(msgId);
        console.log(`   ✅ Marked ARCHIVED in DB`);
    } catch (e) {
        console.error('   ❌ Revoke sync failed:', e.message);
    }
});

client.on('message_edit', async (msg, newBody, prevBody) => {
    let chat;
    try { chat = await msg.getChat(); } catch { return; }

    if (ALLOWED_GROUP_IDS.length > 0 && !ALLOWED_GROUP_IDS.includes(chat.id._serialized)) return;

    console.log(`\n✏️  EDIT  ${msg.id.id}  new="${newBody?.slice(0, 60)}"`);
    try {
        await sendEdit(msg.id.id, newBody);
        console.log('   ✅ Edit synced to DB');
    } catch (e) {
        console.error('   ❌ Edit sync failed:', e.message);
    }
});

// ---------------------------------------------------------------------------
// Startup
// ---------------------------------------------------------------------------
client.initialize();
