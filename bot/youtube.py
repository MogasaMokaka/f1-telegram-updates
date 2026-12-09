"""Official Formula 1 YouTube RSS feed fetcher and Highlights filter."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import html
import xml.etree.ElementTree as ET

import requests

F1_YOUTUBE_CHANNEL_ID = "UCB_qr75-ydFVKSF9Dmo6izg"
F1_YOUTUBE_RSS_URL = f"https://www.youtube.com/feeds/videos.xml?channel_id={F1_YOUTUBE_CHANNEL_ID}"
DEFAULT_TIMEOUT = 15

_ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
}

_EXCLUDED_SERIES = ("f2 ", "formula 2", "f3 ", "formula 3", "f1 academy", "porsche")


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
    client = session or requests
    try:
        resp = client.get(
            F1_YOUTUBE_RSS_URL,
            timeout=timeout,
            headers={"User-Agent": "f1-telegram-updates/1.0"},
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise YouTubeError(f"Failed to fetch Formula 1 YouTube RSS: {exc}") from exc

    return parse_youtube_rss(resp.text)


def is_f1_highlight_video(video: YouTubeVideo) -> bool:
    """Return True if the video is an F1 Highlights video (excluding F2/F3/F1 Academy)."""
    low = video.title.lower()
    if "highlights" not in low:
        return False
    if any(series in low for series in _EXCLUDED_SERIES):
        return False
    return True


def is_race_highlight_video(video: YouTubeVideo) -> bool:
    """Return True for main GP Race Highlights (LOUD outside quiet hours)."""
    low = video.title.lower()
    return "race highlights" in low and "sprint" not in low


def format_highlight_html(video: YouTubeVideo) -> str:
    """Format a YouTube highlight post with link preview enabled so the thumbnail shows."""
    safe_title = html.escape(video.title, quote=False)
    safe_url = html.escape(video.url, quote=False)
    return f"🎥 <b>{safe_title}</b>\n{safe_url}"
