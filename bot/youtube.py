"""Official Formula 1 YouTube RSS feed fetcher and F1 session highlights filter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import html
import re
import xml.etree.ElementTree as ET

import requests

F1_YOUTUBE_CHANNEL_ID = "UCB_qr75-ydFVKSF9Dmo6izg"
F1_YOUTUBE_RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={F1_YOUTUBE_CHANNEL_ID}"
DEFAULT_TIMEOUT = 10
MAX_YOUTUBE_POSTS_PER_RUN = 4

_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}

_YOUTUBE_SESSION = requests.Session()
_YOUTUBE_SESSION.headers.update({"User-Agent": "f1-telegram-updates/1.0"})

_EXCLUDED_SERIES_RE = re.compile(
    r"\b(?:f2|formula\s*2|f3|formula\s*3|f1\s*academy|f1\s*sim\s*racing|sim\s*racing|"
    r"esports|porsche\s*supercup|porsche|w\s*series|formula\s*e|f4|formula\s*4)\b",
    re.IGNORECASE,
)

# Match ONLY the 4 F1 competitive sessions + "Highlights"
_SPRINT_QUALI_RE = re.compile(r"\bsprint\s+(?:qualifying|shootout)\b", re.IGNORECASE)
_SPRINT_RE = re.compile(r"\bsprint\b", re.IGNORECASE)
_QUALI_RE = re.compile(r"\bqualifying\b", re.IGNORECASE)
_RACE_RE = re.compile(r"\brace\b", re.IGNORECASE)
_HIGHLIGHTS_RE = re.compile(r"\bhighlights\b", re.IGNORECASE)
_NON_SESSION_RE = re.compile(
    r"\b(?:practice|fp1|fp2|fp3|testing|podcast|radio\s+rewind|onboard|shorts?)\b",
    re.IGNORECASE,
)


class YouTubeError(RuntimeError):
    """Raised when fetching or parsing the Formula 1 YouTube RSS feed fails."""


@dataclass(frozen=True)
class YouTubeVideo:
    """One video entry from the official Formula 1 YouTube RSS feed."""

    video_id: str
    title: str
    url: str
    published_utc: datetime | None


def parse_youtube_rss(xml_text: str) -> list[YouTubeVideo]:
    """Parse Atom XML from YouTube RSS into a list of YouTubeVideo entries."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise YouTubeError(f"Invalid YouTube RSS XML: {exc}") from exc

    videos: list[YouTubeVideo] = []
    for entry in root.findall("atom:entry", _ATOM_NS):
        vid = (entry.findtext("yt:videoId", default="", namespaces=_ATOM_NS) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=_ATOM_NS) or "").strip()
        pub_raw = (entry.findtext("atom:published", default="", namespaces=_ATOM_NS) or "").strip()
        link_el = entry.find("atom:link", _ATOM_NS)
        href = str(link_el.get("href") or "").strip() if link_el is not None else ""
        if not href and vid:
            href = f"https://www.youtube.com/watch?v={vid}"

        pub_dt: datetime | None = None
        if pub_raw:
            try:
                pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00")).astimezone(timezone.utc)
            except ValueError:
                pub_dt = None

        if vid and title:
            videos.append(YouTubeVideo(video_id=vid, title=title, url=href, published_utc=pub_dt))
    return videos


def fetch_f1_youtube_videos(
    *,
    timeout: int = DEFAULT_TIMEOUT,
    session: requests.Session | None = None,
) -> list[YouTubeVideo]:
    """Fetch the latest videos from the official Formula 1 YouTube RSS feed."""
    client = session or _YOUTUBE_SESSION
    try:
        resp = client.get(F1_YOUTUBE_RSS_URL, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise YouTubeError(f"Failed to fetch Formula 1 YouTube RSS: {exc}") from exc

    return parse_youtube_rss(resp.text)


def classify_f1_highlight_session(video: YouTubeVideo) -> str | None:
    """Classify an F1 session highlight video into one of 4 types, or None to skip.

    Returns one of: 'race', 'qualifying', 'sprint', 'sprint_qualifying', or None.
    """
    title = video.title or ""
    if "/shorts/" in (video.url or "").lower():
        return None
    if not _HIGHLIGHTS_RE.search(title):
        return None
    if _EXCLUDED_SERIES_RE.search(title):
        return None
    if _NON_SESSION_RE.search(title):
        return None

    if _SPRINT_QUALI_RE.search(title):
        return "sprint_qualifying"
    if _SPRINT_RE.search(title):
        return "sprint"
    if _QUALI_RE.search(title):
        return "qualifying"
    if _RACE_RE.search(title):
        return "race"
    return None


def is_f1_highlight_video(video: YouTubeVideo) -> bool:
    """Return True ONLY for F1 Race, Qualifying, Sprint, or Sprint Qualifying highlights."""
    return classify_f1_highlight_session(video) is not None


def is_race_highlight_video(video: YouTubeVideo) -> bool:
    """Return True for main GP Race Highlights."""
    return classify_f1_highlight_session(video) == "race"


def is_loud_youtube_video(video: YouTubeVideo) -> bool:
    """LOUD: F1 Race and Qualifying highlights (outside quiet hours). SILENT: Sprint & Sprint Qualifying."""
    kind = classify_f1_highlight_session(video)
    return kind in ("race", "qualifying")


def format_highlight_html(video: YouTubeVideo) -> str:
    """Format an F1 highlight YouTube post with link preview enabled."""
    safe_title = html.escape(video.title, quote=False)
    safe_url = html.escape(video.url, quote=False)
    return f"🎥 <b>{safe_title}</b>\n{safe_url}"
