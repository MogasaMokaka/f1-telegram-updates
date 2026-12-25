/**
 * Telegram Bot API client for the Cloudflare Worker:
 * sends native Telegram Rich Messages (`rich_message: { html }`), falling back to plain HTML
 * only on real API/network errors and logging every fallback.
 */

const TELEGRAM_API_BASE = "https://api.telegram.org";

/**
 * Send a response to a Telegram chat, using Rich Messages with logged plain HTML fallback.
 * @param {object} env
 * @param {number|string} chatId
 * @param {{ text: string, richHtml?: string | null, replyToMessageId?: number | null, command?: string }} payload
 * @param {typeof fetch} [fetchImpl]
 * @returns {Promise<{ ok: boolean, usedRich: boolean, messageId?: number, fallbackReason?: string, error?: string }>}
 */
export async function sendRichOrHtml(env, chatId, payload, fetchImpl = fetch) {
  const token = env?.TELEGRAM_BOT_TOKEN;
  if (!token) {
    return { ok: false, usedRich: false, error: "TELEGRAM_BOT_TOKEN not configured" };
  }

  const replyParams = payload.replyToMessageId
    ? { reply_parameters: { message_id: payload.replyToMessageId } }
    : {};
  const markupParams = payload.replyMarkup ? { reply_markup: payload.replyMarkup } : {};
  const cmdTag = payload.command ? `/${payload.command}` : "message";

  let fallbackReason = null;
  if (payload.richHtml) {
    const richUrl = `${TELEGRAM_API_BASE}/bot${token}/sendRichMessage`;
    try {
      const res = await fetchImpl(richUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: chatId,
          rich_message: { html: payload.richHtml },
          ...replyParams,
          ...markupParams,
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (res.ok && body.ok) {
        return { ok: true, usedRich: true, messageId: body.result?.message_id };
      }
      fallbackReason = `HTTP ${res.status}: ${body.description || JSON.stringify(body)}`;
      if (res.status >= 500 || res.status === 429) {
        console.error(`Rich message failed for ${cmdTag} (no plain fallback): ${fallbackReason}`);
        return { ok: false, usedRich: true, unknown: res.status >= 500, error: fallbackReason };
      }
      console.error(`Rich message fallback used for ${cmdTag}: ${fallbackReason}`);
    } catch (err) {
      fallbackReason = String(err);
      console.error(`Rich message timeout/error for ${cmdTag} (no plain fallback): ${fallbackReason}`);
      return { ok: false, usedRich: true, unknown: true, error: fallbackReason };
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
        ...markupParams,
      }),
    });
    const body = await res.json().catch(() => ({}));
    if (res.ok && body.ok) {
      return {
        ok: true,
        usedRich: false,
        messageId: body.result?.message_id,
        ...(fallbackReason ? { fallbackReason } : {}),
      };
    }
    return {
      ok: false,
      usedRich: false,
      error: body.description || `HTTP ${res.status}`,
      ...(fallbackReason ? { fallbackReason } : {}),
    };
  } catch (err) {
    return {
      ok: false,
      usedRich: false,
      error: String(err),
      ...(fallbackReason ? { fallbackReason } : {}),
    };
  }
}
