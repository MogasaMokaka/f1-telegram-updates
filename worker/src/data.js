/**
 * Fetch static F1 JSON data files from raw.githubusercontent.com with 60s edge caching.
 */

export const DEFAULT_DATA_BASE_URL =
  "https://raw.githubusercontent.com/MogasaMokaka/f1-telegram-updates/master/site/data";

export const EDGE_CACHE_TTL_SECONDS = 60;

/**
 * Fetch and parse a site/data JSON file with 60s Cloudflare edge caching.
 * @param {object} env
 * @param {string} filename
 * @param {typeof fetch} [fetchImpl]
 * @returns {Promise<any>}
 */
export async function fetchSiteJson(env, filename, fetchImpl = fetch) {
  const baseUrl = (env?.DATA_BASE_URL || DEFAULT_DATA_BASE_URL).replace(/\/+$/, "");
  const url = `${baseUrl}/${filename}`;

  const cache = typeof caches !== "undefined" ? caches.default : null;
  const cacheKey = cache ? new Request(url, { method: "GET" }) : null;

  if (cache && cacheKey) {
    const cached = await cache.match(cacheKey);
    if (cached) {
      return cached.json();
    }
  }

  const res = await fetchImpl(url, {
    headers: {
      Accept: "application/json",
      "User-Agent": "f1-telegram-bot-worker/1.0",
    },
    cf: {
      cacheTtl: EDGE_CACHE_TTL_SECONDS,
      cacheEverything: true,
    },
  });

  if (!res.ok) {
    throw new Error(`Failed to fetch ${filename}: HTTP ${res.status}`);
  }

  const data = await res.json();

  if (cache && cacheKey) {
    const toCache = new Response(JSON.stringify(data), {
      headers: {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": `public, max-age=${EDGE_CACHE_TTL_SECONDS}`,
      },
    });
    await cache.put(cacheKey, toCache);
  }

  return data;
}
