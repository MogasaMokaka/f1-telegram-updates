/**
 * Telegram Bot API client for the Cloudflare Worker:
 * tries sendRichMessage first when richHtml is present, then falls back to plain HTML sendMessage.
 */

const TELEGRAM_API_BASE = "https://api.telegram.org";

/**
 * Send a response to a Telegram chat, using Rich Messages with automatic plain HTML fallback.
 * @param {object} env
 * @param {number|string} chatId
 * @param {{ text: string, richHtml?: string | null, replyToMessageId?: number | null }} payload
 * @param {typeof fetch} [fetchImpl]
 * @returns {Promise<{ ok: boolean, usedRich: boolean, messageId?: number, error?: string }>}
 */
export async function sendRichOrHtml(env, chatId, payload, fetchImpl = fetch) {
  const token = env?.TELEGRAM_BOT_TOKEN;
  if (!token) {
    return { ok: false, usedRich: false, error: "TELEGRAM_BOT_TOKEN not configured" };
  }

  const replyParams = payload.replyToMessageId
    ? { reply_parameters: { message_id: payload.replyToMessageId } }
    : {};

  if (payload.richHtml) {
    const richUrl = `${TELEGRAM_API_BASE}/bot${token}/sendRichMessage`;
    try {
      const res = await fetchImpl(richUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: chatId,
          rich_message: payload.richHtml,
          ...replyParams,
        }),
      });
      if (res.ok) {
        const body = await res.json().catch(() => ({}));
        if (body.ok) {
          return { ok: true, usedRich: true, messageId: body.result?.message_id };
        }
      }
    } catch {
      // Fall through to plain HTML fallback
    }
  }

  const plainUrl = `${TELEGRAM_API_BASE}/bot${token}/sendMessage`;
  try {
    const res = await fetchImpl(plainUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        chat_id: chatId,
        text: payload.text,
        parse_mode: "HTML",
        link_preview_options: { is_disabled: true },
        ...replyParams,
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (res.ok && body.ok) {
      return { ok: true, usedRich: false, messageId: body.result?.message_id };
    }
    return { ok: false, usedRich: false, error: body.description || `HTTP ${res.status}` };
  } catch (err) {
    return { ok: false, usedRich: false, error: String(err) };
  }
}
