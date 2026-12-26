/**
 * Cloudflare Worker cron scheduler & heartbeat monitor for f1_bot.yml:
 * - Checks active GitHub Actions runs (in_progress/queued/waiting/pending/requested).
 *   If one is active (e.g., 5.5h live session watcher), skips dispatching.
 * - Otherwise dispatches f1_bot.yml on master (expects HTTP 204), retrying up to 3 times
 *   with exponential backoff.
 * - Heartbeat: checks the latest successful completed f1_bot.yml run. If no run succeeded
 *   in the last 20 minutes and none is active, posts a SILENT status message to the
 *   Telegram channel at most once per hour (last alert timestamp stored in ALERTS_KV).
 *   Only the cron tick runs the heartbeat automatically; a manual /dispatch runs it only
 *   with force_heartbeat=1. The 1h cooldown applies to forced checks too (use
 *   reset_heartbeat=1 first to re-test), and the cooldown slot is claimed in KV BEFORE
 *   sending, so two overlapping checks cannot both post.
 */

export const MAX_RETRIES = 3; // 1 initial attempt + up to 3 retries
export const BASE_BACKOFF_MS = 1000;
export const HEARTBEAT_STALE_MINUTES = 20;
export const HEARTBEAT_COOLDOWN_MS = 60 * 60 * 1000; // 1 hour
export const HEARTBEAT_KV_KEY = "heartbeat:last_alert_at";
// Second watchdog (Phase 3): one KV write per cron tick, read by GET /health and heartbeat.yml.
export const HEALTH_KV_KEY = "health:tick";
export const PAUSE_KV_KEY = "control:paused";
// Set by /resume: the next dispatch runs f1_bot.yml with skip_posts=true (pause items skipped for good).
export const SKIP_RUN_KV_KEY = "control:skip_next_run";
export const TICK_STALE_MINUTES = 20;
export const DISPATCH_STALE_MINUTES = 30;

/** A short, secret-free description of an error (GitHub bodies are cut to their message). */
export function shortError(err) {
  const raw = err instanceof Error ? err.message : String(err || "");
  const status = /HTTP (\d{3})/.exec(raw)?.[1];
  let msg = "";
  const json = raw.indexOf("{");
  if (json >= 0) {
    try {
      msg = String(JSON.parse(raw.slice(json)).message || "");
    } catch {
      msg = "";
    }
  }
  if (!msg) msg = raw.replace(/\{.*$/s, "").replace(/Bearer\s+\S+/gi, "Bearer ***");
  return `${status ? `HTTP ${status} ` : ""}${msg}`.trim().slice(0, 120);
}

export async function readHealth(env) {
  const kv = env?.ALERTS_KV;
  if (!kv) return {};
  try {
    const raw = await kv.get(HEALTH_KV_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

export async function readPaused(env) {
  const kv = env?.ALERTS_KV;
  if (!kv) return null;
  try {
    const raw = await kv.get(PAUSE_KV_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

/** The dispatch path is failing when the newest dispatch result is an error. */
export function dispatchFailing(health) {
  if (!health?.lastDispatchErrorAt) return false;
  const errMs = Date.parse(health.lastDispatchErrorAt);
  const okMs = health.lastDispatchOkAt ? Date.parse(health.lastDispatchOkAt) : 0;
  return errMs > okMs;
}

const ACTIVE_RUN_STATUSES = new Set([
  "in_progress",
  "queued",
  "waiting",
  "pending",
  "requested",
]);

function defaultSleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function githubHeaders(token) {
  return {
    Authorization: `Bearer ${token}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "f1-telegram-bot-worker",
  };
}

function repoConfig(env) {
  return {
    owner: env?.GITHUB_OWNER || "MogasaMokaka",
    repo: env?.GITHUB_REPO || "f1-telegram-updates",
    workflow: env?.WORKFLOW_FILE || "f1_bot.yml",
    ref: env?.GITHUB_REF || "master",
  };
}

/**
 * Fetch recent workflow runs from GitHub Actions API.
 */
export async function fetchWorkflowRuns(env, { fetchImpl = fetch, query = "per_page=20" } = {}) {
  if (!env?.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN secret is not configured");
  }
  const { owner, repo, workflow } = repoConfig(env);
  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/runs?${query}`;
  const res = await fetchImpl(url, {
    method: "GET",
    headers: githubHeaders(env.GITHUB_TOKEN),
  });
  if (!res.ok) {
    const body = (await res.text().catch(() => "")).slice(0, 500);
    throw new Error(`GitHub runs list returned HTTP ${res.status}: ${body}`);
  }
  const data = await res.json();
  return Array.isArray(data?.workflow_runs) ? data.workflow_runs : [];
}

/**
 * Dispatch the GitHub Actions workflow with up to MAX_RETRIES retries and exponential backoff.
 */
export async function dispatchWorkflow(
  env,
  { source = "cron", fetchImpl = fetch, sleepImpl = defaultSleep, nowMs = Date.now(), inputs = null } = {}
) {
  if (!env?.GITHUB_TOKEN) {
    throw new Error("GITHUB_TOKEN secret is not configured");
  }
  const { owner, repo, workflow, ref } = repoConfig(env);
  const url = `https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow}/dispatches`;
  const totalAttempts = MAX_RETRIES + 1;
  let lastError = null;

  for (let attempt = 1; attempt <= totalAttempts; attempt += 1) {
    const dispatchedAt = new Date(nowMs).toISOString();
    console.log(
      `[dispatch] source=${source} workflow=${workflow} ref=${ref} attempt=${attempt}/${totalAttempts} at=${dispatchedAt}`
    );

    try {
      const res = await fetchImpl(url, {
        method: "POST",
        headers: {
          ...githubHeaders(env.GITHUB_TOKEN),
          "Content-Type": "application/json",
        },
        body: JSON.stringify(inputs ? { ref, inputs } : { ref }),
      });

      if (res.status === 204) {
        console.log(
          `[dispatch] SUCCESS source=${source} status=204 attempt=${attempt}/${totalAttempts}`
        );
        return { ok: true, status: 204, attempt, ref, dispatchedAt };
      }

      const body = (await res.text().catch(() => "")).slice(0, 500);
      lastError = new Error(`GitHub dispatch returned HTTP ${res.status}: ${body}`);
      console.error(
        `[dispatch] FAILED source=${source} status=${res.status} attempt=${attempt}/${totalAttempts} body=${body}`
      );
    } catch (err) {
      lastError = err instanceof Error ? err : new Error(String(err));
      console.error(
        `[dispatch] ERROR source=${source} attempt=${attempt}/${totalAttempts} error=${lastError.message}`
      );
    }

    if (attempt < totalAttempts) {
      const delayMs = BASE_BACKOFF_MS * Math.pow(2, attempt - 1);
      console.log(`[dispatch] Backing off ${delayMs}ms before retry ${attempt + 1}/${totalAttempts}`);
      await sleepImpl(delayMs);
    }
  }

  throw lastError || new Error("Workflow dispatch failed after retries");
}

/**
 * Unified dispatch helper honoring SKIP_RUN_KV_KEY across all dispatch paths
 * (cron scheduler, owner /run, and LiveWatcherDO session-end dispatch).
 * Clears SKIP_RUN_KV_KEY only after GitHub accepts the dispatch (HTTP 204).
 */
export async function dispatchWithSkipRun(env, opts = {}) {
  let skipRun = null;
  if (env?.ALERTS_KV) {
    skipRun = await env.ALERTS_KV.get(SKIP_RUN_KV_KEY).catch(() => null);
  }
  const mergedInputs = skipRun
    ? { ...(opts.inputs || {}), skip_posts: "true" }
    : opts.inputs || null;
  const result = await dispatchWorkflow(env, { ...opts, inputs: mergedInputs });
  if (skipRun && env?.ALERTS_KV) {
    await env.ALERTS_KV.delete(SKIP_RUN_KV_KEY).catch(() => {});
  }
  return skipRun ? { ...result, skipPosts: true } : result;
}

/**
 * Send a silent Telegram channel alert for the heartbeat monitor.
 */
export async function sendSilentChannelAlert(env, text, { fetchImpl = fetch } = {}) {
  const token = env?.TELEGRAM_BOT_TOKEN;
  const channelId = env?.TELEGRAM_CHANNEL_ID;
  if (!token || !channelId) {
    return {
      ok: false,
      error: "TELEGRAM_BOT_TOKEN or TELEGRAM_CHANNEL_ID not configured",
    };
  }
  const url = `https://api.telegram.org/bot${token}/sendMessage`;
  const res = await fetchImpl(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: channelId,
      text,
      disable_notification: true,
      link_preview_options: { is_disabled: true },
    }),
  });
  const body = await res.json().catch(() => ({}));
  if (res.ok && body.ok) {
    return { ok: true, messageId: body.result?.message_id };
  }
  return { ok: false, error: body.description || `HTTP ${res.status}` };
}

/**
 * Check heartbeat against the latest successful completed run.
 * Posts at most once per hour (tracked in ALERTS_KV under HEARTBEAT_KV_KEY).
 */
export async function checkHeartbeat(
  env,
  runs,
  {
    hasActiveRun = false,
    force = false,
    dryRun = false,
    fetchImpl = fetch,
    nowMs = Date.now(),
  } = {}
) {
  if (hasActiveRun && !force) {
    return { checked: false, reason: "run_in_progress", alerted: false };
  }

  let latestSuccess = runs.find(
    (r) => r && r.status === "completed" && r.conclusion === "success"
  );

  // Fallback query if the last 20 runs contained no success (e.g. >20 failures in a row)
  if (!latestSuccess && runs.length >= 20) {
    try {
      const successRuns = await fetchWorkflowRuns(env, {
        fetchImpl,
        query: "status=success&per_page=1",
      });
      latestSuccess = successRuns[0] || null;
    } catch (err) {
      console.error("[heartbeat] Fallback success query failed:", err);
    }
  }

  let elapsedMin = null;
  let lastSuccessAt = null;
  if (latestSuccess) {
    lastSuccessAt = latestSuccess.updated_at || latestSuccess.created_at || null;
    const parsedMs = lastSuccessAt ? Date.parse(lastSuccessAt) : NaN;
    if (!Number.isNaN(parsedMs)) {
      elapsedMin = Math.max(0, Math.floor((nowMs - parsedMs) / 60_000));
    }
  }

  const stale = force || elapsedMin === null || elapsedMin >= HEARTBEAT_STALE_MINUTES;
  if (!stale) {
    return {
      checked: true,
      stale: false,
      elapsedMin,
      lastSuccessAt,
      alerted: false,
    };
  }

  // The cooldown applies to forced checks as well: a forced test right before (or after)
  // a real cron alert must not produce a second channel message. To re-test within the
  // hour, clear the key first via POST /dispatch?reset_heartbeat=1.
  const kv = env?.ALERTS_KV;
  let previousAlertRaw = null;
  if (kv) {
    const rawLastAlert = await kv.get(HEARTBEAT_KV_KEY);
    previousAlertRaw = rawLastAlert;
    const lastAlertMs = rawLastAlert ? Number(rawLastAlert) : NaN;
    if (!Number.isNaN(lastAlertMs) && nowMs - lastAlertMs < HEARTBEAT_COOLDOWN_MS) {
      const cooldownRemainingMin = Math.ceil((HEARTBEAT_COOLDOWN_MS - (nowMs - lastAlertMs)) / 60_000);
      return {
        checked: true,
        stale: true,
        elapsedMin,
        lastSuccessAt,
        alerted: false,
        suppressedByCooldown: true,
        cooldownRemainingMin,
      };
    }
  }

  const minutesLabel = elapsedMin !== null ? Math.max(elapsedMin, force ? HEARTBEAT_STALE_MINUTES : 0) : HEARTBEAT_STALE_MINUTES;
  const text = `🛠 Bot status: no successful run for ${minutesLabel} min`;

  if (dryRun) {
    return {
      checked: true,
      stale: true,
      elapsedMin,
      lastSuccessAt,
      alerted: false,
      wouldAlert: true,
      text,
    };
  }

  // Claim the cooldown slot BEFORE sending. Writing it only after a successful send left
  // a window (the Telegram round-trip plus KV propagation) in which an overlapping check
  // still saw no recent alert and posted a duplicate (10 Dec 2026, message IDs 369 + 370).
  if (kv) {
    await kv.put(HEARTBEAT_KV_KEY, String(nowMs));
  }

  let sendRes;
  try {
    sendRes = await sendSilentChannelAlert(env, text, { fetchImpl });
  } catch (err) {
    sendRes = { ok: false, error: err instanceof Error ? err.message : String(err) };
  }
  if (!sendRes.ok && kv) {
    // Nothing was posted: release the claim so the next tick can retry.
    if (previousAlertRaw) {
      await kv.put(HEARTBEAT_KV_KEY, previousAlertRaw);
    } else {
      await kv.delete(HEARTBEAT_KV_KEY);
    }
  }

  return {
    checked: true,
    stale: true,
    elapsedMin,
    lastSuccessAt,
    alerted: Boolean(sendRes.ok),
    messageId: sendRes.messageId ?? null,
    text,
    ...(sendRes.ok ? {} : { error: sendRes.error }),
  };
}

/**
 * Reset the heartbeat alert cooldown key in ALERTS_KV.
 */
export async function resetHeartbeatCooldown(env) {
  if (!env?.ALERTS_KV) {
    return { ok: false, error: "ALERTS_KV not configured" };
  }
  await env.ALERTS_KV.delete(HEARTBEAT_KV_KEY);
  return { ok: true, cleared: HEARTBEAT_KV_KEY };
}

/**
 * Execute one scheduled (or manual /dispatch) tick:
 * 1. Fetch recent f1_bot.yml runs.
 * 2. Check heartbeat (unless a run is active).
 * 3. Skip dispatch if a run is already active (in_progress/queued/etc.); otherwise dispatch.
 */
export async function runScheduledTick(
  env,
  {
    source = "cron",
    dryRun = false,
    skipDispatch = false,
    forceHeartbeat = false,
    fetchImpl = fetch,
    sleepImpl = defaultSleep,
    nowMs = Date.now(),
  } = {}
) {
  const isCron = source === "cron";
  const prevHealth = isCron ? await readHealth(env) : {};
  const paused = await readPaused(env);
  const nowIso = new Date(nowMs).toISOString();
  const health = { ...prevHealth, lastTickAt: nowIso, paused: Boolean(paused) };
  const saveHealth = async () => {
    if (!isCron || !env?.ALERTS_KV) return;
    try {
      await env.ALERTS_KV.put(HEALTH_KV_KEY, JSON.stringify(health));
    } catch (err) {
      console.error(`[health] KV write failed: ${err instanceof Error ? err.message : err}`);
    }
  };

  // Paused by the owner (/pause): no dispatch and no heartbeat alert; the tick is still recorded.
  if (paused && !dryRun) {
    await saveHealth();
    return { ok: true, source, skipped: true, reason: "paused", dispatched: false, heartbeat: { checked: false, reason: "paused", alerted: false } };
  }

  let runs;
  try {
    runs = await fetchWorkflowRuns(env, { fetchImpl, query: "per_page=20" });
  } catch (err) {
    health.lastDispatchErrorAt = nowIso;
    health.lastDispatchError = shortError(err);
    await saveHealth();
    throw err;
  }

  const activeRun = runs.find((r) => r && ACTIVE_RUN_STATUSES.has(r.status)) || null;
  const hasActiveRun = Boolean(activeRun);

  // Only the cron tick monitors the heartbeat automatically. A plain manual /dispatch
  // overlapping a cron tick would otherwise be a second alerter racing the same KV key.
  const heartbeat =
    source === "cron" || forceHeartbeat
      ? dispatchFailing(prevHealth) && !forceHeartbeat
        ? // The dispatch path itself is broken: heartbeat.yml owns that alert, so the
          // two watchdogs never report the same problem.
          { checked: false, reason: "dispatch_failing_owned_by_heartbeat_yml", alerted: false }
        : await checkHeartbeat(env, runs, {
            hasActiveRun,
            force: forceHeartbeat,
            dryRun,
            fetchImpl,
            nowMs,
          })
      : { checked: false, reason: "manual_without_force", alerted: false };

  if (hasActiveRun) {
    // GitHub answered with a running job: the dispatch path works.
    health.lastDispatchOkAt = nowIso;
    await saveHealth();
    console.log(
      `[scheduler] Skipping dispatch (source=${source}): run #${activeRun.id} is ${activeRun.status}`
    );
    return {
      ok: true,
      source,
      skipped: true,
      reason: "active_run",
      activeRun: {
        id: activeRun.id,
        status: activeRun.status,
        createdAt: activeRun.created_at,
      },
      dispatched: false,
      heartbeat,
    };
  }

  if (skipDispatch || dryRun) {
    await saveHealth();
    return {
      ok: true,
      source,
      skipped: true,
      reason: dryRun ? "dry_run" : "skip_dispatch",
      activeRun: null,
      dispatched: false,
      heartbeat,
    };
  }

  // First run after /resume: record what arrived during the pause as seen, post nothing.
  let dispatchResult;
  try {
    dispatchResult = await dispatchWithSkipRun(env, {
      source,
      fetchImpl,
      sleepImpl,
      nowMs,
    });
  } catch (err) {
    health.lastDispatchErrorAt = nowIso;
    health.lastDispatchError = shortError(err);
    await saveHealth();
    throw err;
  }
  health.lastDispatchOkAt = nowIso;
  await saveHealth();

  return {
    ok: true,
    source,
    skipped: false,
    activeRun: null,
    dispatched: true,
    dispatch: dispatchResult,
    heartbeat,
  };
}

export const WEBHOOK_HEALTH_KV_KEY = "webhook:health";
export const WEBHOOK_ALERT_KV_KEY = "webhook:last_alert_at";
export const EXPECTED_WEBHOOK_URL = "https://f1-telegram-bot-worker.f1-telegram-bot-worker.workers.dev/";
export const WEBHOOK_CHECK_INTERVAL_MS = 60 * 60 * 1000;
export const WEBHOOK_ALERT_COOLDOWN_MS = 6 * 60 * 60 * 1000;
const WEBHOOK_ERROR_RECENT_SEC = 2 * 60 * 60;

/** Read saved webhook health record from KV (never contains secrets). */
export async function readWebhookHealth(env) {
  const kv = env?.ALERTS_KV;
  if (!kv) return {};
  try {
    const raw = await kv.get(WEBHOOK_HEALTH_KV_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch {
    return {};
  }
}

/**
 * Hourly webhook self-check: calls getWebhookInfo at most once per hour.
 * Alerts silently to the channel (max once per 6h) if the URL is empty/wrong,
 * a recent error occurred, or pending_update_count keeps growing.
 */
export async function checkWebhookHealth(
  env,
  { fetchImpl = fetch, nowMs = Date.now(), force = false } = {}
) {
  const kv = env?.ALERTS_KV;
  const token = env?.TELEGRAM_BOT_TOKEN;
  const channelId = env?.TELEGRAM_CHANNEL_ID;
  if (!token) return { checked: false, reason: "no_token", ok: false };

  const paused = await readPaused(env);
  if (paused && !force) return { checked: false, reason: "paused", ok: true };

  const prev = await readWebhookHealth(env);
  const prevCheckedMs = prev.checkedAt ? Date.parse(prev.checkedAt) : 0;
  if (!force && prevCheckedMs && nowMs - prevCheckedMs < WEBHOOK_CHECK_INTERVAL_MS) {
    return { checked: false, reason: "interval_not_elapsed", ...prev };
  }

  let info = null;
  let fetchErr = null;
  try {
    const res = await fetchImpl(`https://api.telegram.org/bot${token}/getWebhookInfo`, {
      method: "GET",
    });
    const body = await res.json().catch(() => ({}));
    if (res.ok && body.ok && body.result) {
      info = body.result;
    } else {
      fetchErr = body.description || `HTTP ${res.status}`;
    }
  } catch (err) {
    fetchErr = String(err?.message || err);
  }

  const nowIso = new Date(nowMs).toISOString();
  const expectedNorm = String(env?.EXPECTED_WEBHOOK_URL || EXPECTED_WEBHOOK_URL).replace(/\/+$/, "");
  let ok = true;
  let issue = null;
  const actualUrl = String(info?.url || "");
  const actualNorm = actualUrl.replace(/\/+$/, "");
  const pending = Number(info?.pending_update_count || 0);
  const prevPending = Number(prev.pendingCount || 0);
  const lastErrorDate = Number(info?.last_error_date || 0);
  const lastErrorMessage = info?.last_error_message ? String(info.last_error_message) : null;
  const nowSec = Math.floor(nowMs / 1000);

  if (fetchErr) {
    ok = false;
    issue = `getWebhookInfo failed: ${fetchErr}`;
  } else if (!actualNorm) {
    ok = false;
    issue = "webhook URL is empty";
  } else if (actualNorm !== expectedNorm) {
    ok = false;
    issue = "webhook URL mismatch";
  } else if (lastErrorDate && nowSec - lastErrorDate < WEBHOOK_ERROR_RECENT_SEC) {
    ok = false;
    issue = lastErrorMessage ? `error: ${lastErrorMessage.slice(0, 120)}` : "recent webhook error";
  } else if (pending > 5 && pending > prevPending) {
    ok = false;
    issue = `pending updates growing (${prevPending} -> ${pending})`;
  }

  const record = {
    ok,
    checkedAt: nowIso,
    urlSet: Boolean(actualNorm),
    urlMatches: actualNorm === expectedNorm,
    pendingCount: pending,
    allowedUpdates: Array.isArray(info?.allowed_updates) ? info.allowed_updates : [],
    lastErrorAt: lastErrorDate ? new Date(lastErrorDate * 1000).toISOString() : null,
    lastError: lastErrorMessage ? lastErrorMessage.slice(0, 160) : null,
    issue,
    repaired: false,
  };

  // Auto-repair: if the webhook URL is empty or wrong and we have the secret, re-set it once.
  let repairMessage = null;
  if (!fetchErr && (!actualNorm || actualNorm !== expectedNorm) && env?.TELEGRAM_WEBHOOK_SECRET) {
    const targetUrl = String(env?.EXPECTED_WEBHOOK_URL || EXPECTED_WEBHOOK_URL);
    try {
      const repairRes = await fetchImpl(`https://api.telegram.org/bot${token}/setWebhook`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: targetUrl,
          secret_token: env.TELEGRAM_WEBHOOK_SECRET,
          allowed_updates: ["message", "callback_query", "inline_query", "chosen_inline_result"],
          drop_pending_updates: false,
        }),
      });
      const repairBody = await repairRes.json().catch(() => ({}));
      if (repairRes.ok && repairBody.ok) {
        record.ok = true;
        record.urlSet = true;
        record.urlMatches = true;
        record.issue = null;
        record.repaired = true;
        repairMessage = "🛠 <b>Bot status:</b> webhook was cleared and has been restored";
      } else {
        const desc = repairBody.description || `HTTP ${repairRes.status}`;
        record.issue = `webhook repair failed: ${String(desc).slice(0, 120)}`;
      }
    } catch (err) {
      record.issue = `webhook repair failed: ${String(err?.message || err).slice(0, 120)}`;
    }
  }

  if (kv) {
    await kv.put(WEBHOOK_HEALTH_KV_KEY, JSON.stringify(record)).catch(() => {});
  }

  let alerted = false;
  const shouldNotify = (!record.ok || record.repaired) && channelId && kv && !paused;
  if (shouldNotify) {
    const rawAlert = await kv.get(WEBHOOK_ALERT_KV_KEY).catch(() => null);
    const lastAlertMs = rawAlert ? Number(rawAlert) : 0;
    if (!lastAlertMs || nowMs - lastAlertMs >= WEBHOOK_ALERT_COOLDOWN_MS) {
      await kv.put(WEBHOOK_ALERT_KV_KEY, String(nowMs)).catch(() => {});
      const text =
        repairMessage ||
        `🛠 <b>Bot status:</b> commands not reaching the Worker (${record.issue || "unknown"})`;
      try {
        const res = await fetchImpl(`https://api.telegram.org/bot${token}/sendMessage`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            chat_id: channelId,
            text,
            parse_mode: "HTML",
            disable_notification: true,
          }),
        });
        const body = await res.json().catch(() => ({}));
        if (res.ok && body.ok) {
          alerted = true;
        } else {
          await kv.delete(WEBHOOK_ALERT_KV_KEY).catch(() => {});
        }
      } catch {
        await kv.delete(WEBHOOK_ALERT_KV_KEY).catch(() => {});
      }
    }
  }

  return { checked: true, ...record, alerted };
}
