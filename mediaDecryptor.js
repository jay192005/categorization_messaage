/**
 * mediaDecryptor.js
 * -----------------
 * Downloads and decrypts WhatsApp media entirely in Node.js.
 *
 * WhatsApp encrypts all media before uploading to CDN.
 * Decryption steps (WhatsApp E2E media spec):
 *   1. HKDF-SHA256 expand mediaKey → iv (16B) + cipherKey (32B) + macKey (32B)
 *   2. Fetch encrypted blob from WhatsApp CDN via directPath
 *   3. Strip 10-byte header, strip 10-byte MAC footer
 *   4. AES-256-CBC decrypt with iv + cipherKey
 *   5. Return raw Buffer → Base64 encode for FastAPI
 *
 * Bypasses the broken WAWebDownloadManager.downloadAndMaybeDecrypt()
 * that causes the "r" error in whatsapp-web.js 1.34.x
 */

const https  = require('https');
const http   = require('http');
const crypto = require('crypto');
const fs     = require('fs');
const path   = require('path');

const WA_CDN_BASE    = 'https://mmg.whatsapp.net';
const DEFAULT_OUT_DIR = path.join(__dirname, 'uploads');

// Ensure default output directory exists
if (!fs.existsSync(DEFAULT_OUT_DIR)) {
    fs.mkdirSync(DEFAULT_OUT_DIR, { recursive: true });
}

// HKDF info strings per media type (WhatsApp spec)
const MEDIA_TYPE_INFO = {
    image:    'WhatsApp Image Keys',
    video:    'WhatsApp Video Keys',
    audio:    'WhatsApp Audio Keys',
    document: 'WhatsApp Document Keys',
    sticker:  'WhatsApp Image Keys',
};

// Mimetype → file extension
const MIME_EXT = {
    'image/jpeg':     'jpg',
    'image/jpg':      'jpg',
    'image/png':      'png',
    'image/webp':     'webp',
    'image/gif':      'gif',
    'application/pdf': 'pdf',
    'audio/ogg':      'ogg',   // WhatsApp voice notes (opus)
    'audio/mpeg':     'mp3',
    'audio/mp4':      'm4a',
    'audio/aac':      'aac',
    'audio/amr':      'amr',
    'audio/wav':      'wav',
};

/**
 * HKDF-SHA256 (RFC 5869)
 */
function hkdfSha256(ikm, length, salt, info) {
    const prk    = crypto.createHmac('sha256', salt).update(ikm).digest();
    const blocks = Math.ceil(length / 32);
    const okm    = [];
    let prev     = Buffer.alloc(0);
    for (let i = 1; i <= blocks; i++) {
        const hmac = crypto.createHmac('sha256', prk);
        hmac.update(prev);
        hmac.update(info);
        hmac.update(Buffer.from([i]));
        prev = hmac.digest();
        okm.push(prev);
    }
    return Buffer.concat(okm).slice(0, length);
}

/**
 * Derives iv + cipherKey from a base64 mediaKey string.
 */
function deriveKeys(mediaKeyBase64, mediaType) {
    // mediaKey from WA is already a base64 string
    const mediaKeyBuf = Buffer.from(mediaKeyBase64, 'base64');
    const info        = Buffer.from(MEDIA_TYPE_INFO[mediaType] || MEDIA_TYPE_INFO.image);
    const salt        = Buffer.alloc(32); // zero salt — WA spec
    const derived     = hkdfSha256(mediaKeyBuf, 112, salt, info);
    return {
        iv:        derived.slice(0, 16),
        cipherKey: derived.slice(16, 48),
    };
}

/**
 * Fetches a URL and returns response body as Buffer (follows redirects).
 */
function fetchBuffer(url, maxRedirects = 5) {
    return new Promise((resolve, reject) => {
        if (maxRedirects === 0) return reject(new Error('Too many redirects'));
        const lib = url.startsWith('https') ? https : http;
        lib.get(url, { headers: { 'User-Agent': 'WhatsApp/2.23.20.0 A' } }, (res) => {
            if (res.statusCode >= 300 && res.statusCode < 400 && res.headers.location) {
                return resolve(fetchBuffer(res.headers.location, maxRedirects - 1));
            }
            if (res.statusCode !== 200) {
                return reject(new Error(`CDN HTTP ${res.statusCode}`));
            }
            const chunks = [];
            res.on('data', c => chunks.push(c));
            res.on('end',  () => resolve(Buffer.concat(chunks)));
            res.on('error', reject);
        }).on('error', reject);
    });
}

/**
 * Main function — fetch + decrypt + save to disk + return base64.
 *
 * @param {object} info
 *   directPath      {string}  e.g. /v/t62.7118-24/...
 *   mediaKey        {string}  base64 string (from msg._data.mediaKey)
 *   mimetype        {string}  e.g. 'image/jpeg'
 *   mediaType       {string}  'image' | 'video' | 'audio' | 'document'
 *   messageId       {string}  used for the saved filename
 *
 * @returns {{ data: string, mimetype: string, savedPath: string }}
 */
async function decryptWhatsAppMedia(info) {
    const { directPath, mediaKey, mimetype, mediaType, messageId } = info;
    const outputDir = info.outputDir || DEFAULT_OUT_DIR;

    if (!directPath) throw new Error('directPath missing');
    if (!mediaKey)   throw new Error('mediaKey missing');

    // 1. Derive decryption keys
    const { iv, cipherKey } = deriveKeys(mediaKey, mediaType || 'image');

    // 2. Fetch encrypted blob from CDN — retry once on transient DNS/network
    //    errors (ENOTFOUND / EAI_AGAIN) before giving up.
    const url = WA_CDN_BASE + directPath;
    console.log(`  [Decrypt] Fetching CDN: ${url.substring(0, 70)}...`);
    let encBuf;
    try {
        encBuf = await fetchBuffer(url);
    } catch (netErr) {
        if (!['ENOTFOUND', 'EAI_AGAIN', 'ECONNRESET', 'ETIMEDOUT'].includes(netErr.code)) throw netErr;
        console.log(`  [Decrypt] transient network error (${netErr.code}) — retrying in 2 s…`);
        await new Promise(r => setTimeout(r, 2000));
        encBuf = await fetchBuffer(url);
    }
    console.log(`  [Decrypt] Received ${encBuf.length} encrypted bytes`);

    if (encBuf.length < 20) throw new Error('CDN response too small — invalid media');

    // 3. Strip 10-byte header + 10-byte MAC tail, leaving pure AES-CBC ciphertext
    const ciphertext = encBuf.slice(0, encBuf.length - 10);

    // 4. AES-256-CBC decrypt
    const decipher  = crypto.createDecipheriv('aes-256-cbc', cipherKey, iv);
    decipher.setAutoPadding(true);
    const decrypted = Buffer.concat([decipher.update(ciphertext), decipher.final()]);
    console.log(`  [Decrypt] Decrypted ${decrypted.length} bytes`);

    // 5. Save to output dir — normalize mime (strip '; codecs=opus' etc.)
    const mimeKey = (mimetype || '').split(';')[0].trim().toLowerCase();
    const ext     = MIME_EXT[mimeKey] || 'bin';
    const safeName  = (messageId || Date.now().toString()).replace(/[^a-zA-Z0-9_-]/g, '_');
    const filePath  = path.join(outputDir, `${safeName}.${ext}`);
    fs.mkdirSync(outputDir, { recursive: true });
    fs.writeFileSync(filePath, decrypted);
    console.log(`  [Decrypt] Saved to: ${filePath}`);

    return {
        data:      decrypted.toString('base64'),
        mimetype:  mimetype || 'image/jpeg',
        savedPath: filePath,
    };
}

module.exports = { decryptWhatsAppMedia };
