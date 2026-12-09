/**
 * Telegram Mini App initData HMAC-SHA-256 verification using Web Crypto API.
 * Reference: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
 */

const enc = new TextEncoder();

async function hmacSha256(keyBytes, message) {
  const key = await crypto.subtle.importKey(
    "raw",
    keyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return new Uint8Array(sig);
}

function toHex(bytes) {
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

function timingSafeEqualHex(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) {
    return false;
  }
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) {
    diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  }
  return diff === 0;
}

/**
 * Validate Telegram WebApp initData string using the bot token.
 * @param {string} initData
 * @param {string} botToken
 * @param {{ maxAgeSeconds?: number, nowSeconds?: number }} [opts]
 * @returns {Promise<{ valid: boolean, user?: any, authDate?: number, error?: string }>}
 */
export async function validateTelegramInitData(
  initData,
  botToken,
  { maxAgeSeconds = 86400, nowSeconds = Math.floor(Date.now() / 1000) } = {}
) {
  if (!initData || typeof initData !== "string" || !botToken) {
    return { valid: false, error: "Missing initData or bot token" };
  }

  const params = new URLSearchParams(initData);
  const hash = params.get("hash");
  if (!hash) {
    return { valid: false, error: "Missing hash" };
  }

  const authDate = Number.parseInt(params.get("auth_date") || "0", 10);
  if (!Number.isFinite(authDate) || authDate <= 0) {
    return { valid: false, error: "Invalid auth_date" };
  }
  if (nowSeconds - authDate > maxAgeSeconds) {
    return { valid: false, error: "initData expired" };
  }

  const pairs = [];
  for (const [k, v] of params.entries()) {
    if (k !== "hash") {
      pairs.push([k, v]);
    }
  }
  pairs.sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
  const dataCheckString = pairs.map(([k, v]) => `${k}=${v}`).join("\n");

  const secretKey = await hmacSha256(enc.encode("WebAppData"), botToken);
  const computed = toHex(await hmacSha256(secretKey, dataCheckString));

  if (!timingSafeEqualHex(computed, hash.toLowerCase())) {
    return { valid: false, error: "Invalid signature" };
  }

  let user = null;
  const rawUser = params.get("user");
  if (rawUser) {
    try {
      user = JSON.parse(rawUser);
    } catch {
      return { valid: false, error: "Invalid user JSON" };
    }
  }

  return { valid: true, user, authDate };
}
