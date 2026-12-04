const { Client, LocalAuth } = require('whatsapp-web.js');
const qrcode = require('qrcode-terminal');
const axios  = require('axios');
const fs     = require('fs');
const path   = require('path');
const { decryptWhatsAppMedia } = require('./mediaDecryptor');

// ---------------------------------------------------------
// CONFIGURATION
// ---------------------------------------------------------
const TARGET_GROUP_ID     = "120363412868566160@g.us";
const FASTAPI_WEBHOOK_URL = "http://localhost:8000/classify_payload";
const IMAGES_DIR          = path.join(__dirname, 'images');

// Ensure images folder exists
if (!fs.existsSync(IMAGES_DIR)) fs.mkdirSync(IMAGES_DIR, { recursive: true });

// ---------------------------------------------------------
// HELPERS
// ---------------------------------------------------------
const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));

/**
 * Reads media fields from the WhatsApp message's raw _data object.
 * These fields are set by whatsapp-web.js from the WA protobuf message.
 * Returns null if media info is not available yet.
 */
function getMediaFields(msg) {
    // _data is the raw message object populated by whatsapp-web.js
    const d = msg._data;
    if (!d) return null;

    const directPath = d.directPath || null;
    const mediaKey   = d.mediaKey   || msg.mediaKey || null;   // base64 string
    const mimetype   = d.mimetype   || null;
    const mediaType  = msg.type     || 'image';

    if (!directPath || !mediaKey) return null;
    if (!mimetype || !mimetype.startsWith('image/')) return null; // only images for OCR

    return { directPath, mediaKey, mimetype, mediaType };
}

/**
 * PRIMARY: Node.js CDN download + AES decrypt (no Puppeteer involvement).
 * Uses msg._data.directPath + msg._data.mediaKey directly — no evaluate() call.
 * This bypasses the broken WAWebDownloadManager entirely.
 */
async function tryDirectDecrypt(msg) {
    console.log('  [Media] Method 1: Direct CDN decrypt...');

    const fields = getMediaFields(msg);
    if (!fields) {
        console.log('  [Media] Method 1: directPath/mediaKey not available on message');
        return null;
    }

    try {
        const result = await decryptWhatsAppMedia({
            ...fields,
            messageId: msg.id.id,
        });
        if (result && result.data && result.data.length > 100) {
            const kb = Math.round(result.data.length * 0.75 / 1024);
            console.log(`  [Media] ✅ Method 1 success (${result.mimetype} ~${kb}KB) → ${result.savedPath}`);
            return result;
        }
    } catch (e) {
        console.error(`  [Media] Method 1 error: ${e.message}`);
    }
    return null;
}

/**
 * FALLBACK: Read media fields via Puppeteer pupPage.evaluate().
 * Used when _data fields are not populated by whatsapp-web.js (some WA versions).
 */
async function tryPuppeteerFields(msg, pupPage) {
    console.log('  [Media] Method 2: Read fields via Puppeteer...');
    try {
        const fields = await pupPage.evaluate((msgId) => {
            try {
                // Try WAWebCollections internal store
                const m = window.require('WAWebCollections').Msg.get(msgId);
                if (!m) return null;
                return {
                    directPath: m.directPath      || null,
                    mediaKey:   m.mediaKey        || null,   // string in WA Web
                    mimetype:   m.mimetype         || null,
                    mediaType:  m.type             || 'image',
                };
            } catch(e) {
                return null;
            }
        }, msg.id._serialized);

        if (!fields || !fields.directPath || !fields.mediaKey) {
            console.log('  [Media] Method 2: fields not available in page');
            return null;
        }
        if (!fields.mimetype || !fields.mimetype.startsWith('image/')) {
            console.log(`  [Media] Method 2: non-image (${fields.mimetype}) — skipping`);
            return { skip: true };
        }

        const result = await decryptWhatsAppMedia({
            ...fields,
            messageId: msg.id.id,
        });
        if (result && result.data && result.data.length > 100) {
            const kb = Math.round(result.data.length * 0.75 / 1024);
            console.log(`  [Media] ✅ Method 2 success (${result.mimetype} ~${kb}KB) → ${result.savedPath}`);
            return result;
        }
    } catch (e) {
        console.error(`  [Media] Method 2 error: ${e.message}`);
    }
    return null;
}

/**
 * LAST RESORT: whatsapp-web.js built-in downloadMedia() (patched).
 * May still fail with "r" but worth trying after other methods.
 */
async function tryBuiltinDownload(msg) {
    console.log('  [Media] Method 3: built-in downloadMedia()...');
    try {
        const media = await msg.downloadMedia();
        if (!media || !media.data || !media.mimetype) return null;
        if (!media.mimetype.startsWith('image/')) return { skip: true };

        // Save to disk
        const ext      = media.mimetype.split('/')[1] || 'jpg';
        const safeName = msg.id.id.replace(/[^a-zA-Z0-9_-]/g, '_');
        const filePath = path.join(IMAGES_DIR, `${safeName}.${ext}`);
        fs.writeFileSync(filePath, Buffer.from(media.data, 'base64'));

        const kb = Math.round(media.data.length * 0.75 / 1024);
        console.log(`  [Media] ✅ Method 3 success (${media.mimetype} ~${kb}KB) → ${filePath}`);
        return { data: media.data, mimetype: media.mimetype, savedPath: filePath };
    } catch (e) {
        console.error(`  [Media] Method 3 error: ${e.message}`);
    }
    return null;
}

/**
 * Master download function — tries all 3 methods in order.
 */
async function downloadImage(msg, pupPage) {
    // Short delay — let WA Web finish loading the message
    await sleep(2000);

    // Method 1: Direct Node.js CDN decrypt (fastest, most reliable)
    const m1 = await tryDirectDecrypt(msg);
    if (m1 && m1.skip) return null;
    if (m1 && m1.data) return m1;

    await sleep(1500);

    // Method 2: Puppeteer field read + CDN decrypt
    const m2 = await tryPuppeteerFields(msg, pupPage);
    if (m2 && m2.skip) return null;
    if (m2 && m2.data) return m2;

    await sleep(1500);

    // Method 3: Built-in downloadMedia() (patched, last resort)
    const m3 = await tryBuiltinDownload(msg);
    if (m3 && m3.skip) return null;
    if (m3 && m3.data) return m3;

    console.error('  [Media] ❌ All methods failed');
    return null;
}

// ---------------------------------------------------------
// CLIENT
// ---------------------------------------------------------
const client = new Client({
    authStrategy: new LocalAuth(),
    puppeteer: {
        headless: true,
        defaultViewport: null,
        args: [
            '--no-sandbox',
            '--disable-setuid-sandbox',
            '--disable-blink-features=AutomationControlled',
        ]
    },
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
});

client.on('qr', (qr) => {
    console.log('Scan the QR code:');
    qrcode.generate(qr, { small: true });
});

client.on('ready', () => {
    console.log('✅ WhatsApp Bot ready!');
    console.log(`   Group: ${TARGET_GROUP_ID}`);
    console.log(`   Images saved to: ${IMAGES_DIR}\n`);
});

// ---------------------------------------------------------
// MESSAGE HANDLER
// ---------------------------------------------------------
client.on('message_create', async (msg) => {

    if (msg.from !== TARGET_GROUP_ID && msg.to !== TARGET_GROUP_ID) return;

    console.log(`\n✅ MESSAGE DETECTED`);
    console.log(`   Type: ${msg.type} | hasMedia: ${msg.hasMedia} | Body: "${(msg.body||'').substring(0,80)}"`);

    let base64Media = null;
    let hasImage    = false;
    let savedPath   = null;

    if (msg.hasMedia) {
        const media = await downloadImage(msg, client.pupPage);
        if (media && media.data) {
            base64Media = media.data;
            hasImage    = true;
            savedPath   = media.savedPath;
        } else {
            console.log('   Image unavailable — classifying by caption only');
        }
    }

    const payload = {
        message_id:   msg.id.id,
        sender:       msg.author || msg.from,
        timestamp:    msg.timestamp,
        text:         msg.body || "",
        has_image:    hasImage,
        image_base64: base64Media,
    };

    if (!payload.text.trim() && !payload.has_image) {
        console.log('   ⚠️  Nothing to classify — skipping');
        return;
    }

    console.log(`   → FastAPI (has_image=${hasImage}, saved=${savedPath || 'none'})`);

    try {
        const response = await axios.post(FASTAPI_WEBHOOK_URL, payload, {
            timeout:          90000,
            maxContentLength: 50 * 1024 * 1024,
            maxBodyLength:    50 * 1024 * 1024,
        });

        const data = response.data;
        if (data.status === 'ignored' || data.action === 'NOOP') {
            console.log(`   Ignored: ${data.reason}`);
        } else if (data.status === 'duplicate_skipped') {
            console.log('   Duplicate — already in DB');
        } else if (data.routing) {
            console.log(`   ✅ Saved → ${data.routing.action} | ${JSON.stringify(data.routing.categories)} | conf=${data.routing.confidence} | ${data.routing.status}`);
        } else {
            console.log('   Response:', JSON.stringify(data));
        }

    } catch (error) {
        if (error.response) {
            console.error(`   ❌ FastAPI ${error.response.status}:`, error.response.data?.detail || JSON.stringify(error.response.data));
        } else if (error.code === 'ECONNREFUSED') {
            console.error('   ❌ FastAPI not running — run: python main.py');
        } else {
            console.error('   ❌ Error:', error.message);
        }
    }
});

client.initialize();
