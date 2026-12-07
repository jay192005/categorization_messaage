'use strict';
/**
 * src/prefilter.js — Stage 1 perimeter gatekeeper
 * -------------------------------------------------
 * All seven rules are evaluated BEFORE any media download or HTTP call.
 * Returns { pass: bool, reason: string | null }
 *
 * Rule evaluation order (fastest / cheapest first):
 *   R0  Privacy & group allowlist
 *   R1  Noise types (sticker / reaction / system events / GIF)
 *   R2  Safe filler text filter (never drops real short notices)
 *   Pre-download size/extension firewall is in uploader.js
 */

// ---------------------------------------------------------------------------
// Config (read once from env at module load)
// ---------------------------------------------------------------------------
const ALLOWED_GROUP_IDS = (process.env.ALLOWED_GROUP_IDS || '')
    .split(',')
    .map(s => s.trim())
    .filter(Boolean);

/** Exact WA message types that carry zero content worth classifying. */
const NOISE_TYPES = new Set([
    'sticker', 'reaction', 'e2e_notification', 'group_notification',
    'call_log', 'protocol', 'ciphertext', 'album',
    'revoked',          // already-deleted message
    'ephemeral',        // view-once system notice
]);

/**
 * Filler set — EXACT lowercase matches only.
 * We only drop messages that are NOTHING but these tokens (no media, no quote).
 * "Exam postponed", "Lab cancelled", "Holiday tomorrow" all have ≥2 real words
 * and therefore NEVER match this set.
 */
const FILLER_EXACT = new Set([
    'ok', 'okay', 'k', 'kk',
    'thanks', 'thank you', 'tq', 'ty',
    'noted',
    'yes', 'no', 'nope', 'yep', 'yup',
    'good morning', 'gm', 'good night', 'gn',
    'happy birthday', 'hbd',
    'congratulations', 'congrats',
    'welcome', 'welcome back',
    '👍', '🙏', '✅', '❤️', '😊',
]);

/** Regex: message is purely emoji + punctuation + whitespace — no real words. */
const PURE_NOISE_RE = /^[\s\p{Emoji_Presentation}\p{Emoji}\p{P}]+$/u;


// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * preFilter(msg, chat)
 * --------------------
 * @param  {object} msg   — whatsapp-web.js Message object
 * @param  {object} chat  — resolved Chat object (msg.getChat())
 * @returns {{ pass: boolean, reason: string | null }}
 */
function preFilter(msg, chat) {

    // ── R0: Privacy & group allowlist ─────────────────────────────────────
    if (msg.isStatus || msg.broadcast) {
        return drop('status/broadcast');
    }
    if (msg.fromMe) {
        return drop('fromMe — own message');
    }
    if (ALLOWED_GROUP_IDS.length > 0 && !ALLOWED_GROUP_IDS.includes(chat.id._serialized)) {
        return drop(`group ${chat.id._serialized} not in allowlist`);
    }

    // ── R1: Noise types (zero content) ───────────────────────────────────
    if (NOISE_TYPES.has(msg.type)) {
        return drop(`noise type: ${msg.type}`);
    }
    if (msg.isGif === true) {
        return drop('GIF sticker');
    }

    // ── R2: Safe filler filter ────────────────────────────────────────────
    // Only applied when there is NO media attachment and NO quoted parent.
    if (!msg.hasMedia && !msg.hasQuotedMsg) {
        const body = (msg.body || '').replace(/[\u200e\u200f\u202a-\u202e\ufe0f]/g, '').trim();

        if (PURE_NOISE_RE.test(body)) {
            return drop('pure emoji/punctuation');
        }

        const normalized = body.toLowerCase().replace(/[.,!?]+$/, '').trim();
        if (FILLER_EXACT.has(normalized)) {
            return drop(`filler: "${normalized}"`);
        }

        // Empty body with no media — nothing to process
        if (!body) {
            return drop('empty body, no media');
        }
    }

    return { pass: true, reason: null };
}

function drop(reason) {
    return { pass: false, reason };
}

module.exports = { preFilter, ALLOWED_GROUP_IDS };
