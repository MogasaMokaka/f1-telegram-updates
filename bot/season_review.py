"""End-of-season review computation, formatting, and Telegram sequence sender."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bot.data_export import compute_season_stats
from bot.extras import compute_teammate_battles, format_monthly_penalty_points_summary
from bot.formatter import (
    STICKER_TROPHY,
    TelegramPost,
    _esc,
    _format_driver_code,
    _format_driver_full_name,
    _format_table,
    _render_rich_table,
    _short_team_name,
)
from bot.telegram import SendResult


@dataclass
class SeasonReviewBundle:
    """Formatted posts for the end-of-season review sequence."""

    season: str
    headline: TelegramPost
    stats_post: TelegramPost
    highlights_post: TelegramPost


@dataclass
class SeasonReviewSendResult:
    """Result of sending (or dry-running) a season review sequence."""

    ok: bool = False
    sent_items: list[tuple[str, int | None]] = field(default_factory=list)
    planned_posts: list[TelegramPost] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _fmt_pts(val: float) -> str:
    return str(int(val)) if float(val).is_integer() else f"{val:.1f}"


def compute_biggest_movers(
    current_standings_data: dict[str, Any],
    prev_standings_data: dict[str, Any] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Compute biggest points gainers & losers vs previous season (drivers in both)."""
    if not prev_standings_data:
        return {"gainers": [], "losers": []}

    cur_lists = (
        current_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    )
    prev_lists = (
        prev_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    )
    if not cur_lists or not prev_lists:
        return {"gainers": [], "losers": []}

    prev_pts: dict[str, float] = {}
    for e in prev_lists[0].get("DriverStandings", []):
        did = str((e.get("Driver") or {}).get("driverId") or "")
        if did:
            prev_pts[did] = float(e.get("points") or 0)

    deltas: list[dict[str, Any]] = []
    for e in cur_lists[0].get("DriverStandings", []):
        drv = e.get("Driver") or {}
        did = str(drv.get("driverId") or "")
        if not did or did not in prev_pts:
            continue
        cur_p = float(e.get("points") or 0)
        old_p = prev_pts[did]
        cons = e.get("Constructors") or []
        team = _short_team_name(str(cons[-1].get("name") or "")) if cons else ""
        deltas.append(
            {
                "driver_id": did,
                "code": _format_driver_code(drv),
                "name": _format_driver_full_name(drv),
                "team": team,
                "prev_points": old_p,
                "points": cur_p,
                "delta": cur_p - old_p,
            }
        )

    gainers = sorted([d for d in deltas if d["delta"] > 0], key=lambda x: (-x["delta"], x["code"]))
    losers = sorted([d for d in deltas if d["delta"] < 0], key=lambda x: (x["delta"], x["code"]))
    return {"gainers": gainers[:3], "losers": losers[:3]}


def build_season_review_bundle(
    season: str | int,
    driver_standings_data: dict[str, Any],
    constructor_standings_data: dict[str, Any],
    season_races: list[dict[str, Any]],
    season_qualis: list[dict[str, Any]],
    *,
    prev_driver_standings_data: dict[str, Any] | None = None,
    penalty_points_tracker: dict[str, Any] | None = None,
) -> SeasonReviewBundle | None:
    """Build the headline + stats + highlights posts for the end-of-season review."""
    d_lists = (
        driver_standings_data.get("MRData", {}).get("StandingsTable", {}).get("StandingsLists", [])
    )
    c_lists = (
        constructor_standings_data.get("MRData", {})
        .get("StandingsTable", {})
        .get("StandingsLists", [])
    )
    if not d_lists or not d_lists[0].get("DriverStandings"):
        return None
    if not c_lists or not c_lists[0].get("ConstructorStandings"):
        return None

    season_str = str(season)
    d_standings = d_lists[0]["DriverStandings"]
    c_standings = c_lists[0]["ConstructorStandings"]

    d_champ = d_standings[0]
    d_champ_name = _format_driver_full_name(d_champ.get("Driver") or {})
    d_champ_cons = d_champ.get("Constructors") or []
    d_champ_team = _short_team_name(str(d_champ_cons[-1].get("name") or "")) if d_champ_cons else ""
    d_champ_pts = float(d_champ.get("points") or 0)
    d_champ_wins = int(d_champ.get("wins") or 0)
    d_margin_str = ""
    if len(d_standings) >= 2:
        p2_name = _format_driver_full_name(d_standings[1].get("Driver") or {})
        d_gap = d_champ_pts - float(d_standings[1].get("points") or 0)
        d_margin_str = f" (+{_fmt_pts(d_gap)} over {_esc(p2_name)})"

    c_champ = c_standings[0]
    c_champ_team = _short_team_name(str((c_champ.get("Constructor") or {}).get("name") or ""))
    c_champ_pts = float(c_champ.get("points") or 0)
    c_champ_wins = int(c_champ.get("wins") or 0)
    c_margin_str = ""
    if len(c_standings) >= 2:
        c2_team = _short_team_name(str((c_standings[1].get("Constructor") or {}).get("name") or ""))
        c_gap = c_champ_pts - float(c_standings[1].get("points") or 0)
        c_margin_str = f" (+{_fmt_pts(c_gap)} over {_esc(c2_team)})"

    stats = compute_season_stats(
        season_races,
        season_qualis,
        driver_standings_data,
        constructor_standings_data,
    )
    drv_stats = stats["drivers"]
    team_stats = stats["teams"]
    rounds_count = len(season_races) or int(d_lists[0].get("round") or 0)
    unique_winners = sum(1 for d in drv_stats if d["wins"] > 0)
    unique_poles = sum(1 for d in drv_stats if d["poles"] > 0)

    # 1. Headline Post (LOUD)
    headline_lines = [
        f"🏆 <b>{_esc(season_str)} Formula 1 Season Review</b>",
        "",
        f"👑 <b>Drivers' Champion:</b> {_esc(d_champ_name)} ({_esc(d_champ_team)})",
        f"   {_fmt_pts(d_champ_pts)} pts • {d_champ_wins} wins{d_margin_str}",
        "",
        f"🏗 <b>Constructors' Champion:</b> {_esc(c_champ_team)}",
        f"   {_fmt_pts(c_champ_pts)} pts • {c_champ_wins} wins{c_margin_str}",
        "",
        (
            f"📊 {rounds_count} Grands Prix • {unique_winners} race winners • "
            f"{unique_poles} pole-sitters"
        ),
        "<i>Full charts, season stats, movers &amp; teammate battles in replies below.</i>",
    ]
    headline_post = TelegramPost(
        post_type="season_review_headline",
        text="\n".join(headline_lines),
        rich_html=None,
        disable_notification=False,
    )

    # 2. Season Stats Post (SILENT, Rich Table + <pre> fallback)
    drv_pre_rows = [
        [d["code"], str(d["wins"]), str(d["poles"]), str(d["podiums"]), str(d["dnfs"])]
        for d in drv_stats
    ]
    drv_rich_rows = [
        [
            d["name"],
            d["team"],
            str(d["wins"]),
            str(d["poles"]),
            str(d["podiums"]),
            str(d["dnfs"]),
        ]
        for d in drv_stats
    ]
    team_pre_rows = [
        [t["name"][:12], str(t["wins"]), str(t["podiums"]), str(t["poles"])] for t in team_stats
    ]
    team_rich_rows = [
        [t["name"], str(t["wins"]), str(t["podiums"]), str(t["poles"]), str(t["dnfs"])]
        for t in team_stats
    ]

    d_hdr, d_sep, d_lines = _format_table(
        ["Drv", "W", "Pol", "Pod", "DNF"], drv_pre_rows, right_align={1, 2, 3, 4}
    )
    t_hdr, t_sep, t_lines = _format_table(
        ["Team", "W", "Pod", "Pol"], team_pre_rows, right_align={1, 2, 3}
    )

    best_team_line = ""
    if team_stats:
        best_t = team_stats[0]
        best_team_line = (
            f"🏗 <b>Best Team:</b> {_esc(best_t['name'])} "
            f"({best_t['wins']} wins, {best_t['podiums']} podiums)"
        )

    stats_plain_parts = [
        f"📊 <b>{_esc(season_str)} Season Stats</b>",
        "",
        "<b>Drivers (Wins / Poles / Podiums / DNFs)</b>",
        f"<pre>{d_hdr}\n{d_sep}\n" + "\n".join(d_lines) + "</pre>",
        "",
        "<b>Teams (Wins / Podiums / Poles)</b>",
        f"<pre>{t_hdr}\n{t_sep}\n" + "\n".join(t_lines) + "</pre>",
    ]
    if best_team_line:
        stats_plain_parts.extend(["", best_team_line])

    stats_rich_parts = [
        f"<h1>📊 {_esc(season_str)} Season Stats</h1>",
        "<h2>Drivers</h2>",
        _render_rich_table(["Driver", "Team", "Wins", "Poles", "Podiums", "DNFs"], drv_rich_rows),
        "<h2>Teams</h2>",
        _render_rich_table(["Team", "Wins", "Podiums", "Poles", "DNFs"], team_rich_rows),
    ]
    if best_team_line:
        stats_rich_parts.append(f"<p>{best_team_line}</p>")

    stats_post = TelegramPost(
        post_type="season_review_stats",
        text="\n".join(stats_plain_parts)[:4090],
        rich_html="\n".join(stats_rich_parts)[:30000],
        disable_notification=True,
    )

    # 3. Movers + Teammate Battles + Penalty Points (SILENT)
    prev_season_lbl = str(int(season_str) - 1) if season_str.isdigit() else "prev"
    movers = compute_biggest_movers(driver_standings_data, prev_driver_standings_data)
    battles = compute_teammate_battles(season_races, season_qualis, driver_standings_data)
    pp_summary = format_monthly_penalty_points_summary(penalty_points_tracker or {})

    hl_plain: list[str] = [f"🔍 <b>{_esc(season_str)} Season Highlights</b>"]
    hl_rich: list[str] = [f"<h1>🔍 {_esc(season_str)} Season Highlights</h1>"]

    if movers["gainers"] or movers["losers"]:
        hl_plain.append(f"\n<b>Biggest Movers vs {_esc(prev_season_lbl)}</b>")
        hl_rich.append(f"<h2>Biggest Movers vs {_esc(prev_season_lbl)}</h2>")
        mover_rows: list[list[str]] = []
        for g in movers["gainers"]:
            delta_s = f"+{_fmt_pts(g['delta'])}"
            hl_plain.append(
                f"📈 {_esc(g['name'])}: {delta_s} pts "
                f"({_fmt_pts(g['prev_points'])} → {_fmt_pts(g['points'])})"
            )
            mover_rows.append(
                [f"📈 {g['name']}", _fmt_pts(g["prev_points"]), _fmt_pts(g["points"]), delta_s]
            )
        for lo in movers["losers"]:
            delta_s = _fmt_pts(lo["delta"])
            hl_plain.append(
                f"📉 {_esc(lo['name'])}: {delta_s} pts "
                f"({_fmt_pts(lo['prev_points'])} → {_fmt_pts(lo['points'])})"
            )
            mover_rows.append(
                [f"📉 {lo['name']}", _fmt_pts(lo["prev_points"]), _fmt_pts(lo["points"]), delta_s]
            )
        hl_rich.append(
            _render_rich_table(["Driver", prev_season_lbl, season_str, "Change"], mover_rows)
        )

    if battles:
        b_pre = [[b["team"][:10], b["pair"], b["quali_h2h"], b["race_h2h"]] for b in battles]
        b_rich = [
            [
                b.get("team_full") or b["team"],
                b["pair"],
                b["quali_h2h"],
                b["race_h2h"],
                b["points"],
            ]
            for b in battles
        ]
        bh, bs, bl = _format_table(["Team", "Pair", "Q", "R"], b_pre)
        hl_plain.extend(
            [
                "\n<b>⚔️ Teammate Battle Winners</b>",
                f"<pre>{bh}\n{bs}\n" + "\n".join(bl) + "</pre>",
            ]
        )
        hl_rich.extend(
            [
                "<h2>⚔️ Teammate Battle Winners</h2>",
                _render_rich_table(["Team", "Drivers", "Quali H2H", "Race H2H", "Points"], b_rich),
            ]
        )

    if pp_summary:
        hl_plain.extend(["", pp_summary])
        hl_rich.append(f"<p>{pp_summary.replace(chr(10), '<br>')}</p>")
    else:
        pp_none = (
            "⚠️ <b>Penalty Points (Tracked since Dec 2026):</b> No penalty points recorded yet."
        )
        hl_plain.extend(["", pp_none])
        hl_rich.append(f"<p>{pp_none}</p>")

    highlights_post = TelegramPost(
        post_type="season_review_highlights",
        text="\n".join(hl_plain)[:4090],
        rich_html="\n".join(hl_rich)[:30000],
        disable_notification=True,
    )

    return SeasonReviewBundle(
        season=season_str,
        headline=headline_post,
        stats_post=stats_post,
        highlights_post=highlights_post,
    )


def send_season_review_sequence(
    bundle: SeasonReviewBundle,
    *,
    drivers_chart_png: bytes | None = None,
    constructors_chart_png: bytes | None = None,
    dry_run: bool = False,
    use_stickers: bool = True,
    message_prefix: str = "",
    send_sticker_fn: Callable[..., SendResult] | None = None,
    send_plain_fn: Callable[..., SendResult] | None = None,
    send_rich_fn: Callable[..., SendResult] | None = None,
    send_photo_fn: Callable[..., SendResult] | None = None,
) -> SeasonReviewSendResult:
    """Send the season review sequence: sticker -> LOUD headline -> SILENT replies."""
    result = SeasonReviewSendResult()

    def _pref(text: str) -> str:
        if not message_prefix:
            return text
        if text.startswith("<h1>"):
            return f"<h1>{message_prefix}{text[4:]}"
        return f"{message_prefix}{text}"

    # 1. Trophy sticker (SILENT)
    if use_stickers:
        if dry_run:
            result.sent_items.append(("sticker_trophy", None))
            result.planned_posts.append(
                TelegramPost(
                    post_type="sticker_trophy",
                    text="🏁 [sticker_trophy]",
                    disable_notification=True,
                )
            )
        elif send_sticker_fn is not None:
            s_res = send_sticker_fn(STICKER_TROPHY, disable_notification=True)
            if s_res.ok:
                result.sent_items.append(("sticker_trophy", s_res.message_id))

    # 2. Headline post (LOUD)
    hl_text = _pref(bundle.headline.text)
    if dry_run:
        result.ok = True
        result.sent_items.append(("season_review_headline", None))
        result.planned_posts.append(
            TelegramPost(
                post_type="season_review_headline",
                text=hl_text,
                disable_notification=False,
            )
        )
        headline_id: int | None = 0
    else:
        assert send_plain_fn is not None
        h_res = send_plain_fn(hl_text, disable_notification=False)
        if not (h_res.ok or h_res.delivery_uncertain):
            result.errors.append(f"Season review headline failed: {h_res.error}")
            return result
        result.ok = True
        headline_id = h_res.message_id
        result.sent_items.append(("season_review_headline", headline_id))

    # 3. Drivers' points progression chart (SILENT reply)
    d_cap = _pref(f"📈 {bundle.season} Drivers' Championship Progression (Top 10)")
    if drivers_chart_png is not None:
        if dry_run:
            result.sent_items.append(("season_review_drivers_chart", None))
            result.planned_posts.append(
                TelegramPost(
                    post_type="season_review_drivers_chart",
                    text=d_cap,
                    disable_notification=True,
                )
            )
        elif send_photo_fn is not None:
            p_res = send_photo_fn(
                drivers_chart_png,
                filename=f"{bundle.season}_drivers_progression.png",
                caption=d_cap,
                reply_to_message_id=headline_id,
                disable_notification=True,
            )
            if p_res.ok:
                result.sent_items.append(("season_review_drivers_chart", p_res.message_id))
            else:
                result.errors.append(f"Drivers chart failed: {p_res.error}")

    # 4. Constructors' points progression chart (SILENT reply)
    c_cap = _pref(f"🏗 {bundle.season} Constructors' Championship Progression")
    if constructors_chart_png is not None:
        if dry_run:
            result.sent_items.append(("season_review_constructors_chart", None))
            result.planned_posts.append(
                TelegramPost(
                    post_type="season_review_constructors_chart",
                    text=c_cap,
                    disable_notification=True,
                )
            )
        elif send_photo_fn is not None:
            p_res = send_photo_fn(
                constructors_chart_png,
                filename=f"{bundle.season}_constructors_progression.png",
                caption=c_cap,
                reply_to_message_id=headline_id,
                disable_notification=True,
            )
            if p_res.ok:
                result.sent_items.append(("season_review_constructors_chart", p_res.message_id))
            else:
                result.errors.append(f"Constructors chart failed: {p_res.error}")

    # 5 & 6. Stats table + Highlights replies (SILENT)
    for post in (bundle.stats_post, bundle.highlights_post):
        p_text = _pref(post.text)
        p_rich = _pref(post.rich_html) if post.rich_html else None
        if dry_run:
            result.sent_items.append((post.post_type, None))
            result.planned_posts.append(
                TelegramPost(
                    post_type=post.post_type,
                    text=p_text,
                    rich_html=p_rich,
                    disable_notification=True,
                )
            )
        else:
            if p_rich and send_rich_fn is not None:
                r_res = send_rich_fn(
                    p_rich,
                    p_text,
                    reply_to_message_id=headline_id,
                    disable_notification=True,
                )
            elif send_plain_fn is not None:
                r_res = send_plain_fn(
                    p_text,
                    reply_to_message_id=headline_id,
                    disable_notification=True,
                )
            else:
                continue
            if r_res.ok:
                result.sent_items.append((post.post_type, r_res.message_id))
            else:
                result.errors.append(f"{post.post_type} failed: {r_res.error}")

    return result
