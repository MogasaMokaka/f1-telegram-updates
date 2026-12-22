"""Automated Playwright UI tests for the F1 Telegram Mini App (phone portrait & landscape)."""

from __future__ import annotations

import functools
import http.server
import json
import threading
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, Route, sync_playwright

SITE_DIR = Path(__file__).resolve().parent.parent / "site"

TELEGRAM_MOCK_JS = """
(() => {
  const cloudStore = new Map();
  const deviceStore = new Map();
  const listeners = new Map();
  const usedShareIds = new Set();
  let mainBtnClick = null;
  let backBtnClick = null;

  function emitEvent(name, payload) {
    (listeners.get(name) || []).forEach((fn) => fn(payload));
  }

  window.__tgCalls = {
    headerColors: [],
    bottomBarColors: [],
    sharedIds: [],
    failedEvents: [],
    failNextShareError: null,
    mainBtnVisible: false,
    mainBtnText: "",
    backBtnVisible: false,
    triggerMainButton() { if (mainBtnClick) mainBtnClick(); },
    triggerBackButton() { if (backBtnClick) backBtnClick(); },
    triggerEvent(name, payload) { emitEvent(name, payload); },
  };

  window.Telegram = {
    WebApp: {
      version: "9.0",
      initData: "user=%7B%22id%22%3A12345%7D&auth_date=1796900000&hash=mockhash",
      initDataUnsafe: { user: { id: 12345, is_premium: true }, start_param: "" },
      isFullscreen: true,
      safeAreaInset: { top: 44, bottom: 20, left: 0, right: 0 },
      contentSafeAreaInset: { top: 46, bottom: 0, left: 0, right: 0 },
      themeParams: {
        bg_color: "#0d1117",
        secondary_bg_color: "#161b22",
        text_color: "#f0f6fc",
        hint_color: "#8b949e",
        button_color: "#e10600",
        button_text_color: "#ffffff",
      },
      isVersionAtLeast: () => true,
      ready() {},
      expand() {},
      disableVerticalSwipes() {},
      unlockOrientation() {},
      requestFullscreen() { this.isFullscreen = true; },
      exitFullscreen() { this.isFullscreen = false; },
      onEvent(ev, cb) {
        if (!listeners.has(ev)) listeners.set(ev, []);
        listeners.get(ev).push(cb);
      },
      setHeaderColor(c) { window.__tgCalls.headerColors.push(c); },
      setBottomBarColor(c) { window.__tgCalls.bottomBarColors.push(c); },
      shareMessage(id, cb) {
        if (usedShareIds.has(id)) {
          window.__tgCalls.failedEvents.push({ id, error: "MESSAGE_EXPIRED" });
          setTimeout(() => {
            if (cb) cb(false);
            emitEvent("shareMessageFailed", { error: "MESSAGE_EXPIRED" });
          }, 15);
          return;
        }
        if (window.__tgCalls.failNextShareError) {
          const err = window.__tgCalls.failNextShareError;
          window.__tgCalls.failNextShareError = null;
          window.__tgCalls.failedEvents.push({ id, error: err });
          setTimeout(() => {
            if (cb) cb(false);
            emitEvent("shareMessageFailed", { error: err });
          }, 15);
          return;
        }
        usedShareIds.add(id);
        setTimeout(() => {
          window.__tgCalls.sharedIds.push(id);
          if (cb) cb(true);
          emitEvent("shareMessageSent");
        }, 15);
      },
      HapticFeedback: {
        selectionChanged() {},
        impactOccurred() {},
        notificationOccurred() {},
      },
      SettingsButton: { show() {}, onClick() {} },
      BackButton: {
        show() { window.__tgCalls.backBtnVisible = true; },
        hide() { window.__tgCalls.backBtnVisible = false; },
        onClick(cb) { backBtnClick = cb; },
      },
      MainButton: {
        setText(t) { window.__tgCalls.mainBtnText = t; },
        show() { window.__tgCalls.mainBtnVisible = true; },
        hide() { window.__tgCalls.mainBtnVisible = false; },
        showProgress() {},
        hideProgress() {},
        onClick(cb) { mainBtnClick = cb; },
        offClick() { mainBtnClick = null; },
      },
      SecondaryButton: {
        setText() {},
        show() {},
        hide() {},
        onClick() {},
        offClick() {},
      },
      CloudStorage: {
        getItem(k, cb) { cb(null, cloudStore.get(k) || ""); },
        setItem(k, v, cb) { cloudStore.set(k, String(v)); if (cb) cb(null, true); },
      },
      DeviceStorage: {
        getItem(k, cb) { cb(null, deviceStore.get(k) || ""); },
        setItem(k, v, cb) { deviceStore.set(k, String(v)); if (cb) cb(null, true); },
      },
    },
  };
})();
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


@pytest.fixture(scope="module")
def site_url() -> Generator[str, None, None]:
    handler = functools.partial(_QuietHandler, directory=str(SITE_DIR))
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        yield f"http://127.0.0.1:{port}"
        httpd.shutdown()


def _setup_page(
    page: Page,
    *,
    share_requests: list[dict[str, Any]],
    fail_first_share: bool = False,
) -> list[str]:
    errors: list[str] = []
    page.on("pageerror", lambda exc: errors.append(f"pageerror: {exc}"))
    page.on(
        "console",
        lambda msg: (
            errors.append(f"console.{msg.type}: {msg.text}") if msg.type == "error" else None
        ),
    )

    page.route(
        "https://telegram.org/js/telegram-web-app.js",
        lambda route: route.fulfill(
            status=200, content_type="application/javascript", body=TELEGRAM_MOCK_JS
        ),
    )

    share_attempts = {"count": 0}

    def _handle_share(route: Route) -> None:
        share_attempts["count"] += 1
        if fail_first_share and share_attempts["count"] == 1:
            route.abort("failed")
            return
        body = json.loads(route.request.post_data or "{}")
        share_requests.append(body)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "id": f"prep-{len(share_requests)}"}),
        )

    page.route("**/api/share", _handle_share)
    page.route(
        "**/api/alerts",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"ok": True, "enabled": False, "favourite_driver": None}),
        ),
    )
    return errors


def test_miniapp_full_qa_portrait_and_landscape(site_url: str) -> None:
    """Full Playwright QA suite: all tabs, season isolation, share, accent, deep links, layout."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()

        share_reqs: list[dict[str, Any]] = []
        errors = _setup_page(page, share_requests=share_reqs, fail_first_share=False)

        # 1. Load Mini App & verify off-season opens on Next, then Standings defaults to 2026 final
        page.goto(f"{site_url}/index.html", wait_until="networkidle")
        page.wait_for_selector("text=Bahrain Grand Prix")
        assert page.eval_on_selector(".tab-btn.active", "el => el.dataset.tab") == "next"

        page.click("[data-tab='standings']")
        page.wait_for_selector("text=Andrea Kimi Antonelli")
        assert "442" in page.inner_text("#tab-root")
        page.click("[data-standings-season='2027']")
        page.wait_for_selector("text=No races yet in 2027")
        page.click("[data-standings-season='2026']")
        page.wait_for_selector("text=Andrea Kimi Antonelli")

        # 2. Layout: Safe-area top bar does not overlap content & last row clears bottom button
        layout_portrait = page.evaluate(
            """() => {
              const chrome = document.getElementById('top-chrome').getBoundingClientRect();
              const firstCard = document.querySelector('#tab-root .card').getBoundingClientRect();
              window.scrollTo(0, document.body.scrollHeight);
              const rows = document.querySelectorAll('#tab-root tbody tr');
              const lastRow = rows[rows.length - 1].getBoundingClientRect();
              const docH = document.documentElement.scrollHeight;
              const scrollBottomGap = docH - (window.scrollY + lastRow.bottom);
              window.scrollTo(0, 0);
              return {
                chromeBottom: chrome.bottom,
                firstCardTop: firstCard.top,
                scrollBottomGap,
                mainBtnVisible: window.__tgCalls.mainBtnVisible,
              };
            }"""
        )
        assert layout_portrait["firstCardTop"] >= layout_portrait["chromeBottom"] - 1
        assert layout_portrait["mainBtnVisible"] is True
        assert layout_portrait["scrollBottomGap"] >= 60

        # 3. Share Standings (1st attempt aborts -> auto-retry succeeds, 2nd click succeeds)
        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 1")
        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 2")
        assert len(share_reqs) == 2
        assert share_reqs[0]["kind"] == "standings"
        assert "<table" in share_reqs[0].get("richHtml", "")
        assert "<pre>" not in share_reqs[0].get("richHtml", "")

        # 4. Next & Calendar tabs show 2027 Bahrain confirmed times (no TBC!)
        page.click("[data-tab='next']")
        page.wait_for_selector("text=Bahrain Grand Prix")
        next_txt = page.inner_text("#tab-root")
        assert "2027" in next_txt
        assert "Times TBC" not in next_txt

        page.click("[data-tab='calendar']")
        page.wait_for_selector("text=2027 Formula 1 Calendar")
        assert "24 rounds" in page.inner_text("#tab-root")

        # 5. Results: defaults to 2026 final results, 2027 empty, R7 Barcelona opens (DNF cl.)
        page.click("[data-tab='results']")
        page.wait_for_selector("[data-open-round='2026:7']")
        page.click("[data-archive-season='2027']")
        page.wait_for_selector("text=No races yet in 2027")
        page.click("[data-archive-season='2026']")
        page.wait_for_selector("[data-open-round='2026:7']")
        page.click("[data-open-round='2026:7']")
        page.wait_for_selector("text=DNF (cl.)")
        assert page.evaluate("window.__tgCalls.backBtnVisible") is True

        # Share Race Results calls /api/share + shareMessage
        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 3")
        assert share_reqs[2]["kind"] == "results"
        assert "<table" in share_reqs[2].get("richHtml", "")

        # BackButton returns to 2026 round list
        page.evaluate("window.__tgCalls.triggerBackButton()")
        page.wait_for_selector("[data-open-round='2026:23']")

        # 6. Stats & H2H: defaults to 2026 final stats, 2027 empty, 2021 VER/HAM works
        page.click("[data-tab='stats']")
        page.wait_for_selector("text=2026 final stats")
        page.click("[data-stats-season='2027']")
        page.wait_for_selector("text=No races yet in 2027")
        page.click("[data-stats-season='2021']")
        page.wait_for_selector("text=Max Verstappen")
        assert "Lewis Hamilton" in page.inner_text("#tab-root")
        page.click("[data-stats-mode='h2h']")
        page.wait_for_selector("text=No races yet in 2027")
        page.click("[data-h2h-season='2026']")
        page.wait_for_selector("text=Qualifying H2H")

        # 7. FIA tab: defaults to 2026 final FIA documents, 2027 empty, cards expand & filter works
        page.click("[data-tab='fia']")
        page.wait_for_selector(".fia-card-head")
        page.click("[data-fia-season='2027']")
        page.wait_for_selector("text=No FIA documents yet in 2027")
        page.click("[data-fia-season='2026']")
        page.wait_for_selector(".fia-card-head")
        page.click(".fia-card-head >> nth=0")
        page.wait_for_selector(".fia-card-body")
        page.click("[data-fia-filter='penalties']")
        assert len(page.locator(".fia-card").all()) > 0

        # 8. Charts tab: defaults to 2026 final charts, 2027 empty ("No charts yet in 2027")
        page.click("[data-tab='charts']")
        page.wait_for_selector(".chart-card")
        page.click("[data-charts-season='2027']")
        page.wait_for_selector("text=No charts yet in 2027")
        page.click("[data-charts-season='2026']")
        page.wait_for_selector(".chart-card")
        chart_titles = page.locator(".chart-title").all_inner_texts()
        assert len(chart_titles) > 0
        assert all("2026" in t for t in chart_titles)

        # 9. Settings: Favourite team sets header color & CSS accent + highlights Ferrari rows
        page.click("#btn-settings")
        page.wait_for_selector("#set-team")
        page.select_option("#set-team", "Ferrari")
        accent_now = page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--team-accent').trim()"
        )
        assert accent_now.upper() == "#E8002D"
        assert "#E8002D" in page.evaluate("window.__tgCalls.headerColors")

        # Re-open Standings 2026 and confirm Ferrari rows highlighted
        page.click("[data-tab='standings']")
        page.wait_for_selector(".fav-row")

        # Fullscreen event re-applies accent
        page.evaluate("window.__tgCalls.triggerEvent('fullscreenChanged')")
        assert page.evaluate("window.__tgCalls.headerColors").count("#E8002D") >= 2

        # 10. Landscape viewport check (844x390): no top-bar overlap
        page.set_viewport_size({"width": 844, "height": 390})
        page.wait_for_timeout(100)
        layout_land = page.evaluate(
            """() => {
              const chrome = document.getElementById('top-chrome').getBoundingClientRect();
              const firstCard = document.querySelector('#tab-root .card').getBoundingClientRect();
              return { chromeBottom: chrome.bottom, firstCardTop: firstCard.top };
            }"""
        )
        assert layout_land["firstCardTop"] >= layout_land["chromeBottom"] - 1

        # 11. Deep links (?startapp=...)
        page.goto(f"{site_url}/index.html?startapp=race-2026-7", wait_until="networkidle")
        page.wait_for_selector("text=DNF (cl.)")

        page.goto(f"{site_url}/index.html?startapp=h2h-VER-NOR-2024", wait_until="networkidle")
        page.wait_for_selector("text=Qualifying H2H")

        assert errors == [], f"Unexpected console/page errors: {errors}"
        browser.close()


def test_share_recovers_from_transient_network_drop(site_url: str) -> None:
    """Verify Share auto-retries once when mobile WebView drops the idle socket."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        share_reqs: list[dict[str, Any]] = []
        _setup_page(page, share_requests=share_reqs, fail_first_share=True)

        page.goto(f"{site_url}/index.html?startapp=standings", wait_until="networkidle")
        page.wait_for_selector("text=Andrea Kimi Antonelli")

        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 1")
        assert len(share_reqs) == 1
        browser.close()


def test_header_opacity_all_teams_light_and_dark_and_scroll_screenshot(site_url: str) -> None:
    """Header, tab bar, and sticky headers must be 100% opaque (alpha=1) with 0 scroll bleed."""
    from io import BytesIO

    from PIL import Image, ImageChops

    baseline_path = Path(__file__).resolve().parent / "golden" / "header_ferrari_dark.png"

    with sync_playwright() as p:
        browser = p.chromium.launch()
        for scheme, bg_hex in (("dark", "#0d1117"), ("light", "#f4f6f8")):
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                color_scheme=scheme,
            )
            page = context.new_page()
            share_reqs: list[dict[str, Any]] = []
            errors = _setup_page(page, share_requests=share_reqs)

            page.goto(f"{site_url}/index.html?startapp=standings", wait_until="networkidle")
            page.wait_for_selector("text=Andrea Kimi Antonelli")
            page.evaluate(
                f"""() => {{
                  window.Telegram.WebApp.themeParams.bg_color = "{bg_hex}";
                  window.__tgCalls.triggerEvent('themeChanged');
                }}"""
            )

            # Collect all team options from Settings
            page.click("#btn-settings")
            page.wait_for_selector("#set-team")
            team_values = page.eval_on_selector_all(
                "#set-team option", "opts => opts.map(o => o.value)"
            )
            assert "" in team_values and "Ferrari" in team_values

            for team in team_values:
                page.select_option("#set-team", team)
                page.click("[data-tab='standings']")
                page.wait_for_selector("thead th")

                opacity_check = page.evaluate(
                    """() => {
                      const parseAlpha = (c) => {
                        const re = /^rgba\\([^,]+,[^,]+,[^,]+,\\s*([\\d.]+)\\)/i;
                        const m = String(c || '').match(re);
                        if (m) return parseFloat(m[1]);
                        return String(c || '').startsWith('rgb(') ? 1.0 : 0.0;
                      };
                      const inspect = (sel) => {
                        const el = document.querySelector(sel);
                        const cs = getComputedStyle(el);
                        return {
                          bg: cs.backgroundColor,
                          bgImg: cs.backgroundImage,
                          alpha: parseAlpha(cs.backgroundColor),
                          opacity: parseFloat(cs.opacity),
                        };
                      };
                      return {
                        header: inspect('#top-chrome'),
                        tabBar: inspect('#tab-bar'),
                        stickyTh: inspect('thead th'),
                      };
                    }"""
                )
                for part_name, info in opacity_check.items():
                    assert info["alpha"] == 1.0, f"{scheme}/{team}/{part_name} alpha != 1: {info}"
                    assert info["opacity"] == 1.0, f"{scheme}/{team}/{part_name} opacity != 1"
                    assert info["bgImg"] == "none", f"{scheme}/{team}/{part_name} has bg image"

                if scheme == "dark" and team == "Ferrari":
                    # Wait for 200ms background-color CSS transition to settle before comparing
                    page.wait_for_timeout(260)
                    # Screenshot test: scroll Standings so rows sit directly behind #top-chrome
                    page.evaluate("window.scrollTo(0, 0)")
                    page.wait_for_timeout(50)
                    shot_top = page.locator("#top-chrome").screenshot()

                    page.evaluate("window.scrollTo(0, 260)")
                    page.wait_for_timeout(50)
                    shot_scrolled = page.locator("#top-chrome").screenshot()

                    img_top = Image.open(BytesIO(shot_top)).convert("RGB")
                    img_scrolled = Image.open(BytesIO(shot_scrolled)).convert("RGB")
                    # Exclude 1px sub-pixel clip rounding below #top-chrome's bottom edge
                    inner_box = (0, 0, img_top.width, img_top.height - 1)
                    diff = ImageChops.difference(
                        img_top.crop(inner_box), img_scrolled.crop(inner_box)
                    )
                    assert diff.getbbox() is None, (
                        "Header pixels changed when scrolling — content bled through header!"
                    )

                    if baseline_path.exists():
                        base_img = Image.open(baseline_path).convert("RGB")
                        assert img_scrolled.size == base_img.size
                        # Check solid opaque header color in top safe-area band (y=20)
                        px = img_scrolled.getpixel((img_scrolled.width // 2, 20))
                        base_px = base_img.getpixel((base_img.width // 2, 20))
                        assert px == base_px, f"Header safe-area RGB {px} != baseline {base_px}"

                page.click("#btn-settings")
                page.wait_for_selector("#set-team")

            assert errors == [], f"Unexpected errors in {scheme} mode: {errors}"
            context.close()
        browser.close()


def test_multi_share_without_closing_app(site_url: str) -> None:
    """3 shares in a row on Standings + 2 on Results without closing app, plus retry on failure."""
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 390, "height": 844})
        share_reqs: list[dict[str, Any]] = []
        errors = _setup_page(page, share_requests=share_reqs)

        page.goto(f"{site_url}/index.html?startapp=standings", wait_until="networkidle")
        page.wait_for_selector("text=Andrea Kimi Antonelli")

        # 3 shares in a row on Standings (2nd tap simulates shareMessageFailed -> auto-retry!)
        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 1")

        page.evaluate("window.__tgCalls.failNextShareError = 'MESSAGE_EXPIRED'")
        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 2")

        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 3")

        # Switch to Results -> 2026 R7 Barcelona -> 2 shares in a row without reload
        page.click("[data-tab='results']")
        page.wait_for_selector("[data-open-round='2026:7']")
        page.click("[data-open-round='2026:7']")
        page.wait_for_selector("text=DNF (cl.)")

        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 4")

        page.evaluate("window.__tgCalls.triggerMainButton()")
        page.wait_for_function("window.__tgCalls.sharedIds.length === 5")

        shared_ids = page.evaluate("window.__tgCalls.sharedIds")
        assert len(shared_ids) == 5
        assert len(set(shared_ids)) == 5, f"Prepared IDs were reused: {shared_ids}"
        # 5 succeeded + 1 retry after simulated MESSAGE_EXPIRED = 6 fresh /api/share calls
        assert len(share_reqs) == 6
        assert errors == [], f"Unexpected errors: {errors}"
        browser.close()


def test_miniapp_fia_tab_strict_per_season_car_names(site_url: str) -> None:
    """FIA tab renders exported fia.json verbatim (2027 'Car 1', 2026 'Car 1 (Norris)')."""
    fia_2027_empty = {
        "season": "2027",
        "grand_prix": "Bahrain Grand Prix",
        "documents": [
            {
                "title": "Summons - Car 1 - Alleged unsafe release",
                "grand_prix": "Bahrain Grand Prix",
                "doc_number": "12",
                "published": "12.03.27 14:00 AST",
                "pdf_url": "https://www.fia.com/system/files/documents/doc_12_-_2027_bahrain_grand_prix_-_summons_-_car_1_-_alleged_unsafe_release.pdf",
                "category": "summons",
                "session": "FP1",
                "one_line_decision": "Stewards' summons",
                "fields": {},
                "what_it_means": None,
                "driver_rows": [],
            }
        ],
        "updated_at": "2027-03-12T11:30:00Z",
        "version": "test2027fia",
    }
    fia_2026_offseason = {
        "season": "2026",
        "grand_prix": "Abu Dhabi Grand Prix",
        "documents": [
            {
                "title": "Summons - Car 1 (Lando Norris) - Right of Review (Document 62)",
                "grand_prix": "Abu Dhabi Grand Prix",
                "doc_number": "65",
                "published": "09.12.26 11:30 CET",
                "pdf_url": "https://www.fia.com/system/files/documents/doc_65_-_2026_abu_dhabi_grand_prix_-_summons_-_car_1_-_right_of_review_document_62.pdf",
                "category": "summons",
                "session": "Weekend",
                "one_line_decision": "Stewards' summons",
                "fields": {},
                "what_it_means": None,
                "driver_rows": [],
            }
        ],
        "updated_at": "2026-12-10T22:30:00Z",
        "version": "test2026fia",
    }

    with sync_playwright() as p:
        browser = p.chromium.launch()

        # 1) 2027 doc mentioning Car 1 with no 2027 driver data -> shows "Car 1" with no name
        ctx_2027 = browser.new_context(viewport={"width": 390, "height": 844})
        page1 = ctx_2027.new_page()
        errors1 = _setup_page(page1, share_requests=[])
        page1.route(
            "**/data/fia.json*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(fia_2027_empty),
            ),
        )
        page1.goto(f"{site_url}/index.html", wait_until="networkidle")
        page1.click("[data-tab='fia']")
        page1.wait_for_selector("text=Bahrain Grand Prix")
        fia_text_2027 = page1.locator("#tab-root").inner_text()
        assert "Summons - Car 1 - Alleged unsafe release" in fia_text_2027
        assert "Lando Norris" not in fia_text_2027
        assert "Car 1 (" not in fia_text_2027
        assert errors1 == [], f"Unexpected errors in 2027 FIA view: {errors1}"
        ctx_2027.close()

        # 2) 2026 doc mentioning Car 1 -> shows "Car 1 (Lando Norris)"
        ctx_2026 = browser.new_context(viewport={"width": 390, "height": 844})
        page2 = ctx_2026.new_page()
        errors2 = _setup_page(page2, share_requests=[])
        page2.route(
            "**/data/fia.json*",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(fia_2026_offseason),
            ),
        )
        page2.goto(f"{site_url}/index.html", wait_until="networkidle")
        page2.click("[data-tab='fia']")
        page2.wait_for_selector("[data-fia-season='2026']")
        page2.click("[data-fia-season='2026']")
        page2.wait_for_selector("text=Abu Dhabi Grand Prix")
        fia_text_2026 = page2.locator("#tab-root").inner_text()
        assert "Car 1 (Lando Norris)" in fia_text_2026
        assert errors2 == [], f"Unexpected errors in 2026 FIA view: {errors2}"
        ctx_2026.close()

        browser.close()


def test_offseason_defaults_tab_scroll_and_timezone_labels(site_url: str) -> None:
    """Off-season opens on Next, data tabs default to 2026 final data, link wins, friendly TZ."""
    with sync_playwright() as p:
        browser = p.chromium.launch()

        # Off-season default (dark 390px, EAT)
        ctx = browser.new_context(
            viewport={"width": 390, "height": 844},
            color_scheme="dark",
            timezone_id="Africa/Dar_es_Salaam",
        )
        page = ctx.new_page()
        errors = _setup_page(page, share_requests=[])
        page.goto(f"{site_url}/index.html", wait_until="networkidle")
        page.wait_for_selector(".tab-btn.active")
        assert page.eval_on_selector(".tab-btn.active", "el => el.dataset.tab") == "next"
        next_text = page.locator("#tab-root").inner_text()
        assert "Your time (EAT)" in next_text
        assert "Africa/Dar_es_Salaam" not in next_text
        assert page.locator(".tab-bar-wrap.has-more-right").count() == 1

        # Standings defaults to 2026 final standings; 2027 pill shows first race date
        page.click("[data-tab='standings']")
        page.wait_for_selector("text=2026 final standings")
        page.click("[data-standings-season='2027']")
        st_2027 = page.locator("#tab-root").inner_text()
        assert "No races yet in 2027" in st_2027
        assert "2027-03-12" in st_2027 or "Bahrain" in st_2027

        # Results, Stats, FIA, Charts default to 2026 final data
        page.click("[data-tab='results']")
        page.wait_for_selector("text=2026 final results")
        page.click("[data-tab='stats']")
        page.wait_for_selector("text=2026 final stats")
        page.click("[data-tab='fia']")
        page.wait_for_selector("text=2026 final FIA documents")
        page.click("[data-tab='charts']")
        page.wait_for_selector("text=2026 final charts")
        # Active tab (Charts) scrolled into view and no sideways page scroll
        metrics = page.evaluate(
            "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
        )
        assert metrics["sw"] <= metrics["iw"]
        assert errors == [], f"Unexpected errors: {errors}"
        ctx.close()

        # Explicit link tab still wins over off-season default (light 360px)
        ctx_link = browser.new_context(
            viewport={"width": 360, "height": 800},
            color_scheme="light",
            timezone_id="Africa/Dar_es_Salaam",
        )
        page_link = ctx_link.new_page()
        errors_link = _setup_page(page_link, share_requests=[])
        page_link.goto(f"{site_url}/index.html?startapp=standings", wait_until="networkidle")
        page_link.wait_for_selector("text=2026 final standings")
        assert page_link.eval_on_selector(".tab-btn.active", "el => el.dataset.tab") == "standings"
        metrics_link = page_link.evaluate(
            "() => ({ sw: document.documentElement.scrollWidth, iw: window.innerWidth })"
        )
        assert metrics_link["sw"] <= metrics_link["iw"]
        assert errors_link == [], f"Unexpected errors: {errors_link}"
        ctx_link.close()

        browser.close()


def test_live_tab_fully_visible_from_link_at_360px(site_url: str) -> None:
    """?startapp=live at 360 px shows the whole Live tab; refreshes never move the tab bar again."""
    active_tab = """() => {
        const bar = document.getElementById("tab-bar").getBoundingClientRect();
        const btn = document.querySelector(".tab-btn.active");
        const r = btn.getBoundingClientRect();
        return { tab: btn.dataset.tab, inside: r.left >= bar.left && r.right <= bar.right + 0.5 };
    }"""
    scroll_left = "() => document.getElementById('tab-bar').scrollLeft"
    live = json.loads((SITE_DIR / "data" / "live.json").read_text(encoding="utf-8"))
    manifest = json.loads((SITE_DIR / "data" / "manifest.json").read_text(encoding="utf-8"))
    served: dict[str, Any] = {"weekend": False, "version": "off"}

    def _live(route: Route) -> None:
        route.fulfill(json={**live, "weekend_active": served["weekend"]})

    def _manifest(route: Route) -> None:
        files = {**manifest["files"], "live.json": served["version"]}
        route.fulfill(json={**manifest, "files": files})

    with sync_playwright() as p:
        browser = p.chromium.launch()

        def _open(query: str) -> tuple[Page, list[str]]:
            page = browser.new_context(viewport={"width": 360, "height": 800}).new_page()
            errors = _setup_page(page, share_requests=[])
            page.route("**/data/live.json*", _live)
            page.route("**/data/manifest.json*", _manifest)
            page.clock.install()
            page.goto(f"{site_url}/index.html{query}", wait_until="networkidle")
            page.wait_for_selector(".tab-btn.active")
            return page, errors

        def _refresh(page: Page, ms: int) -> None:
            """Put the tab bar at the far left, let the timer fire and wait for the new render."""
            page.evaluate(
                """() => {
                    document.getElementById("tab-bar").scrollLeft = 0;
                    document.getElementById("tab-root").firstElementChild.id = "old-render";
                }"""
            )
            page.clock.run_for(ms)
            page.wait_for_selector("#old-render", state="detached")

        # Opened from the link: the Live button is un-hidden by the same render
        page, errors = _open("?startapp=live")
        assert page.evaluate(active_tab) == {"tab": "live", "inside": True}

        # The 30 s live refresh leaves the tab bar where the user put it
        _refresh(page, 31_000)
        assert page.evaluate(scroll_left) == 0
        assert errors == [], f"Unexpected errors: {errors}"
        page.context.close()

        # A race weekend starts while the app is open: the button appears once, the selected tab
        # comes back into view, and the next refresh does not move the bar
        page, errors = _open("?startapp=charts")
        assert not page.locator("#tab-live-btn").is_visible()
        served.update(weekend=True, version="on")
        _refresh(page, 61_000)
        assert page.locator("#tab-live-btn").is_visible()
        assert page.evaluate(active_tab) == {"tab": "charts", "inside": True}
        served["version"] = "on-2"
        _refresh(page, 61_000)
        assert page.evaluate(scroll_left) == 0
        assert errors == [], f"Unexpected errors: {errors}"
        browser.close()
