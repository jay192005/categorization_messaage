'use strict';
/**
 * index.js — Stage 1 WhatsApp Perimeter Gatekeeper
 * -------------------------------------------------
 * All FastAPI calls now go through /api/* routes.
 * Sends POST /api/bot/heartbeat every 30 s with X-Bot-Token header.
 * Respects PUPPETEER_EXECUTABLE_PATH env for Docker/Linux deployments.
 */

require('dotenv').config();
const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const path   = require('path');
const fs     = require('fs');

const { preFilter, ALLOWED_GROUP_IDS }                 = require('./src/prefilter');
const { uploadMessage, inspectMediaHeaders, markSeen,
        sendHeartbeat, sendEdit, sendRevoke }           = require('./src/uploader');

// mediaDecryptor lives in the bot directory
const { decryptWhatsAppMedia } = require('./mediaDecryptor');

// ---------------------------------------------------------------------------
// Config
// ---------------------------------------------------------------------------
const UPLOADS_DIR   = path.join(__dirname, 'uploads');
const LOG_GROUP_IDS = (process.env.LOG_GROUP_IDS || 'false').toLowerCase() === 'true';
fs.mkdirSync(UPLOADS_DIR, { recursive: true });

// ---------------------------------------------------------------------------
// WhatsApp type → DB message_type ENUM
// ---------------------------------------------------------------------------
function waTypeToEnum(waType) {
    switch ((waType || '').toLowerCase()) {
        case 'chat':                      return 'TEXT';
        case 'image':                     return 'IMAGE';
        case 'video':                     return 'VIDEO';
        case 'audio': case 'ptt':         return 'AUDIO';
        case 'document':                  return 'DOCUMENT';
        case 'poll_creation': case 'poll':return 'POLL';
        case 'vcard': case 'multi_vcard':
        case 'location':                  return 'OTHER';
        default:                          return 'OTHER';
    }
}

// ---------------------------------------------------------------------------
// Media download helpers
// ---------------------------------------------------------------------------
function isExtractableMime(mime) {
    return Boolean(mime) && (
        mime.startsWith('image/') ||
        mime.startsWith('application/') ||
        mime.startsWith('text/')
    );
}

function getMediaFields(msg) {
    const d = msg._data;
    if (!d) return null;
    const directPath = d.directPath || null;
    const mediaKey   = d.mediaKey || msg.mediaKey || null;
    const mimetype   = d.mimetype || null;
    if (!directPath || !mediaKey) return null;
    if (!isExtractableMime(mimetype)) return null;
    return { directPath, mediaKey, mimetype, mediaType: msg.type || 'image' };
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function tryDirectDecrypt(msg) {
    const fields = getMediaFields(msg);
    if (!fields) return null;
    try {
        const r = await decryptWhatsAppMedia({ ...fields, messageId: msg.id.id, outputDir: UPLOADS_DIR });
        if (r?.data?.length > 100) return r;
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
                         mimetype: m.mimetype || null, mediaType: m.type || 'image' };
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
        fs.writeFileSync(fp, Buffer.from(media.data, 'base64'));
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
// Puppeteer config — respects PUPPETEER_EXECUTABLE_PATH for Docker/Linux
// ---------------------------------------------------------------------------
const puppeteerConfig = {
    headless: true,
    defaultViewport: null,
    args: ['--no-sandbox', '--disable-setuid-sandbox',
           '--disable-blink-features=AutomationControlled'],
};
if (process.env.PUPPETEER_EXECUTABLE_PATH) {
    puppeteerConfig.executablePath = process.env.PUPPETEER_EXECUTABLE_PATH;
}

// ---------------------------------------------------------------------------
// WhatsApp Client
// ---------------------------------------------------------------------------
const client = new Client({
    authStrategy: new LocalAuth({ dataPath: path.join(__dirname, '.wwebjs_auth') }),
    puppeteer:    puppeteerConfig,
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
});

client.on('qr', qr => {
    console.log('📱 Scan the QR code:');
    qrcode.generate(qr, { small: true });
});

client.on('ready', async () => {
    console.log('✅ WhatsApp client ready.');
    console.log(`   Allowed groups : ${ALLOWED_GROUP_IDS.length ? ALLOWED_GROUP_IDS.join(', ') : '(all)'}`);
    console.log(`   Uploads dir    : ${UPLOADS_DIR}`);
    console.log(`   FastAPI URL    : ${process.env.FASTAPI_URL || 'http://127.0.0.1:8000'}`);

    if (LOG_GROUP_IDS) {
        try {
            const chats  = await client.getChats();
            const groups = chats.filter(c => c.isGroup);
            console.log('\n📋 Joined groups (set ALLOWED_GROUP_IDS in .env):');
            groups.forEach(g => console.log(`   ${g.name}  →  ${g.id._serialized}`));
        } catch (e) { console.error('Could not list groups:', e.message); }
    }

    // Start 30-second heartbeat to FastAPI
    setInterval(sendHeartbeat, 30_000);
    sendHeartbeat();  // immediate first ping
});

// ---------------------------------------------------------------------------
// MESSAGE HANDLER
// ---------------------------------------------------------------------------
client.on('message_create', async msg => {
    let chat;
    try { chat = await msg.getChat(); } catch { return; }

    const { pass, reason } = preFilter(msg, chat);
    if (!pass) {
        console.log(`⏭  Dropped [${msg.type}] — ${reason}`);
        return;
    }

    console.log(`\n📨 MESSAGE  type=${msg.type}  hasMedia=${msg.hasMedia}  body="${(msg.body||'').slice(0,70)}"`);

    const contact    = await msg.getContact().catch(() => null);
    const senderName = contact?.pushname || contact?.name || msg.author || msg.from || 'unknown';

    let quotedText = null;
    if (msg.hasQuotedMsg) {
        try {
            const q = await msg.getQuotedMessage();
            if (q?.body) quotedText = q.body;
        } catch { /* uncached parent — skip */ }
    }

    let rawText    = msg.body || '';
    let waTypeHint = waTypeToEnum(msg.type);

    if (msg.type === 'poll_creation') {
        const poll     = msg._data?.pollCreationMessageV3 || msg._data?.poll || {};
        const question = poll.name || poll.question || '';
        const options  = (poll.options || []).map(o => o.name || o).join(', ');
        rawText    = `Poll: ${question}${options ? ' | Options: ' + options : ''}`;
        waTypeHint = 'POLL';
    }
    if (msg.type === 'scheduled_event_creation') {
        const ev   = msg._data?.scheduledEvent || {};
        rawText    = `Event: ${ev.name || ''} ${ev.description ? '— ' + ev.description : ''}`.trim();
        waTypeHint = 'POLL';
    }

    let eventHint = null;
    if (msg.type === 'vcard' || msg.type === 'multi_vcard') {
        const vcard = msg._data?.vcardList?.[0] || {};
        rawText   = `Contact: ${vcard.displayName || vcard.name || ''}`.trim();
        eventHint = 'CONTACT_OR_LOCATION';
    }
    if (msg.type === 'location') {
        const loc  = msg._data?.loc || {};
        rawText    = `Location: ${loc.name || loc.address || `${loc.lat},${loc.lng}` || ''}`.trim();
        eventHint  = 'CONTACT_OR_LOCATION';
    }

    let firewall = { action: 'download' };
    if (msg.hasMedia) {
        firewall = inspectMediaHeaders(msg);
        console.log(`   [Firewall] action=${firewall.action}${firewall.note ? '  — ' + firewall.note : ''}`);
    }

    let mediaSavedPath = null;
    let mediaMime      = null;
    let mediaName      = msg._data?.filename || msg._data?.displayName || null;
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

    if (mediaSavedPath && rawText.trim()) params.message_type = 'MIXED';

    if (!params.text.trim() && !params.media_saved_path && !quotedText && !eventHint) {
        console.log('   ⚠️  Nothing to classify — skipping');
        return;
    }

    console.log(`   → FastAPI  type=${params.message_type}  binary=${mediaSavedPath ? 'yes' : 'no'}`);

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
            console.error('   ❌ FastAPI not running — start: python -m uvicorn backend.app.main:app --port 8000');
        } else {
            console.error('   ❌ Upload error:', err.message);
        }
    }
});

// ---------------------------------------------------------------------------
// Live Edit & Revoke Sync
// ---------------------------------------------------------------------------
client.on('message_revoke_everyone', async (after, before) => {
    const targetId = before?.id?._serialized || after?.id?._serialized;
    if (!targetId) return;

    try {
        const chat = before ? await client.getChatById(before.id.remote) : null;
        if (chat && ALLOWED_GROUP_IDS.length > 0 &&
            !ALLOWED_GROUP_IDS.includes(chat.id._serialized)) return;
    } catch { /* chat lookup failed — proceed anyway */ }

    const msgId = targetId.split('_')[2] || targetId;
    console.log(`\n🗑  REVOKE  ${msgId}`);
    try {
        await sendRevoke(msgId);
        console.log('   ✅ Marked ARCHIVED in DB');
    } catch (e) {
        console.error('   ❌ Revoke sync failed:', e.message);
    }
});

client.on('message_edit', async (msg, newBody) => {
    let chat;
    try { chat = await msg.getChat(); } catch { return; }

    if (ALLOWED_GROUP_IDS.length > 0 && !ALLOWED_GROUP_IDS.includes(chat.id._serialized)) return;

    console.log(`\n✏️  EDIT  ${msg.id.id}  new="${(newBody || '').slice(0, 60)}"`);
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
