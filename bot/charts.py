"""Dark-mode 1280x720 F1 matplotlib charts and circuit track maps."""

from __future__ import annotations

import io
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from bot.formatter import _short_team_name

ASSETS_TRACKS_DIR = Path(__file__).resolve().parent.parent / "assets" / "tracks"

BG_COLOR = "#0D1117"
PANEL_COLOR = "#161B22"
GRID_COLOR = "#30363D"
TEXT_COLOR = "#F0F6FC"
MUTED_COLOR = "#8B949E"

COMPOUND_COLORS: dict[str, str] = {
    "SOFT": "#E8002D",
    "MEDIUM": "#FFD700",
    "HARD": "#EAEAEA",
    "INTERMEDIATE": "#39B54A",
    "WET": "#0082FA",
}

COMPOUND_TEXT_COLORS: dict[str, str] = {
    "SOFT": "#FFFFFF",
    "MEDIUM": "#111111",
    "HARD": "#111111",
    "INTERMEDIATE": "#111111",
    "WET": "#FFFFFF",
}

FALLBACK_TEAM_COLORS: dict[str, str] = {
    "red_bull": "#3671C6",
    "mercedes": "#27F4D2",
    "ferrari": "#E8002D",
    "mclaren": "#FF8000",
    "aston_martin": "#229971",
    "alpine": "#0093CC",
    "williams": "#64C4FF",
    "rb": "#6692FF",
    "haas": "#B6BABD",
    "audi": "#F50537",
    "sauber": "#52E252",
    "cadillac": "#D4AF37",
}


def _hex_color(raw: str | None, fallback: str = "#58A6FF") -> str:
    if not raw:
        return fallback
    s = str(raw).strip().lstrip("#")
    if len(s) == 6 and all(c in "0123456789abcdefABCDEF" for c in s):
        return f"#{s}"
    return fallback


def _new_figure() -> tuple[Any, Any]:
    fig, ax = plt.subplots(figsize=(12.8, 7.2), dpi=100)
    fig.patch.set_facecolor(BG_COLOR)
    ax.set_facecolor(PANEL_COLOR)
    ax.tick_params(colors=TEXT_COLOR, labelsize=11)
    for spine in ax.spines.values():
        spine.set_color(GRID_COLOR)
    ax.grid(color=GRID_COLOR, linestyle="--", linewidth=0.6, alpha=0.6)
    return fig, ax


def _finish_png(fig: Any) -> bytes:
    fig.text(
        0.985,
        0.015,
        "F1 Updates",
        color=MUTED_COLOR,
        fontsize=10,
        ha="right",
        va="bottom",
        alpha=0.85,
        fontweight="bold",
    )
    buf = io.BytesIO()
    fig.tight_layout(rect=[0.01, 0.03, 0.99, 0.97])
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor(), dpi=100)
    plt.close(fig)
    return buf.getvalue()


def _build_openf1_driver_meta(drivers: list[dict[str, Any]]) -> dict[int, dict[str, str]]:
    meta: dict[int, dict[str, str]] = {}
    team_seen: dict[str, int] = {}
    for d in drivers:
        num = d.get("driver_number")
        if num is None:
            continue
        n = int(num)
        code = str(d.get("name_acronym") or f"#{n}").upper()[:3]
        team = str(d.get("team_name") or "Unknown")
        color = _hex_color(d.get("team_colour"))
        idx = team_seen.get(team, 0)
        team_seen[team] = idx + 1
        meta[n] = {
            "code": code,
            "team": team,
            "color": color,
            "linestyle": "-" if idx == 0 else "--",
        }
    return meta


def render_position_chart(
    gp_name: str,
    drivers: list[dict[str, Any]],
    laps: list[dict[str, Any]],
    positions: list[dict[str, Any]],
    *,
    is_sprint: bool = False,
) -> bytes | None:
    """1a. Position per lap for every driver, DNFs ending where they retired."""
    if not drivers or not laps or not positions:
        return None

    meta = _build_openf1_driver_meta(drivers)

    # Build sorted position timeline per driver: [(ts, pos), ...]
    pos_by_drv: dict[int, list[tuple[float, int]]] = {}
    for p in positions:
        num = p.get("driver_number")
        pos = p.get("position")
        ds = str(p.get("date") or "")
        if num is None or pos is None or not ds:
            continue
        try:
            ts = datetime.fromisoformat(ds.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        pos_by_drv.setdefault(int(num), []).append((ts, int(pos)))
    for arr in pos_by_drv.values():
        arr.sort(key=lambda x: x[0])

    # Map each driver's lap_number -> position at lap end (date_start + lap_duration)
    lap_pos: dict[int, dict[int, int]] = {}
    max_lap = 0
    for lap in laps:
        num = lap.get("driver_number")
        lnum = lap.get("lap_number")
        ds = str(lap.get("date_start") or "")
        if num is None or lnum is None or not ds:
            continue
        n, ln = int(num), int(lnum)
        max_lap = max(max_lap, ln)
        try:
            ts = datetime.fromisoformat(ds.replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        dur = lap.get("lap_duration")
        if isinstance(dur, (int, float)) and dur > 0:
            ts += float(dur)

        series = pos_by_drv.get(n)
        if not series:
            continue
        # Latest position at or before lap end
        chosen = series[0][1]
        for pts, pval in series:
            if pts <= ts:
                chosen = pval
            else:
                break
        lap_pos.setdefault(n, {})[ln] = chosen

    if not lap_pos or max_lap < 2:
        return None

    fig, ax = _new_figure()
    max_pos = 0
    for n, lp in lap_pos.items():
        xs = sorted(lp.keys())
        ys = [lp[x] for x in xs]
        if not xs:
            continue
        max_pos = max(max_pos, max(ys))
        info = meta.get(n, {"code": f"#{n}", "color": "#58A6FF", "linestyle": "-"})
        ax.plot(
            xs,
            ys,
            color=info["color"],
            linestyle=info["linestyle"],
            linewidth=2.0,
            alpha=0.92,
        )
        # Mark DNF if retired early
        if xs[-1] < max_lap - 2:
            ax.scatter(
                [xs[-1]], [ys[-1]], color=info["color"], marker="x", s=65, linewidths=2.2, zorder=5
            )
        ax.text(
            xs[-1] + 0.5,
            ys[-1],
            info["code"],
            color=info["color"],
            fontsize=9.5,
            va="center",
            fontweight="bold",
        )

    sess = "Sprint" if is_sprint else "Race"
    ax.set_title(
        f"{gp_name} — {sess} Position Chart",
        color=TEXT_COLOR,
        fontsize=16,
        fontweight="bold",
        pad=12,
    )
    ax.set_xlabel("Lap", color=TEXT_COLOR, fontsize=12)
    ax.set_ylabel("Position", color=TEXT_COLOR, fontsize=12)
    ax.set_xlim(1, max_lap + 3.5)
    ax.set_ylim(max(20, max_pos) + 0.8, 0.2)
    ax.set_yticks(range(1, max(20, max_pos) + 1))
    return _finish_png(fig)


def render_tyre_strategy_chart(
    gp_name: str,
    drivers: list[dict[str, Any]],
    stints: list[dict[str, Any]],
    finishing_order: list[int] | None = None,
    *,
    is_sprint: bool = False,
) -> bytes | None:
    """1b. Horizontal stacked tyre strategy bars per driver coloured by compound."""
    if not drivers or not stints:
        return None

    meta = _build_openf1_driver_meta(drivers)
    by_drv: dict[int, list[dict[str, Any]]] = {}
    max_lap = 0
    for st in stints:
        num = st.get("driver_number")
        if num is None:
            continue
        by_drv.setdefault(int(num), []).append(st)
        le = st.get("lap_end")
        if le is not None:
            max_lap = max(max_lap, int(le))

    if not by_drv:
        return None

    ordered = [n for n in (finishing_order or sorted(by_drv.keys())) if n in by_drv]
    for n in sorted(by_drv.keys()):
        if n not in ordered:
            ordered.append(n)
    ordered = ordered[:22]

    fig, ax = _new_figure()
    y_positions = list(range(len(ordered)))

    for y, n in enumerate(ordered):
        d_stints = sorted(by_drv[n], key=lambda s: int(s.get("stint_number") or 0))
        for st in d_stints:
            ls = int(st.get("lap_start") or 1)
            le = int(st.get("lap_end") or ls)
            length = max(1, le - ls + 1)
            comp = str(st.get("compound") or "UNKNOWN").upper()
            color = COMPOUND_COLORS.get(comp, "#8B949E")
            tcolor = COMPOUND_TEXT_COLORS.get(comp, "#FFFFFF")
            ax.barh(
                y,
                length,
                left=ls - 1,
                height=0.68,
                color=color,
                edgecolor=BG_COLOR,
                linewidth=1.5,
            )
            if length >= 3:
                ax.text(
                    (ls - 1) + length / 2.0,
                    y,
                    f"{comp[:1]} {length}",
                    color=tcolor,
                    fontsize=9,
                    ha="center",
                    va="center",
                    fontweight="bold",
                )

    labels = [meta.get(n, {"code": f"#{n}"})["code"] for n in ordered]
    ax.set_yticks(y_positions)
    ax.set_yticklabels(labels, fontsize=10, fontweight="bold")
    ax.invert_yaxis()
    ax.set_xlim(0, max(max_lap + 2, 10))
    ax.set_xlabel("Laps", color=TEXT_COLOR, fontsize=12)
    sess = "Sprint" if is_sprint else "Race"
    ax.set_title(
        f"{gp_name} — {sess} Tyre Strategy",
        color=TEXT_COLOR,
        fontsize=16,
        fontweight="bold",
        pad=12,
    )

    # Compact legend
    from matplotlib.patches import Patch

    legend_patches = [
        Patch(facecolor=COMPOUND_COLORS[c], label=c.title())
        for c in ("SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET")
    ]
    ax.legend(
        handles=legend_patches,
        loc="lower right",
        facecolor=BG_COLOR,
        edgecolor=GRID_COLOR,
        labelcolor=TEXT_COLOR,
        ncol=5,
        fontsize=9.5,
    )
    return _finish_png(fig)


def render_championship_progression_chart(
    season: str | int,
    per_round_standings: list[tuple[int, list[dict[str, Any]]]],
) -> bytes | None:
    """1c. Cumulative championship points per round for top 10 drivers."""
    if len(per_round_standings) < 2:
        return None

    per_round_standings = sorted(per_round_standings, key=lambda x: x[0])
    latest_entries = per_round_standings[-1][1][:10]
    if not latest_entries:
        return None

    top10_ids: list[str] = []
    drv_meta: dict[str, dict[str, str]] = {}
    team_seen: dict[str, int] = {}
    for entry in latest_entries:
        drv = entry.get("Driver") or {}
        did = str(drv.get("driverId") or "")
        if not did:
            continue
        code = str(drv.get("code") or drv.get("familyName", "UNK")[:3]).upper()[:3]
        constructors = entry.get("Constructors") or []
        cid = str(constructors[-1].get("constructorId", "")) if constructors else ""
        color = FALLBACK_TEAM_COLORS.get(cid, "#58A6FF")
        idx = team_seen.get(cid, 0)
        team_seen[cid] = idx + 1
        top10_ids.append(did)
        drv_meta[did] = {"code": code, "color": color, "linestyle": "-" if idx == 0 else "--"}

    rounds = [r for r, _ in per_round_standings]
    pts_series: dict[str, list[float]] = {did: [] for did in top10_ids}
    for _, entries in per_round_standings:
        by_id = {
            str((e.get("Driver") or {}).get("driverId") or ""): float(e.get("points") or 0)
            for e in entries
        }
        for did in top10_ids:
            pts_series[did].append(by_id.get(did, 0.0))

    fig, ax = _new_figure()
    for did in top10_ids:
        info = drv_meta[did]
        ys = pts_series[did]
        ax.plot(
            rounds,
            ys,
            color=info["color"],
            linestyle=info["linestyle"],
            linewidth=2.3,
            marker="o",
            markersize=3.5,
        )
        ax.text(
            rounds[-1] + 0.25,
            ys[-1],
            f"{info['code']} ({int(ys[-1])})",
            color=info["color"],
            fontsize=9.5,
            va="center",
            fontweight="bold",
        )

    ax.set_title(
        f"{season} F1 Drivers' Championship Progression (Top 10)",
        color=TEXT_COLOR,
        fontsize=16,
        fontweight="bold",
        pad=12,
    )
    ax.set_xlabel("Round", color=TEXT_COLOR, fontsize=12)
    ax.set_ylabel("Points", color=TEXT_COLOR, fontsize=12)
    ax.set_xlim(rounds[0] - 0.3, rounds[-1] + 2.4)
    ax.set_xticks(rounds)
    return _finish_png(fig)


def render_constructors_progression_chart(
    season: str | int,
    per_round_standings: list[tuple[int, list[dict[str, Any]]]],
) -> bytes | None:
    """Cumulative championship points per round for all constructors."""
    if len(per_round_standings) < 2:
        return None

    per_round_standings = sorted(per_round_standings, key=lambda x: x[0])
    latest_entries = per_round_standings[-1][1]
    if not latest_entries:
        return None

    team_ids: list[str] = []
    team_meta: dict[str, dict[str, str]] = {}
    for entry in latest_entries:
        con = entry.get("Constructor") or {}
        cid = str(con.get("constructorId") or "")
        if not cid:
            continue
        name = _short_team_name(str(con.get("name") or cid))
        color = FALLBACK_TEAM_COLORS.get(cid, "#58A6FF")
        team_ids.append(cid)
        team_meta[cid] = {"name": name, "color": color}

    if not team_ids:
        return None

    rounds = [r for r, _ in per_round_standings]
    pts_series: dict[str, list[float]] = {cid: [] for cid in team_ids}
    for _, entries in per_round_standings:
        by_id = {
            str((e.get("Constructor") or {}).get("constructorId") or ""): float(
                e.get("points") or 0
            )
            for e in entries
        }
        for cid in team_ids:
            pts_series[cid].append(by_id.get(cid, 0.0))

    fig, ax = _new_figure()
    for cid in team_ids:
        info = team_meta[cid]
        ys = pts_series[cid]
        ax.plot(
            rounds,
            ys,
            color=info["color"],
            linewidth=2.4,
            marker="o",
            markersize=3.5,
        )
        ax.text(
            rounds[-1] + 0.25,
            ys[-1],
            f"{info['name']} ({int(ys[-1])})",
            color=info["color"],
            fontsize=9.2,
            va="center",
            fontweight="bold",
        )

    ax.set_title(
        f"{season} F1 Constructors' Championship Progression",
        color=TEXT_COLOR,
        fontsize=16,
        fontweight="bold",
        pad=12,
    )
    ax.set_xlabel("Round", color=TEXT_COLOR, fontsize=12)
    ax.set_ylabel("Points", color=TEXT_COLOR, fontsize=12)
    ax.set_xlim(rounds[0] - 0.3, rounds[-1] + 3.2)
    ax.set_xticks(rounds)
    return _finish_png(fig)


def render_quali_speed_trace_chart(
    gp_name: str,
    p1_label: str,
    p1_color: str,
    p2_label: str,
    p2_color: str,
    p1_car_data: list[dict[str, Any]],
    p2_car_data: list[dict[str, Any]],
) -> bytes | None:
    """1d. Pole lap vs P2 speed trace (km/h vs normalized lap distance %)."""

    def _extract_speed_distance(
        samples: list[dict[str, Any]],
    ) -> tuple[np.ndarray, np.ndarray] | None:
        pts: list[tuple[float, float]] = []
        for s in samples:
            sp = s.get("speed")
            ds = str(s.get("date") or "")
            if sp is None or not ds:
                continue
            try:
                ts = datetime.fromisoformat(ds.replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
            pts.append((ts, float(sp)))
        if len(pts) < 10:
            return None
        pts.sort(key=lambda x: x[0])
        times = np.array([p[0] for p in pts])
        speeds = np.array([p[1] for p in pts])
        dt = np.diff(times, prepend=times[0])
        dist = np.cumsum(speeds * (1000.0 / 3600.0) * dt)
        if dist[-1] <= 0:
            return None
        dist_pct = (dist / dist[-1]) * 100.0
        return dist_pct, speeds

    s1 = _extract_speed_distance(p1_car_data)
    s2 = _extract_speed_distance(p2_car_data)
    if s1 is None or s2 is None:
        return None

    fig, ax = _new_figure()
    c1 = _hex_color(p1_color, "#27F4D2")
    c2 = _hex_color(p2_color, "#FF8000")
    ls2 = "--" if c1.lower() == c2.lower() else "-"

    ax.plot(s1[0], s1[1], color=c1, linewidth=2.3, label=p1_label)
    ax.plot(s2[0], s2[1], color=c2, linewidth=2.1, linestyle=ls2, label=p2_label)

    ax.set_title(
        f"{gp_name} — Qualifying Speed Trace (P1 vs P2)",
        color=TEXT_COLOR,
        fontsize=16,
        fontweight="bold",
        pad=12,
    )
    ax.set_xlabel("Lap Distance (%)", color=TEXT_COLOR, fontsize=12)
    ax.set_ylabel("Speed (km/h)", color=TEXT_COLOR, fontsize=12)
    ax.set_xlim(0, 100)
    ax.legend(
        loc="lower right",
        facecolor=BG_COLOR,
        edgecolor=GRID_COLOR,
        labelcolor=TEXT_COLOR,
        fontsize=11,
    )
    return _finish_png(fig)


def render_track_map(
    gp_name: str,
    circuit_id: str,
    location_points: list[dict[str, Any]],
    *,
    save_dir: Path = ASSETS_TRACKS_DIR,
) -> bytes | None:
    """2. Draw circuit outline from OpenF1 /location, mark S/F + direction, save & reuse."""
    safe_id = "".join(
        c for c in (circuit_id or gp_name.lower().replace(" ", "_")) if c.isalnum() or c in "_-"
    )
    out_path = save_dir / f"{safe_id}.png"
    if out_path.exists():
        return out_path.read_bytes()

    coords: list[tuple[float, float]] = []
    for pt in location_points:
        x = pt.get("x")
        y = pt.get("y")
        if x is None or y is None:
            continue
        xf, yf = float(x), float(y)
        if xf == 0.0 and yf == 0.0:
            continue
        coords.append((xf, yf))

    if len(coords) < 20:
        return None

    xs = np.array([c[0] for c in coords])
    ys = np.array([c[1] for c in coords])

    fig, ax = _new_figure()
    ax.grid(False)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])
    ax.set_aspect("equal", adjustable="datalim")

    # Outer glow + crisp track line
    ax.plot(xs, ys, color="#58A6FF", linewidth=11, alpha=0.22, solid_capstyle="round")
    ax.plot(xs, ys, color="#F0F6FC", linewidth=4.5, solid_capstyle="round")

    # Start/Finish marker
    ax.scatter(
        [xs[0]], [ys[0]], color="#39B54A", s=160, zorder=6, edgecolors="#FFFFFF", linewidths=2
    )
    ax.annotate(
        "Start / Finish",
        xy=(xs[0], ys[0]),
        xytext=(15, 15),
        textcoords="offset points",
        color="#39B54A",
        fontsize=12,
        fontweight="bold",
    )

    # Direction of travel arrow
    arrow_idx = min(len(xs) - 1, max(3, len(xs) // 25))
    ax.annotate(
        "",
        xy=(xs[arrow_idx], ys[arrow_idx]),
        xytext=(xs[0], ys[0]),
        arrowprops=dict(arrowstyle="->", color="#FFD700", lw=3.0, mutation_scale=22),
        zorder=7,
    )

    ax.set_title(
        f"{gp_name} — Circuit Map", color=TEXT_COLOR, fontsize=18, fontweight="bold", pad=14
    )
    png_bytes = _finish_png(fig)

    save_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(png_bytes)
    return png_bytes
