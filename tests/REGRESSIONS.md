# Mini App & Bot Regression Ledger

Every UI or sync bug fixed is logged here with the exact automated test that guards against it.
CI runs `tests/test_regressions_ledger.py`, which parses this table and fails if any listed test is removed or renamed.

| # | Bug Fixed | Guarding Test |
| :---: | :--- | :--- |
| 1 | Fullscreen safe-area top-bar content bleed | `tests/test_ui_miniapp.py::test_miniapp_full_qa_portrait_and_landscape` |
| 2 | Last row hidden behind bottom MainButton | `tests/test_ui_miniapp.py::test_miniapp_full_qa_portrait_and_landscape` |
| 3 | Channel vs Mini App TBC mismatch (Pages deploy skipped + manifest sync) | `tests/test_phase6g.py::test_snapshot_produces_identical_data_for_channel_and_site` |
| 4 | Manifest content-hash version bump on calendar/data change | `tests/test_phase6g.py::test_manifest_versions_change_when_content_changes` |
| 5 | 2027 Stats & Standings season leak (falling back to 2026) | `worker/test/h2h.test.js::selectSeasonData NEVER falls back to another season's data` |
| 6 | 2027 Charts & FIA season leaks (showing 2026 charts/docs) | `tests/test_phase6h.py::test_per_season_charts_fia_season_and_antonelli_dnf` |
| 7 | 2027 Bahrain race polluting 2026 archived files | `tests/test_phase6h.py::test_2027_bahrain_simulation_lands_in_2027_only_and_keeps_2026_untouched` |
| 8 | Favourite team header accent not applying in fullscreen | `tests/test_ui_miniapp.py::test_miniapp_full_qa_portrait_and_landscape` |
| 9 | Share transient network error / missing CORS on Worker error | `tests/test_ui_miniapp.py::test_share_recovers_from_transient_network_drop` |
| 10 | Worker `/api/share` CORS on error & rich card table (no `<pre>`) | `worker/test/commands.test.js::/api/share returns CORS headers even when upstream throws and sends rich_message (not <pre>)` |
| 11 | Header see-through while scrolling (rgba gradient transparency) | `tests/test_ui_miniapp.py::test_header_opacity_all_teams_light_and_dark_and_scroll_screenshot` |
| 12 | Second share without closing app failing (`shareMessageSent`/`Failed` + fresh ID) | `tests/test_ui_miniapp.py::test_multi_share_without_closing_app` |
| 13 | FIA URL rename causing duplicate channel re-posts (dedup by identity + silent update on text change) | `tests/test_fia_fixes.py::test_fia_identity_dedup_rename_and_content_change` |
| 14 | FIA summonses (Right of Review & standard) falling back to broken bullets or leaking steward signatures | `tests/test_fia_fixes.py::test_fia_summons_parser_right_of_review_and_standard` |
| 15 | FIA cover-page metadata & signatures bleeding into Stewards' Decision fields (Doc 40) | `tests/test_fia_fixes.py::test_fia_doc40_no_cover_bleed_and_no_signatures` |
| 16 | Off-season calendar rollover leaving FIA `car_map` empty (Car 1 unmapped) | `tests/test_fia_fixes.py::test_fia_car_map_offseason_resolves_doc_season` |
| 17 | FIA summonses referencing the same Document N (Car 1 + FIA) not grouped | `tests/test_fia_fixes.py::test_fia_grouping_by_reference_and_party_column` |
| 18 | FIA `car_map` falling back to previous season (X-1) for a season X doc when season X has no driver data yet | `tests/test_fia_fixes.py::test_fia_car_map_strict_per_season_no_previous_season_fallback` |
| 19 | Channel vs `fia.json` title/party/driver mismatch not detected or not alerting rate-limited `data mismatch fia` | `tests/test_fia_fixes.py::test_fia_consistency_check_reexports_and_alerts_on_persistent_mismatch` |
| 20 | Mini App FIA tab resolving car numbers client-side instead of showing exported per-season JSON verbatim | `tests/test_ui_miniapp.py::test_miniapp_fia_tab_strict_per_season_car_names` |
| 21 | Worker commands mapping car numbers client-side instead of rendering exported JSON verbatim | `worker/test/commands.test.js::Worker commands never resolve car numbers client-side and only render exported JSON names` |
| 22 | Amended results (post-race penalty removed / Right of Review) not detected: no loud "📝 Results amended" reply, stale pinned standings, stale site/data | `tests/test_amended_results.py::test_amended_results_5s_penalty_removed_posts_reply_edits_pinned_and_reexports` |
| 23 | Cosmetic Jolpica changes (points "25" vs "25.0", extra fields) or empty responses announced as amendments | `tests/test_amended_results.py::test_amended_results_ignores_empty_and_cosmetic_jolpica_changes` |
| 24 | Standings catching up after a results amendment producing a second loud post instead of updating the same message | `tests/test_amended_results.py::test_amended_results_standings_catch_up_merges_into_same_message` |
| 25 | Worker DO live watcher re-announcing old OpenF1 lead changes / race control / pit rows if upstream repeats rows <= last seen timestamp | `worker/test/live_watcher.test.js::full sprint race weekend replay through Worker DO with fake Telegram & OpenF1` |
| 26 | FIA decisions with several numbered rulings cut off after Ruling 1 (Doc 67 Right of Review showed only "admissible", hiding the final rejection; Party was the title fragment with no driver) | `tests/test_fia_fixes.py::test_fia_doc67_right_of_review_all_rulings_and_final_outcome` |
| 27 | Negative ruling wording (rejected / not admissible / dismissed / NFA) read as a "yes" | `tests/test_fia_fixes.py::test_fia_ruling_negative_wording_never_reads_as_yes` |
| 28 | A 5xx/timeout from Telegram could double a post (rich send fell back to a plain copy; live watcher re-sent on the next tick) or lose it (race-control/pit/lead posts marked seen even when the send failed) | `tests/test_delivery.py::test_one_and_a_half_hours_of_502_zero_duplicates_zero_silent_losses`, `worker/test/outage.test.js` |
| 29 | 429 / never-connected answers were treated like failures with no retry; unclear answers were neither checked nor reported | `tests/test_delivery.py::test_429_waits_retry_after_then_posts_once`, `tests/test_delivery.py::test_timeout_that_did_not_post_is_sent_again_with_rewind_mark` |
| 30 | Nothing watched the Worker itself: a stopped cron or an expired GITHUB_TOKEN (dispatch failing) went unreported | `tests/test_heartbeat.py::test_stale_tick_alerts_with_minutes`, `worker/test/health.test.js` |
| 31 | No owner controls: the bot could not be paused, and items piling up during a stop would all be posted afterwards | `worker/test/owner.test.js`, `tests/test_delivery.py::test_skip_run_after_resume_records_but_never_sends` |
| 32 | Private chat had no navigation (each command a separate reply) and the webhook never received button taps (allowed_updates was only "message") | `worker/test/menu.test.js` |
| 33 | `?startapp=live` scrolled the Live tab into view while its button was still hidden, so it ended up half off-screen on a phone | `tests/test_ui_miniapp.py::test_live_tab_fully_visible_from_link_at_360px` |
| 34 | Jolpica 429 / empty qualifying or standings silently wiped `season_stats.json` and `stats/<season>.json` points and poles to zero (`b14b2c2`) | `tests/test_phase1_export_guards.py::test_b14b2c2_replay_jolpica_429_and_empty_qualis_never_overwrite_stats_with_zeros` |
| 35 | Every `state_changed` refetched all season rounds from Jolpica without caching finished rounds or respecting `Retry-After` on 429 | `tests/test_phase1_export_guards.py::test_runner_caches_finished_rounds_and_rate_limits_export_skipped_alert`, `tests/test_phase1_export_guards.py::test_jolpica_429_respects_retry_after_header` |
| 36 | OpenF1 mixed-case all-caps surnames (`"Lando NORRIS"`) leaked into FIA exports and posts when Jolpica drivers failed | `tests/test_phase1_export_guards.py::test_driver_name_normaliser_handles_all_caps_particles_and_special_names`, `worker/test/names.test.js::normalizeDriverName fixes all-caps surnames and preserves particles, Mc..., O'..., and Zhou Guanyu` |
| 37 | `deploy_pages` in `f1_bot.yml` checked out pre-poll `github.sha` instead of the pushed `after_sha` and lacked `concurrency: group: pages` | `tests/test_rollover_and_workflow.py::test_f1_bot_workflow_checks_out_after_sha_and_uses_pages_concurrency` |
| 38 | `rollover_season()` set `last_*` to `None` while `is_newer_round()` had no `min_season` check, risking re-posting 2026 finale on 2027 rollover, and left stale `last_posted_summary` | `tests/test_rollover_and_workflow.py::test_rollover_blocks_older_season_and_resets_last_posted_summary` |
| 39 | `heartbeat_check.run()` never removed `.heartbeat/alerted_now`, causing permanent Actions cache churn after the first alert | `tests/test_rollover_and_workflow.py::test_heartbeat_clears_stale_alerted_now_flag` |
| 40 | `LiveWatcherDO` lacked a tick lock, allowing overlapping `alarm()` and `POST /ensure` calls to run concurrent ticks | `worker/test/tick_lock.test.js` |
| 41 | Both `LiveWatcherDO` and Python `runner.py` could send/edit pinned session status and channel description simultaneously | `tests/test_audit_followups.py::test_python_yields_pinned_status_and_description_when_do_healthy` |
| 42 | `/api/alerts` lacked rate limiting, driver validation, and unchanged-write skip; `#set-driver` did not sync `/api/alerts` | `worker/test/audit_followups.test.js::/api/alerts validates favourite_driver, skips unchanged KV writes, and enforces rate limit` |
| 43 | `/api/share` trusted caller-supplied `richHtml`, `title`, and `startapp` instead of rendering server-side | `worker/test/audit_followups.test.js::/api/share ignores caller-supplied richHtml, title, and startapp` |
| 44 | `/resume` `SKIP_RUN_KV_KEY` was bypassed by owner `/run` and `LiveWatcherDO` session-end dispatch | `worker/test/audit_followups.test.js::owner /run honors unified SKIP_RUN_KV_KEY and clears it only on 204` |
| 45 | `watcherState` accumulated old seasons and session maps indefinitely without pruning | `worker/test/audit_followups.test.js::pruneWatcherState removes older seasons and caps keys` |
| 46 | Fixed session duration ignored red flags / rain delays instead of OpenF1 `date_end` / `CHEQUERED FLAG` | `worker/test/audit_followups.test.js::LiveWatcherDO defers finished until CHEQUERED FLAG on red-flagged session`, `tests/test_audit_followups.py::test_openf1_effective_ready_after_respects_date_end` |
| 47 | Failed `sportstimes` HTTP 503 caused `_resolve_active_calendar` to fall back to finished 2026 schedule, flipping `calendar_hash` and re-posting "2027 calendar not yet published" | `tests/test_calendar_stability.py::test_48h_flaky_2027_calendar_fetch_produces_zero_posts_and_stable_hash`, `tests/test_calendar_stability.py::test_resolve_active_calendar_never_falls_back_to_finished_older_season` |
| 48 | Source switch between `sportstimes` and `jolpica` with identical events could trigger duplicate calendar/next-race posts; no 24h cooldown or silent off-season default | `tests/test_calendar_stability.py::test_source_switch_with_same_events_never_posts`, `tests/test_calendar_stability.py::test_real_calendar_change_posts_once_silent_offseason_and_respects_cooldown` |
| 49 | Transient Jolpica HTTP 530 stripped `· Leader:` from channel description and flipped back 5 minutes later | `tests/test_calendar_stability.py::test_dec_20_to_26_replay_produces_zero_repeats_and_keeps_leader_description` |
