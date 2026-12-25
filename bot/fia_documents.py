"""FIA Formula One official documents scraper, threading, loudness, and Rich PDF summarizer."""

from __future__ import annotations

import contextlib
import hashlib
import html
import io
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from bs4 import BeautifulSoup, Tag
from pypdf import PdfReader

from bot.formatter_base import _short_team_name
from bot.names import normalize_driver_name

FIA_BASE_URL = "https://www.fia.com"
FIA_CHAMPIONSHIP_DOCS_URL = "https://www.fia.com/documents/championship"
FIA_F1_FALLBACK_PATH = "/documents/championship/championships/fia-formula-one-world-championship-14"
SCRAPE_TIMEOUT_SECONDS = 10
PDF_DOWNLOAD_TIMEOUT_SECONDS = 30
MAX_CAPTION_LENGTH = 1024
UNAVAILABLE_SUMMARY = "Summary unavailable, see the document above."

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) f1-telegram-updates/1.0"
_FIA_SESSION = requests.Session()
_FIA_SESSION.headers.update({"User-Agent": USER_AGENT})

_DOC_NUM_RE = re.compile(r"^Doc(?:ument)?\s+(\d+)\s*[-–:]\s*(.+)$", re.IGNORECASE)
_CAR_MENTION_RE = re.compile(r"\bCar\s+(\d{1,3})\b(?!\s*\()", re.IGNORECASE)
_DOC_REF_RE = re.compile(r"\bDoc(?:ument)?\s+(\d+)\b", re.IGNORECASE)
_ARTICLE_RE = re.compile(r"\bArticle\s+[A-Z]?\d+(?:\.\d+[a-z]?|\.[a-z])*\b", re.IGNORECASE)
_URL_YEAR_RE = re.compile(r"(?:^|[/_\-\s])(20\d{2})(?=[_\-/\s.]|$)")
_URL_DOC_GP_RE = re.compile(
    r"doc(?:ument)?[_\-]+(\d+)[_\-]+(20\d{2})[_\-]+([a-z0-9_\-]+?)[_\-]+grand[_\-]+prix",
    re.IGNORECASE,
)
_GENERIC_SOLO_SUBJECTS = (
    "leaving the track multiple times",
    "pit lane speeding",
    "track limits",
)
_TZ_OFFSETS: dict[str, tuple[str, int]] = {
    "central european summer time": ("CEST", 2),
    "central european time": ("CET", 1),
    "cest": ("CEST", 2),
    "cet": ("CET", 1),
    "utc": ("UTC", 0),
    "gmt": ("GMT", 0),
    "bst": ("BST", 1),
    "british summer time": ("BST", 1),
    "gst": ("GST", 4),
    "gulf standard time": ("GST", 4),
    "ast": ("AST", 3),
    "eat": ("EAT", 3),
    "east africa time": ("EAT", 3),
    "china standard time": ("CST", 8),
    "local time": ("Local", 0),
}
_EAT_OFFSET = timezone(timedelta(hours=3))
_GP_TIMEZONES: dict[str, tuple[str, int]] = {
    "abu-dhabi": ("Asia/Dubai", 4),
    "bahrain": ("Asia/Bahrain", 3),
    "saudi-arabian": ("Asia/Riyadh", 3),
    "saudi-arabia": ("Asia/Riyadh", 3),
    "australian": ("Australia/Melbourne", 11),
    "australia": ("Australia/Melbourne", 11),
    "japanese": ("Asia/Tokyo", 9),
    "japan": ("Asia/Tokyo", 9),
    "chinese": ("Asia/Shanghai", 8),
    "china": ("Asia/Shanghai", 8),
    "miami": ("America/New_York", -4),
    "emilia-romagna": ("Europe/Rome", 2),
    "monaco": ("Europe/Monaco", 2),
    "spanish": ("Europe/Madrid", 2),
    "spain": ("Europe/Madrid", 2),
    "madrid": ("Europe/Madrid", 2),
    "canadian": ("America/Toronto", -4),
    "canada": ("America/Toronto", -4),
    "austrian": ("Europe/Vienna", 2),
    "austria": ("Europe/Vienna", 2),
    "british": ("Europe/London", 1),
    "portuguese": ("Europe/Lisbon", 1),
    "belgian": ("Europe/Brussels", 2),
    "belgium": ("Europe/Brussels", 2),
    "hungarian": ("Europe/Budapest", 2),
    "hungary": ("Europe/Budapest", 2),
    "dutch": ("Europe/Amsterdam", 2),
    "netherlands": ("Europe/Amsterdam", 2),
    "italian": ("Europe/Rome", 2),
    "italy": ("Europe/Rome", 2),
    "azerbaijan": ("Asia/Baku", 4),
    "singapore": ("Asia/Singapore", 8),
    "united-states": ("America/Chicago", -5),
    "mexico-city": ("America/Mexico_City", -6),
    "mexican": ("America/Mexico_City", -6),
    "mexico": ("America/Mexico_City", -6),
    "sao-paulo": ("America/Sao_Paulo", -3),
    "brazilian": ("America/Sao_Paulo", -3),
    "brazil": ("America/Sao_Paulo", -3),
    "las-vegas": ("America/Los_Angeles", -8),
    "qatar": ("Asia/Qatar", 3),
}
_CLASSIFICATION_ROW_RE = re.compile(
    r"^(\d{1,2})\s+(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+)+)(?:\s*\*)?$"
)
_GRID_ROW_RE = _CLASSIFICATION_ROW_RE
_DELETED_LAP_RE = re.compile(
    r"(?:^|\b)(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+)+)\s+"
    r"(?:.*?\b(\d{1,2})\b.*?)?(?:Turn\s*(\d{1,2})|T(\d{1,2}))?.*?\b(\d:\d{2}\.\d{3})\b",
    re.IGNORECASE,
)


class FIADocumentsError(RuntimeError):
    """Raised when scraping or downloading FIA documents fails."""


@dataclass(frozen=True)
class FIADocument:
    """Metadata for a single official FIA Formula One document."""

    title: str
    grand_prix: str
    doc_number: str | None
    published: str
    pdf_url: str


def _esc(value: str) -> str:
    return html.escape(str(value), quote=False)


def _render_rich_kv_table(rows: list[tuple[str, str]]) -> str:
    parts = ["<table bordered striped>"]
    for k, v in rows:
        parts.append(f"<tr><th>{_esc(k)}</th><td>{_esc(v)}</td></tr>")
    parts.append("</table>")
    return "\n".join(parts)


def _render_rich_grid_table(headers: list[str], rows: list[list[str]]) -> str:
    parts = ["<table bordered striped>"]
    parts.append("<tr>" + "".join(f"<th>{_esc(h)}</th>" for h in headers) + "</tr>")
    for row in rows:
        parts.append("<tr>" + "".join(f"<td>{_esc(cell)}</td>" for cell in row) + "</tr>")
    parts.append("</table>")
    return "\n".join(parts)


def enrich_car_numbers(text: str, car_map: dict[str, str] | None) -> str:
    """Replace 'Car 27' with 'Car 27 (Nico Hülkenberg)' using Jolpica's permanentNumber map."""
    if not car_map or not text:
        return text

    def _repl(m: re.Match[str]) -> str:
        num = m.group(1)
        raw_drv = car_map.get(num)
        drv = normalize_driver_name(raw_drv) if raw_drv else ""
        return f"Car {num} ({drv})" if drv else m.group(0)

    return _CAR_MENTION_RE.sub(_repl, text)


def extract_cars_from_text(text: str) -> list[str]:
    """Return sorted unique car numbers mentioned as 'Car N'."""
    return sorted(set(re.findall(r"\bCar\s+(\d{1,3})\b", text or "", flags=re.IGNORECASE)))


def _summons_thread_keys(grand_prix: str, cars: list[str]) -> list[str]:
    gp_key = grand_prix.lower().replace(" grand prix", "").strip()
    keys: list[str] = []
    if len(cars) >= 2:
        keys.append(f"{gp_key}|cars:{','.join(cars)}")
    for c in cars:
        keys.append(f"{gp_key}|car:{c}")
    return keys


def find_summons_thread_id(doc: FIADocument, summons_threads: dict[str, int]) -> int | None:
    """Return an earlier summons message_id if this decision matches the same car(s)."""
    t = doc.title.lower()
    if "summons" in t or "deleted lap" in t:
        return None
    if not any(kw in t for kw in ("decision", "infringement", "penalty", "penalties")):
        return None
    cars = extract_cars_from_text(doc.title)
    if not cars:
        return None
    for key in _summons_thread_keys(doc.grand_prix, cars):
        if key in summons_threads:
            return summons_threads[key]
    return None


def record_summons_thread(
    doc: FIADocument, message_id: int, summons_threads: dict[str, int]
) -> None:
    """Store a summons post's message_id keyed by GP + car number(s) for threading."""
    if "summons" not in doc.title.lower():
        return
    cars = extract_cars_from_text(doc.title)
    for key in _summons_thread_keys(doc.grand_prix, cars):
        summons_threads[key] = message_id


def is_deleted_lap_times_doc(doc: FIADocument) -> bool:
    """Return True if the document is a Deleted Lap Times list (never posted standalone)."""
    return "deleted lap" in doc.title.lower()


def match_deleted_lap_session_key(doc: FIADocument) -> str | None:
    """Map a Deleted Lap Times document title to its calendar session key."""
    t = doc.title.lower()
    if "practice 1" in t or "fp1" in t:
        return "fp1"
    if "practice 2" in t or "fp2" in t:
        return "fp2"
    if "practice 3" in t or "fp3" in t:
        return "fp3"
    if "sprint qualifying" in t or "sprint shootout" in t:
        return "sprintQualifying"
    if "sprint" in t:
        return "sprint"
    if "qualifying" in t:
        return "qualifying"
    if "race" in t:
        return "gp"
    return None


def extract_deleted_lap_rows(
    pdf_bytes: bytes,
    car_map: dict[str, str] | None = None,
) -> list[list[str]]:
    """Extract [Car, Driver, Lap, Turn, Time Deleted] rows from a Deleted Lap Times PDF."""
    try:
        text = extract_pdf_text(pdf_bytes)
    except Exception:
        return []
    rows: list[list[str]] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        m = re.search(
            r"\b(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\- ]{2,28}?)\s+.*?\b(\d:\d{2}\.\d{3})\b",
            line,
        )
        if m:
            car_no = m.group(1)
            drv = normalize_driver_name((car_map or {}).get(car_no) or m.group(2).strip())
            lap_m = re.search(r"\bLap\s+(\d{1,2})\b", line, flags=re.IGNORECASE)
            turn_m = re.search(r"\b(?:Turn|T)\s*(\d{1,2})\b", line, flags=re.IGNORECASE)
            lap_s = lap_m.group(1) if lap_m else "—"
            turn_s = f"T{turn_m.group(1)}" if turn_m else "—"
            rows.append([f"#{car_no}", drv, lap_s, turn_s, m.group(3)])
            if len(rows) >= 15:
                break
    return rows


def slugify_grand_prix(grand_prix: str) -> str:
    """Return a stable lowercase slug for a Grand Prix name (e.g. 'abu-dhabi')."""
    s = (grand_prix or "").strip().lower()
    s = re.sub(r"^20\d{2}\s+", "", s)
    s = re.sub(r"\b(?:grand\s+prix|gp)\b", "", s)
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s or "f1"


def infer_fia_doc_season(doc: FIADocument) -> str | None:
    """Infer the 4-digit championship season from a FIA document's URL, GP, title, or date."""
    for text in (doc.pdf_url, doc.grand_prix, doc.title):
        if not text:
            continue
        m = _URL_YEAR_RE.search(text)
        if m:
            return m.group(1)
    if doc.published:
        m_pub = re.search(r"\b\d{2}\.\d{2}\.(\d{2})\b", doc.published)
        if m_pub:
            return f"20{m_pub.group(1)}"
    return None


def infer_fia_docs_season(docs: list[FIADocument]) -> str | None:
    """Return the first inferable season across a list of FIA documents."""
    for d in docs:
        yr = infer_fia_doc_season(d)
        if yr:
            return yr
    return None


def normalize_fia_pdf_url(pdf_url: str) -> str:
    """Normalize an FIA PDF URL: lowercase, strip trailing '_' and version suffixes before .pdf."""
    raw = (pdf_url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "https").lower()
    netloc = parsed.netloc.lower()
    path = parsed.path.lower()
    if path.endswith(".pdf"):
        has_leading_slash = path.startswith("/")
        dir_part, sep, fname = path.rpartition("/")
        stem = fname[:-4]
        # Repeatedly strip trailing underscores/hyphens and version suffixes (_v2, -rev1, etc.)
        prev = None
        while prev != stem:
            prev = stem
            stem = re.sub(r"(?:[_\-]+(?:v\d+|rev\d+|final|updated|corrected))+$", "", stem)
            stem = stem.rstrip("_- ")
        if sep:
            path = f"{dir_part}/{stem}.pdf"
        else:
            path = f"/{stem}.pdf" if has_leading_slash else f"{stem}.pdf"
    return f"{scheme}://{netloc}{path}" if netloc else path


def fia_doc_identity_key(doc: FIADocument) -> str:
    """Canonical identity key: (season, grand prix slug, doc_number), else normalized URL."""
    doc_num = (doc.doc_number or "").strip()
    if doc_num:
        season = infer_fia_doc_season(doc) or "unknown"
        gp_slug = slugify_grand_prix(doc.grand_prix)
        return f"{season}|{gp_slug}|doc:{doc_num}"
    return f"url:{normalize_fia_pdf_url(doc.pdf_url)}"


def fia_url_identity_key(pdf_url: str) -> str:
    """Best-effort canonical identity key derived solely from a stored PDF URL (for migration)."""
    fname = urlparse(pdf_url or "").path.rsplit("/", 1)[-1]
    m = _URL_DOC_GP_RE.search(fname)
    if m:
        doc_num, season, gp_raw = m.group(1), m.group(2), m.group(3)
        gp_slug = slugify_grand_prix(gp_raw.replace("_", " "))
        return f"{season}|{gp_slug}|doc:{doc_num}"
    return f"url:{normalize_fia_pdf_url(pdf_url)}"


def fia_pdf_text_hash(pdf_text: str) -> str:
    """Return a short stable SHA-256 hash of normalized PDF text."""
    norm = " ".join((pdf_text or "").split())
    if not norm:
        return ""
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _extract_title_doc_refs(title: str) -> set[str]:
    """Extract referenced document numbers from a title, e.g. '(Document 62)' -> {'doc:62'}."""
    return {f"doc:{n}" for n in _DOC_REF_RE.findall(title or "")}


def _extract_title_party_and_subject(title: str) -> tuple[str, str]:
    """Split 'Summons - <Party> - <Subject>' into (party, subject) when structured with dashes."""
    parts = [p.strip() for p in re.split(r"\s*[-–]\s*", title or "", maxsplit=2) if p.strip()]
    if len(parts) >= 3:
        return parts[1], parts[2]
    if len(parts) == 2:
        return parts[1], ""
    return "", title or ""


def _normalized_incident_subject(title: str) -> str:
    """Return a normalized incident subject for reference grouping, or '' if generic/empty."""
    _, subj = _extract_title_party_and_subject(title)
    if not subj:
        return ""
    s = re.sub(r"\bby\s+car\s+\d{1,3}\b", "", subj, flags=re.IGNORECASE)
    s = re.sub(r"\bwith\s+car\s+\d{1,3}\b", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s).strip().lower()
    if len(s) < 10:
        return ""
    if any(g in s for g in _GENERIC_SOLO_SUBJECTS):
        return ""
    return s


def _doc_incident_meta(doc: FIADocument) -> tuple[str, str, set[str], set[str], str]:
    """Return (gp_key, kind, car_numbers_set, doc_refs_set, norm_subject) for incident grouping."""
    cars = set(extract_cars_from_text(doc.title))
    doc_refs = _extract_title_doc_refs(doc.title)
    norm_subj = _normalized_incident_subject(doc.title)
    t = doc.title.lower()
    kind = (
        "summons"
        if "summons" in t
        else (
            "decision"
            if any(k in t for k in ("decision", "infringement", "penalty", "penalties"))
            else "other"
        )
    )
    gp = doc.grand_prix.lower().replace(" grand prix", "").strip()
    return gp, kind, cars, doc_refs, norm_subj


def group_incident_fia_docs(docs: list[FIADocument]) -> list[list[FIADocument]]:
    """Group FIA docs in same GP/kind within 15 min when they share a car, doc ref, or subject."""

    def _pub_dt(d: FIADocument) -> datetime | None:
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})", d.published or "")
        if not m:
            return None
        return datetime(
            2000 + int(m.group(3)),
            int(m.group(2)),
            int(m.group(1)),
            int(m.group(4)),
            int(m.group(5)),
            tzinfo=UTC,
        )

    groups: list[list[FIADocument]] = []
    # Each group stores (gp, kind, cars, doc_refs, subjects, pub_dts)
    group_meta: list[tuple[str, str, set[str], set[str], set[str], list[datetime]]] = []

    for doc in docs:
        gp, kind, cars, doc_refs, norm_subj = _doc_incident_meta(doc)
        dt = _pub_dt(doc)
        placed = False
        if kind in ("summons", "decision") and (cars or doc_refs or norm_subj):
            for idx, (g_gp, g_kind, g_cars, g_refs, g_subjs, g_dts) in enumerate(group_meta):
                if g_gp != gp or g_kind != kind:
                    continue
                shared_car = bool(cars and (cars & g_cars))
                shared_ref = bool(doc_refs and (doc_refs & g_refs))
                # Only fall back to normalized subject matching when at least one side has no car
                # (e.g. FIA/team summons paired with a car summons) so distinct multi-car incidents
                # with similar titles (e.g. two separate impeding summonses) never merge.
                shared_subj = bool(norm_subj and norm_subj in g_subjs and (not cars or not g_cars))
                if not (shared_car or shared_ref or shared_subj):
                    continue
                within_window = (
                    dt is None
                    or not g_dts
                    or any(
                        abs((dt - existing_dt).total_seconds()) <= 15 * 60 for existing_dt in g_dts
                    )
                )
                if within_window:
                    groups[idx].append(doc)
                    g_cars.update(cars)
                    g_refs.update(doc_refs)
                    if norm_subj:
                        g_subjs.add(norm_subj)
                    if dt is not None:
                        g_dts.append(dt)
                    placed = True
                    break
        if not placed:
            groups.append([doc])
            group_meta.append(
                (
                    gp,
                    kind,
                    set(cars),
                    set(doc_refs),
                    {norm_subj} if norm_subj else set(),
                    [dt] if dt is not None else [],
                )
            )
    return groups


def _format_party_label(
    doc: FIADocument,
    fields: dict[str, str],
    summons_fields: dict[str, str],
    car_map: dict[str, str] | None,
    *,
    text: str = "",
) -> str:
    """Format a Party column label: 'Car 1 (Lando Norris)', 'FIA', or team/person name.

    A decision with numbered rulings about a Right of Review names its subject car
    (from the PDF text), never the '<Team> Right of Review (Document N)' title fragment.
    """
    if text and "right of review" in (doc.title or "").lower():
        s_rev = review_decision_summary(doc, text, car_map)
        if s_rev and s_rev.get("subject"):
            return str(s_rev["subject"])
    pdf_car_no = ""
    pdf_drv = ""
    if "no_driver" in fields:
        m = re.match(r"^(\d+)\s*[-–]\s*(.+)$", fields["no_driver"])
        if m:
            pdf_car_no, pdf_drv = m.group(1).strip(), m.group(2).strip()
        else:
            pdf_drv = fields["no_driver"].strip()

    title_party, _ = _extract_title_party_and_subject(doc.title)
    title_cars = extract_cars_from_text(title_party)
    if title_cars:
        car_no = title_cars[0]
        raw_drv = (car_map or {}).get(car_no) or (pdf_drv if pdf_car_no == car_no else "") or ""
        drv = normalize_driver_name(raw_drv) if raw_drv else ""
        return f"Car {car_no} ({drv})" if drv else f"Car {car_no}"

    if title_party.upper() == "FIA":
        summoned_person = summons_fields.get("summoned_person", "")
        return f"{summoned_person} (FIA)" if summoned_person else "FIA"
    if pdf_car_no:
        raw_drv = pdf_drv or (car_map or {}).get(pdf_car_no, "")
        drv = normalize_driver_name(raw_drv) if raw_drv else ""
        return f"Car {pdf_car_no} ({drv})" if drv else f"Car {pdf_car_no}"
    if title_party:
        return enrich_car_numbers(title_party, car_map)
    if summons_fields.get("recipient"):
        return summons_fields["recipient"]
    return "—"


# FIA entrant names carry sponsors ("McLaren Mastercard F1 Team"); map them to the short brand.
_FIA_TEAM_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("racing bulls", "Racing Bulls"),
    ("visa cash app", "Racing Bulls"),
    ("red bull", "Red Bull"),
    ("mclaren", "McLaren"),
    ("ferrari", "Ferrari"),
    ("mercedes", "Mercedes"),
    ("aston martin", "Aston Martin"),
    ("alpine", "Alpine"),
    ("williams", "Williams"),
    ("haas", "Haas"),
    ("audi", "Audi"),
    ("sauber", "Sauber"),
    ("cadillac", "Cadillac"),
)


def _fia_team_short(name: str) -> str:
    """'McLaren Mastercard F1 Team' -> 'McLaren'; unknown entrants via _short_team_name."""
    low = name.lower()
    for kw, short in _FIA_TEAM_KEYWORDS:
        if kw in low:
            return short
    return _short_team_name(name)


def _grouped_row_role(
    party: str,
    summons_fields: dict[str, str],
    *,
    is_summons_group: bool,
) -> str:
    """Role of one party in a grouped incident, used when every row shares the same summary."""
    if party == "FIA" or party.endswith("(FIA)"):
        return "FIA representative"
    is_car = party.startswith("Car ")
    if summons_fields.get("is_right_of_review"):
        petitioner = summons_fields.get("petitioner", "")
        team = summons_fields.get("team", "")
        if petitioner and (not team or _fia_team_short(team) == _fia_team_short(petitioner)):
            return f"Petitioner ({_fia_team_short(petitioner)})"
        if team:
            return f"Respondent ({_fia_team_short(team)})"
        return "Respondent"
    if is_summons_group:
        if is_car:
            return "Summoned driver"
        return "Summoned team" if summons_fields.get("team") else "Summoned party"
    return "Driver involved" if is_car else "Party involved"


def build_grouped_fia_reply(
    docs_and_pdfs: list[tuple[FIADocument, bytes]],
    *,
    car_map: dict[str, str] | None = None,
    context: dict[str, object] | None = None,
) -> tuple[str, str]:
    """Build ONE rich reply (and plain fallback) for a grouped incident (1 row per party)."""
    if len(docs_and_pdfs) == 1:
        doc, pdf_b = docs_and_pdfs[0]
        return build_fia_reply(doc, pdf_b, car_map=car_map, context=context)

    first_doc = docs_and_pdfs[0][0]
    is_summons_group = "summons" in first_doc.title.lower()
    kind = "Summons" if is_summons_group else "Stewards' Decisions"

    parties_for_header: list[str] = []
    row_data: list[tuple[str, str, str, str, str]] = []
    meaning_note: str | None = None
    shared_subject = ""

    for doc, pdf_b in docs_and_pdfs:
        try:
            text = extract_pdf_text(pdf_b)
        except Exception:
            text = ""
        fields = _extract_stewards_fields(text) if text else {}
        s_fields = (
            _extract_summons_fields(doc, text, car_map) if (text and is_summons_group) else {}
        )

        party = _format_party_label(doc, fields, s_fields, car_map, text=text)
        rulings_s = (
            review_decision_summary(
                doc,
                text,
                car_map,
                reviewed_decision=str((context or {}).get("reviewed_decision") or ""),
                constructors=(context or {}).get("constructors"),  # type: ignore[arg-type]
            )
            if text
            else None
        )
        if party and party != "—" and party not in parties_for_header:
            parties_for_header.append(party)

        if not shared_subject:
            _, subj = _extract_title_party_and_subject(doc.title)
            if subj:
                shared_subject = subj

        when_col = s_fields.get("hearing") or fields.get("session") or "—"
        summary_col = (
            (str(rulings_s["rulings"][-1][1]) if rulings_s else "")  # type: ignore[index]
            or fields.get("decision")
            or s_fields.get("reason")
            or s_fields.get("subject")
            or fields.get("fact")
            or enrich_car_numbers(doc.title, car_map)
        )
        doc_tag = f"Doc {doc.doc_number}" if doc.doc_number else "—"
        role = _grouped_row_role(party, s_fields, is_summons_group=is_summons_group)
        row_data.append((doc_tag, party, when_col, summary_col[:140], role))

        if not meaning_note and rulings_s and rulings_s.get("meaning"):
            meaning_note = str(rulings_s["meaning"])
        if not meaning_note:
            if is_summons_group:
                meaning_note = _what_it_means_from_summons(s_fields, car_map)
            elif fields.get("decision"):
                meaning_note = what_it_means_from_decision(fields["decision"])

    if shared_subject and any(
        "fia" in p.lower() or "right of review" in shared_subject.lower()
        for p in parties_for_header
    ):
        header = f"📄 {kind} — {shared_subject}"
    elif parties_for_header:
        header = f"📄 {kind} — {', '.join(parties_for_header)}"
    else:
        header = f"📄 {kind}"

    # When every row carries the same summary text (e.g. "Right of Review (Document 62)"),
    # that column only repeats the header: show each party's Role instead, and keep the
    # shared text once as a Subject line if the header doesn't already contain it.
    summaries = {r[3] for r in row_data}
    use_role = len(row_data) > 1 and len(summaries) == 1
    shared_summary = next(iter(summaries)) if use_role else ""
    last_hdr = "Role" if use_role else "Summary"
    table_rows = [[d, p, w, (role if use_role else summ)] for d, p, w, summ, role in row_data]
    plain_lines = [
        f"• {_esc(d)} — <b>{_esc(p)}</b>"
        + (f" ({_esc(w)})" if w != "—" else "")
        + f": {_esc(last)}"
        for d, p, w, last in table_rows
    ]
    subject_line = (
        shared_summary if use_role and shared_summary.strip().lower() not in header.lower() else ""
    )

    time_col_hdr = "Hearing" if is_summons_group else "Session"
    rich_parts = [f"<h1>{_esc(header)}</h1>"]
    if subject_line:
        rich_parts.append(f"<p><b>Subject:</b> {_esc(subject_line)}</p>")
    rich_parts.append(_render_rich_grid_table(["Doc", "Party", time_col_hdr, last_hdr], table_rows))
    if meaning_note:
        rich_parts.append(f"<p><b>What it means:</b> {_esc(meaning_note)}</p>")

    plain_out = [f"<b>{_esc(header)}</b>"]
    if subject_line:
        plain_out.append(f"<b>Subject:</b> {_esc(subject_line)}")
    plain_out.extend(plain_lines)
    if meaning_note:
        plain_out.append(f"<b>What it means:</b> {_esc(meaning_note)}")
    return "\n".join(rich_parts)[:30000], "\n".join(plain_out)[:4090]


def is_notable_fia_document(doc: FIADocument) -> bool:
    """Return True if an FIA document should be posted to the channel."""
    t = doc.title.lower()

    if any(kw in t for kw in ("decision", "infringement", "penalty", "penalties", "summons")):
        return True

    if "race director" in t and any(kw in t for kw in ("note", "notes", "event note")):
        return True

    if "classification" in t:
        has_status = any(s in t for s in ("final", "provisional"))
        has_session = any(s in t for s in ("race", "sprint", "qualifying"))
        if has_status and has_session:
            return True

    return False


def is_loud_fia_document(doc: FIADocument, pdf_text: str | None = None) -> bool:
    """Return True ONLY for FIA decisions with an actual sporting/financial penalty.

    SILENT: deleted lap times, race director notes, summons, reprimands, no further action.
    LOUD: decisions/infringements with a time/grid/drive-through/stop-go/DSQ/fine penalty.
    """
    t = doc.title.lower()
    if any(
        kw in t
        for kw in ("deleted lap", "race director", "summons", "reprimand", "no further action")
    ):
        return False

    if not any(kw in t for kw in ("decision", "infringement", "penalty", "penalties")):
        return False

    if pdf_text:
        fields = _extract_stewards_fields(pdf_text)
        decision = fields.get("decision", "").lower()
        if decision:
            if "no further action" in decision or "reprimand" in decision:
                return False
            return any(
                kw in decision
                for kw in (
                    "penalty",
                    "disqualif",
                    "fine",
                    "fined",
                    "drive-through",
                    "drive through",
                    "stop",
                    "drop of",
                    "grid",
                )
            )

    return True


def what_it_means_from_decision(decision_text: str) -> str | None:
    """Pure rule-based plain-English explanation of a Stewards' Decision (no AI)."""
    if not decision_text:
        return None
    d = " ".join(decision_text.split())
    low = d.lower()

    if "no further action" in low:
        return "No penalty issued."

    # Time penalty
    m_time = re.search(r"(\d+)\s*[- ]?second(?:s)?\s+time\s+penalty", low)
    if m_time:
        secs = m_time.group(1)
        return f"{secs} seconds added to their race time."

    # Grid penalty
    m_grid = re.search(
        r"drop\s+of\s+(\d+)\s+grid\s+position|(\d+)\s*[- ]?place\s+grid\s+penalty", low
    )
    if m_grid:
        places = m_grid.group(1) or m_grid.group(2)
        session = "the Sprint" if "sprint" in low else "the next Race"
        return f"Starts {places} places lower in {session}."

    # Stop-and-go
    if "stop and go" in low or "stop-and-go" in low or re.search(r"\d+\s*second\s+stop", low):
        return "Must serve a stop-and-go penalty in the pit lane."

    # Drive-through
    if "drive-through" in low or "drive through" in low:
        return "Must drive through the pit lane without stopping."

    # Reprimand
    if "reprimand" in low:
        return "Official warning, no sporting penalty."

    # Fine
    m_fine = re.search(r"(?:fine\s+of|fined)\s+(€?\s*[\d,]+(?:\s*euros?)?)", d, flags=re.IGNORECASE)
    if m_fine:
        amt = m_fine.group(1).strip()
        return f"Financial fine ({amt}), no sporting penalty."

    return None


# --- Decisions with several numbered rulings (Right of Review, protests, appeals) -------------
# "Decision 1: ...", "Decision 2: ..." each start a ruling; the LAST one is the end result.
_RULING_HEAD_RE = re.compile(r"(?m)^\s*Decision\s+(\d+)\s*:\s*")
_NEGATIVE_RE = re.compile(
    r"\b(?:not\s+admissible|inadmissible|rejected|dismissed|refused|denied|not\s+upheld|"
    r"not\s+accepted|does\s+not\s+meet|do\s+not\s+meet|fails?\s+to|no\s+further\s+action|"
    r"withdrawn|not\s+granted|is\s+not\s+a\s+significant)\b",
    re.IGNORECASE,
)
_POSITIVE_RE = re.compile(
    r"\b(?:admissible|upheld|accepted|granted|meets\s+the\s+standard|is\s+successful)\b",
    re.IGNORECASE,
)


def ruling_outcome(text: str) -> str | None:
    """'no' if a ruling says no (rejected / not admissible / dismissed / NFA), 'yes' if it says yes.

    Negatives are checked first, so 'not admissible' can never read as 'admissible'.
    """
    t = " ".join((text or "").split())
    if _NEGATIVE_RE.search(t):
        return "no"
    if _POSITIVE_RE.search(t):
        return "yes"
    return None


def _first_sentence(text: str) -> str:
    t = " ".join(text.split())
    m = re.match(r"(.+?[.!?])(\s|$)", t)
    return (m.group(1) if m else t).strip()


def extract_rulings(text: str) -> list[dict[str, str]]:
    """Every numbered ruling: number, statement, surrounding reasons and appealability."""
    body = _strip_stewards_signatures(_strip_cover_page(text or ""))
    heads = list(_RULING_HEAD_RE.finditer(body))
    out: list[dict[str, str]] = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(body)
        # The statement runs to the first blank line or the next "Reason:" / numbered paragraph.
        rest = body[m.end() : end]
        stmt = re.split(r"(?m)\n\s*\n|^\s*Reasons?\s*:|^\s*\d{1,2}\.\s", rest, maxsplit=1)[0]
        # The reasons can come before a ruling (merits) or after it (admissibility), so each
        # ruling sees the text from the previous ruling's heading to the next one's.
        start = heads[i - 1].start() if i > 0 else 0
        section = " ".join(body[start:end].split())
        appeal = ""
        num = m.group(1)
        m_ap = re.search(
            rf"\bDecision\s+{num}\b[^.]*?\b(?:is\s+)?(?:not\s+appealable|not\s+subject\s+to\s+appeal)",
            section,
            re.IGNORECASE,
        )
        if m_ap:
            window = section[max(0, m_ap.start() - 160) : m_ap.end()]
            arts = re.findall(r"Article\s+(\d+(?:\.\d+)*)", window)
            appeal = f"Not appealable{f' (Art {arts[-1]})' if arts else ''}"
        elif re.search(
            rf"\bDecision\s+{num}\b[^.]*\b(?:subject\s+to\s+appeal|may\s+be\s+appealed|is\s+appealable)",
            section,
            re.IGNORECASE,
        ):
            appeal = "Can be appealed"
        out.append(
            {
                "number": num,
                "statement": " ".join(stmt.split()).strip(),
                "section": section,
                "appeal": appeal,
            }
        )
    return out


def _petitioner_from_text(text: str, title: str) -> str:
    m = re.search(r"petition\s+from\s+([^,(\n]+)", text, re.IGNORECASE)
    if m:
        return _fia_team_short(m.group(1).strip())
    party, _ = _extract_title_party_and_subject(title)
    m2 = re.match(r"(.+?)\s+Right of Review", party, re.IGNORECASE)
    return _fia_team_short(m2.group(1)) if m2 else ""


def _opposing_team_from_text(text: str, petitioner: str) -> str:
    """The team that argued against the petition, e.g. Oracle Red Bull Racing ("RBR")."""
    flat = " ".join(text.split())
    for m in re.finditer(
        r"([A-Z][A-Za-z0-9&\- ]{2,60}?)\s*\(\W{0,3}([A-Z][A-Za-z]{1,10})\W{0,3}\)", flat
    ):
        name, abbr = m.group(1), m.group(2)
        team = _fia_team_short(name)
        if not team or team == petitioner or team == _fia_team_short(abbr) == petitioner:
            continue
        if re.search(rf"\b{re.escape(abbr)}\s+(?:argued|submitted|stated|contended)\b", flat):
            return team
    return ""


def _criteria_phrase(section: str, title: str) -> str:
    """Plain words for a Right of Review merits ruling, from the stewards' own 'In summary'."""
    low = section.lower()
    m_sum = re.search(r"in summary(.+)", section, re.IGNORECASE)
    summ = (m_sum.group(1) if m_sum else section).lower()
    element = "the 360° onboard footage" if "360-degree" in low else "the new evidence"
    good = [
        w for w in ("new", "relevant") if re.search(rf"\b{w}\b", summ) and f"not {w}" not in summ
    ]
    bad: list[str] = []
    if re.search(r"\bnot\s+(?:a\s+)?significant\b", summ) or "not significant" in low:
        bad.append("not significant")
    was_available = re.search(r"\bwas\s+available\b", summ) or re.search(
        r"\bwas\s+available\b", low
    )
    parts = []
    if good and bad:
        parts.append(f"{element} is {' and '.join(good)} but {' and '.join(bad)}")
    elif bad:
        parts.append(f"{element} is {' and '.join(bad)}")
    if was_available:
        parts.append("it was available before the original decision")
    text = ", and ".join(parts)
    if "all four criteria" in low:
        text += ("; " if text else "") + "all four criteria must be met"
    return text


def _admissibility_phrase(section: str) -> str:
    low = section.lower()
    bits = []
    if "sporting fairness" in low:
        bits.append("only for sporting fairness")
    if "time zone" in low and "14.4.2" in low:
        bits.append("Art 14.4.2 time-zone wording unclear")
    if "precedent" in low:
        bits.append("no precedent")
    return ", ".join(bits)


def _ruling_plain(r: dict[str, str], *, is_review: bool, reviewed_ref: str) -> str:
    stmt, section = r["statement"], r["section"]
    outcome = ruling_outcome(stmt)
    if "admissib" in stmt.lower():
        head = "Petition admissible" if outcome == "yes" else "Petition not admissible"
        why = _admissibility_phrase(section) if outcome == "yes" else ""
        text = f"{head} ({why})" if why else head
    elif is_review and outcome == "no":
        why = _criteria_phrase(section, "")
        text = "Petition rejected on the merits" + (f": {why}" if why else "")
        if reviewed_ref:
            text += f". {reviewed_ref} stands"
    elif is_review and outcome == "yes":
        text = "Petition accepted: the stewards will review the original decision"
    else:
        text = _first_sentence(stmt)
    if r["appeal"]:
        text += f". {r['appeal']}"
    return text.rstrip(".") + "."


def _penalty_short(decision: str) -> str:
    low = decision.lower()
    m = re.search(r"(\d+)\s*[- ]?second", low)
    if m:
        return f"{m.group(1)}s penalty"
    m = re.search(r"(\d+)\s*[- ]?place\s+grid", low) or re.search(r"drop\s+of\s+(\d+)\s+grid", low)
    if m:
        return f"{m.group(1)}-place grid penalty"
    if "reprimand" in low:
        return "reprimand"
    if "drive" in low and "through" in low:
        return "drive-through penalty"
    return "penalty"


def review_decision_summary(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
    *,
    reviewed_decision: str = "",
    constructors: list[dict[str, object]] | None = None,
) -> dict[str, object] | None:
    """Parse a decision with numbered rulings. None if the document has no 'Decision N:' rulings.

    reviewed_decision: the Decision line of the document under review (e.g. Doc 62's
    '5 second time penalty.'). constructors: that season's constructors' standings
    (position, name) for the stakes line. Both optional.
    """
    rulings = extract_rulings(text)
    if not rulings:
        return None
    title = doc.title or ""
    is_review = "right of review" in title.lower() or "petition" in (text or "").lower()
    refs = sorted(_extract_title_doc_refs(title))
    reviewed_ref = f"Document {refs[0].split(':')[1]}" if refs else ""

    body = _strip_cover_page(text or "")
    cars = extract_cars_from_text(body)
    subject = ""
    driver = ""
    if cars:
        raw_driver = (car_map or {}).get(cars[0], "")
        driver = normalize_driver_name(raw_driver) if raw_driver else ""
        subject = f"Car {cars[0]} ({driver})" if driver else f"Car {cars[0]}"
    petitioner = _petitioner_from_text(body, title) if is_review else ""
    opponent = _opposing_team_from_text(body, petitioner) if is_review else ""

    rows = [
        (f"Ruling {r['number']}", _ruling_plain(r, is_review=is_review, reviewed_ref=reviewed_ref))
        for r in rulings
    ]
    final = ruling_outcome(rulings[-1]["statement"])

    meaning = ""
    if is_review and final == "no":
        bits = []
        if driver and reviewed_decision:
            surname = driver.split()[-1]
            bits.append(f"{surname}'s {_penalty_short(reviewed_decision)} stands")
        elif reviewed_ref:
            bits.append(f"{reviewed_ref} stands")
        if opponent and petitioner and constructors:
            pos = {
                _fia_team_short(str(c.get("name") or "")): int(str(c.get("position") or 0))
                for c in constructors
            }
            p_opp, p_pet = pos.get(opponent), pos.get(petitioner)
            if p_opp and p_pet and p_opp + 1 == p_pet:
                bits.append(f"{opponent} keeps P{p_opp} in the constructors'")
        meaning = "Petition rejected" + (f" - {', '.join(bits)}" if bits else "")
    elif is_review and final == "yes":
        meaning = "Petition accepted - the original decision will be looked at again"
    elif final == "no":
        meaning = "Request rejected - nothing changes"
    return {
        "rulings": rows,
        "final": final or "",
        "subject": subject,
        "driver": driver,
        "petitioner": petitioner,
        "opponent": opponent,
        "meaning": meaning,
        "is_review": is_review,
        "reviewed_ref": reviewed_ref,
    }


def reviewed_doc_number(doc: FIADocument) -> str | None:
    """Reviewed document number of a Right of Review decision, e.g. "(Document 62)" -> "62"."""
    if "right of review" not in (doc.title or "").lower():
        return None
    refs = sorted(_extract_title_doc_refs(doc.title))
    return refs[0].split(":", 1)[1] if refs else None


def build_review_context(
    reviewed_text: str | None, constructors: list[dict[str, object]] | None
) -> dict[str, object]:
    """Context for review_decision_summary: the reviewed document's Decision + standings."""
    ctx: dict[str, object] = {}
    if reviewed_text:
        dec = _extract_stewards_fields(reviewed_text).get("decision", "")
        if dec:
            ctx["reviewed_decision"] = dec
    if constructors:
        ctx["constructors"] = constructors
    return ctx


def _build_rulings_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
    context: dict[str, object] | None = None,
) -> tuple[str, str] | None:
    ctx = context or {}
    s = review_decision_summary(
        doc,
        text,
        car_map,
        reviewed_decision=str(ctx.get("reviewed_decision") or ""),
        constructors=ctx.get("constructors") if isinstance(ctx.get("constructors"), list) else None,  # type: ignore[arg-type]
    )
    if not s:
        return None
    verdict = {"no": "Rejected", "yes": "Accepted"}.get(str(s["final"]), "")
    title = enrich_car_numbers(doc.title, car_map)
    header = f"📄 {title}" + (f" — {verdict}" if verdict else "")
    kv: list[tuple[str, str]] = []
    if s["subject"]:
        kv.append(("Subject", str(s["subject"])))
    if s["petitioner"]:
        kv.append(("Petitioner", str(s["petitioner"])))
    if s["opponent"]:
        kv.append(("Opposing party", str(s["opponent"])))
    kv.extend(s["rulings"])  # type: ignore[arg-type]
    meaning = str(s["meaning"])
    rich = [f"<h1>{_esc(header)}</h1>", _render_rich_kv_table(kv)]
    plain = [f"<b>{_esc(header)}</b>"] + [f"<b>{_esc(k)}:</b> {_esc(v)}" for k, v in kv]
    if meaning:
        rich.append(f"<p><b>What it means:</b> {_esc(meaning)}</p>")
        plain.append(f"<b>What it means:</b> {_esc(meaning)}")
    return "\n".join(rich), "\n".join(plain)


def find_starting_grid_doc(
    docs: list[FIADocument],
    grand_prix: str,
    *,
    is_sprint: bool = False,
) -> FIADocument | None:
    """Find the Final (preferred) or Provisional Starting Grid FIA document for a GP/session."""
    gp_low = grand_prix.lower().replace(" grand prix", "").strip()
    candidates: list[tuple[int, FIADocument]] = []
    for doc in docs:
        t = doc.title.lower()
        if "starting grid" not in t:
            continue
        if gp_low and gp_low not in doc.grand_prix.lower():
            continue
        doc_is_sprint = "sprint" in t
        if doc_is_sprint != is_sprint:
            continue
        priority = 2 if "final" in t else (1 if "provisional" in t else 0)
        if priority > 0:
            candidates.append((priority, doc))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def parse_starting_grid_pdf(pdf_bytes: bytes) -> list[dict[str, str]]:
    """Extract starting grid rows (pos, car_no, driver) from an FIA Starting Grid PDF."""
    try:
        text = extract_pdf_text(pdf_bytes)
    except Exception:
        return []
    rows: list[dict[str, str]] = []
    seen_pos: set[str] = set()
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        m = _GRID_ROW_RE.match(line)
        if m:
            pos, car_no, driver = m.group(1), m.group(2), m.group(3).strip()
            if pos not in seen_pos and 1 <= int(pos) <= 26:
                seen_pos.add(pos)
                rows.append({"pos": pos, "car_no": car_no, "driver": driver})
    rows.sort(key=lambda r: int(r["pos"]))
    return rows


def find_f1_documents_url(championship_html: str) -> str:
    """Find the Formula One World Championship documents URL from the FIA index page."""
    soup = BeautifulSoup(championship_html, "html.parser")
    for option in soup.find_all("option"):
        label = option.get_text(" ", strip=True).lower()
        val = str(option.get("value") or "").strip()
        if "formula one" in label and "formula-one" in val.lower():
            return urljoin(FIA_BASE_URL, val)
    return urljoin(FIA_BASE_URL, FIA_F1_FALLBACK_PATH)


def parse_fia_documents_html(page_html: str, *, limit: int | None = None) -> list[FIADocument]:
    """Parse F1 decision documents from the FIA F1 championship documents page."""
    soup = BeautifulSoup(page_html, "html.parser")
    documents: list[FIADocument] = []

    wrappers = soup.select(".event-wrapper")
    if wrappers:
        for wrapper in wrappers:
            ev_el = wrapper.select_one(".event-title")
            grand_prix = ev_el.get_text(" ", strip=True) if ev_el else "Formula 1"
            for row in wrapper.select(".document-row"):
                doc = _parse_document_row(row, grand_prix)
                if doc is not None:
                    documents.append(doc)
                    if limit is not None and len(documents) >= limit:
                        return documents
    else:
        for row in soup.select(".document-row"):
            doc = _parse_document_row(row, "Formula 1")
            if doc is not None:
                documents.append(doc)
                if limit is not None and len(documents) >= limit:
                    return documents

    return documents


def _parse_document_row(row: Tag, grand_prix: str) -> FIADocument | None:
    link = row.find("a", href=True)
    if not link:
        return None
    href = str(link["href"]).strip()
    if ".pdf" not in href.lower():
        return None

    pdf_url = urljoin(FIA_BASE_URL, href)
    title_el = row.select_one(".title")
    raw_title = title_el.get_text(" ", strip=True) if title_el else link.get_text(" ", strip=True)
    raw_title = " ".join(raw_title.split())

    doc_number: str | None = None
    title = raw_title
    match = _DOC_NUM_RE.match(raw_title)
    if match:
        doc_number = match.group(1)
        title = match.group(2).strip()

    pub_el = row.select_one(".published")
    published = ""
    if pub_el:
        published = " ".join(pub_el.get_text(" ", strip=True).split())
        published = re.sub(r"^Published\s+on\s*", "", published, flags=re.IGNORECASE).strip()

    return FIADocument(
        title=title or raw_title or "FIA Document",
        grand_prix=grand_prix or "Formula 1",
        doc_number=doc_number,
        published=published,
        pdf_url=pdf_url,
    )


def fetch_f1_documents(
    *,
    limit: int | None = None,
    timeout: int = SCRAPE_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> list[FIADocument]:
    """Fetch the latest Formula One official documents from fia.com (F1 only)."""
    client = session or _FIA_SESSION
    headers = {"User-Agent": USER_AGENT}

    f1_url = urljoin(FIA_BASE_URL, FIA_F1_FALLBACK_PATH)
    try:
        index_resp = client.get(FIA_CHAMPIONSHIP_DOCS_URL, headers=headers, timeout=timeout)
        if index_resp.ok:
            f1_url = find_f1_documents_url(index_resp.text)
    except requests.RequestException:
        pass

    last_exc: Exception | None = None
    for _ in range(2):
        try:
            f1_resp = client.get(f1_url, headers=headers, timeout=timeout)
            f1_resp.raise_for_status()
            return parse_fia_documents_html(f1_resp.text, limit=limit)
        except requests.RequestException as exc:
            last_exc = exc

    raise FIADocumentsError(f"Failed to fetch FIA F1 documents page: {last_exc}") from last_exc


def download_pdf(
    pdf_url: str,
    *,
    timeout: int = PDF_DOWNLOAD_TIMEOUT_SECONDS,
    session: requests.Session | None = None,
) -> tuple[bytes, str]:
    """Download a PDF file from fia.com and return (pdf_bytes, filename)."""
    client = session or _FIA_SESSION
    try:
        resp = client.get(pdf_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise FIADocumentsError(f"Failed to download FIA PDF: {exc}") from exc

    path_name = urlparse(pdf_url).path.rsplit("/", 1)[-1] or "fia_document.pdf"
    if not path_name.lower().endswith(".pdf"):
        path_name += ".pdf"
    return resp.content, path_name


def format_document_caption(doc: FIADocument, *, car_map: dict[str, str] | None = None) -> str:
    """Format a Telegram sendDocument HTML caption strictly under 1024 characters."""
    display_title = enrich_car_numbers(doc.title, car_map)
    lines = [
        f"📄 <b>{_esc(display_title)}</b>",
        f"🏁 {_esc(doc.grand_prix)}",
    ]
    meta_parts: list[str] = []
    if doc.doc_number:
        meta_parts.append(f"Doc {_esc(doc.doc_number)}")
    if doc.published:
        meta_parts.append(_esc(doc.published))
    if meta_parts:
        lines.append(" • ".join(meta_parts))

    caption = "\n".join(lines)
    if len(caption) >= MAX_CAPTION_LENGTH:
        caption = caption[: MAX_CAPTION_LENGTH - 1] + "…"
    return caption


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract normalized plain text from PDF bytes using pypdf."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages_text: list[str] = []
    for page in reader.pages:
        raw = page.extract_text() or ""
        if raw:
            pages_text.append(raw)
    combined = "\n".join(pages_text)
    combined = combined.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    return combined.strip()


def _shorten_sentences(text: str, max_sentences: int = 3) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    selected = sentences[:max_sentences]
    result = " ".join(selected).strip()
    if len(result) > 600:
        result = result[:597].rstrip() + "..."
    return result


_SIG_NAME_LINE_RE = re.compile(r"^[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’\-]+){2,7}$")
_SIG_STOPWORDS = frozenset(
    {
        "The",
        "Stewards",
        "Grand",
        "Prix",
        "Formula",
        "One",
        "World",
        "Championship",
        "Racing",
        "Team",
        "Manager",
        "Decision",
        "Summons",
        "Infringement",
        "Classification",
        "Qualifying",
        "Practice",
        "Sprint",
        "Race",
        "Final",
        "Provisional",
        "Document",
        "Mastercard",
        "Oracle",
        "Red",
        "Bull",
        "Mercedes",
        "Ferrari",
        "McLaren",
        "Aston",
        "Martin",
        "Alpine",
        "Williams",
        "Haas",
        "Sauber",
        "Audi",
        "Cadillac",
    }
)


def _is_signature_name_line(line: str) -> bool:
    """Return True if a standalone line looks like 2+ stewards' names."""
    s = " ".join(line.split()).strip()
    if not s or len(s) > 70:
        return False
    if not _SIG_NAME_LINE_RE.match(s):
        return False
    words = s.split()
    # Two people's names have >= 4 words; reject team/GP header lines via stopwords.
    if len(words) < 4:
        return False
    return not any(w in _SIG_STOPWORDS for w in words)


def _strip_stewards_signatures(text: str) -> str:
    """Remove trailing appeal footer, 'The Stewards' sign-off, and signature name lines."""
    if not text:
        return ""
    body = text
    footer_match = re.search(
        r"(?i)(?:^|\n)\s*(?:Note\s+)?Competitors\s+are\s+reminded\s+that\s+they\s+have\s+the\s+right\s+to\s+appeal",
        body,
    )
    if footer_match:
        body = body[: footer_match.start()]

    lines = body.splitlines()
    # Strip trailing blank lines, 'The Stewards', and signature name lines from the bottom
    while lines:
        s = " ".join(lines[-1].split()).strip()
        if not s:
            lines.pop()
            continue
        if s.lower() == "the stewards" or _is_signature_name_line(s):
            lines.pop()
            continue
        break
    return "\n".join(lines).strip()


def _strip_cover_page(text: str) -> str:
    """If an FIA PDF starts with a cover page ending in 'Enclosed ...', return the body after it."""
    if not text:
        return ""
    m = re.search(r"(?im)^Enclosed\b[^\n]*", text)
    if not m:
        return text
    after = text[m.end() :]
    # Skip any signature name lines / blank lines immediately following 'Enclosed ...' on page 1
    lines = after.splitlines()
    idx = 0
    while idx < len(lines):
        s = " ".join(lines[idx].split()).strip()
        if not s or s.lower() == "the stewards" or _is_signature_name_line(s):
            idx += 1
            continue
        break
    remainder = "\n".join(lines[idx:]).strip()
    return remainder if len(remainder) >= 40 else text


def _convert_time_to_eat(
    hour: int,
    minute: int,
    tz_raw: str,
    *,
    day: int | None = None,
    month_name: str | None = None,
    year: int | None = None,
) -> str:
    """Format a hearing time with EAT equivalent when timezone is recognized."""
    tz_key = " ".join((tz_raw or "").lower().split()).strip(" .")
    tz_info = _TZ_OFFSETS.get(tz_key)
    hhmm = f"{hour:02d}:{minute:02d}"
    if not tz_info:
        return f"{hhmm} {tz_raw.strip()}" if tz_raw.strip() else hhmm
    tz_abbr, offset_h = tz_info
    if tz_abbr == "Local":
        return f"{hhmm} local"
    if tz_abbr == "EAT":
        return f"{hhmm} EAT"
    src_tz = timezone(timedelta(hours=offset_h))
    base_dt = datetime(year or 2026, 1, day or 1, hour, minute, tzinfo=src_tz)
    if month_name:
        with contextlib.suppress(ValueError):
            base_dt = datetime.strptime(
                f"{day or 1} {month_name[:3]} {year or 2026} {hhmm}", "%d %b %Y %H:%M"
            ).replace(tzinfo=src_tz)
    eat_dt = base_dt.astimezone(_EAT_OFFSET)
    return f"{hhmm} {tz_abbr} ({eat_dt.strftime('%H:%M')} EAT)"


def _convert_local_time_to_eat(
    hour: int,
    minute: int,
    grand_prix: str,
    *,
    date_str: str | None = None,
) -> str:
    """Convert an event's local hearing time to 'HH:MM local (HH:MM EAT)' using the GP timezone."""
    hhmm = f"{hour:02d}:{minute:02d}"
    gp_slug = slugify_grand_prix(grand_prix)
    tz_entry = _GP_TIMEZONES.get(gp_slug)
    if not tz_entry:
        return f"{hhmm} local"

    iana_name, fallback_offset = tz_entry
    src_tz: ZoneInfo | timezone
    try:
        src_tz = ZoneInfo(iana_name)
    except ZoneInfoNotFoundError:
        src_tz = timezone(timedelta(hours=fallback_offset))

    base_dt = datetime(2026, 6, 1, hour, minute, tzinfo=src_tz)
    if date_str:
        for fmt in ("%d %B %Y", "%d %b %Y", "%d.%m.%y"):
            try:
                parsed = datetime.strptime(date_str.strip(), fmt)
                base_dt = datetime(
                    parsed.year, parsed.month, parsed.day, hour, minute, tzinfo=src_tz
                )
                break
            except ValueError:
                continue

    eat_dt = base_dt.astimezone(_EAT_OFFSET)
    return f"{hhmm} local ({eat_dt.strftime('%H:%M')} EAT)"


def _extract_summons_fields(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None = None,
) -> dict[str, str]:
    """Extract structured fields from standard summonses and prose letters (Right of Review)."""
    clean_text = _strip_stewards_signatures(_strip_cover_page(text))
    fields: dict[str, str] = {}

    # Document number
    m_doc = re.search(r"\bDocument\s+(\d+)\b", clean_text)
    if m_doc:
        fields["doc_number"] = m_doc.group(1)
    elif doc.doc_number:
        fields["doc_number"] = doc.doc_number

    # Date & Time from header block
    m_date = re.search(r"\bDate\s+(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b", clean_text)
    m_time = re.search(r"(?m)(?:^|\s)Time\s+(\d{1,2}:\d{2})\b", clean_text)
    if m_date and m_time:
        fields["date_time"] = f"{m_date.group(1)}, {m_time.group(1)}"
    elif m_date:
        fields["date_time"] = m_date.group(1)
    elif m_time:
        fields["date_time"] = m_time.group(1)

    # Recipient (To ...)
    lines = clean_text.splitlines()
    for i, raw_line in enumerate(lines):
        s = " ".join(raw_line.split()).strip()
        m_to = re.match(r"^To\s+(.+)$", s)
        if m_to:
            to_val = re.sub(r"\s+Date\s+\d{1,2}\s+[A-Za-z]+\s+\d{4}.*$", "", m_to.group(1)).strip(
                " ,"
            )
            # Check next non-empty line for team continuation (e.g. "McLaren Mastercard F1 Team")
            if i + 1 < len(lines):
                nxt = " ".join(lines[i + 1].split()).strip()
                nxt = re.sub(r"\s+Time\s+\d{1,2}:\d{2}.*$", "", nxt).strip()
                if (
                    nxt
                    and not re.match(
                        r"^(?:Document|Date|Time|From|No\s*/\s*Driver|Reason|The Stewards)\b",
                        nxt,
                        flags=re.IGNORECASE,
                    )
                    and len(nxt) <= 60
                ):
                    fields["team"] = nxt
                    to_val = f"{to_val}, {nxt}" if to_val else nxt
            if to_val:
                fields["recipient"] = to_val
            break

    # Standard summons: No / Driver & Reason
    m_nd = re.search(r"(?m)^No\s*/\s*Driver\s+(.+)$", clean_text)
    if m_nd:
        nd_val = " ".join(m_nd.group(1).split()).strip()
        m_cd = re.match(r"^(\d+)\s*[-–]\s*(.+)$", nd_val)
        if m_cd:
            fields["car_no"] = m_cd.group(1).strip()
            fields["driver"] = m_cd.group(2).strip()
        else:
            fields["driver"] = nd_val

    m_reason = re.search(r"(?ms)^Reason\s+(.+?)\Z", clean_text)
    if m_reason:
        r_val = " ".join(_strip_stewards_signatures(m_reason.group(1)).split()).strip()
        if r_val:
            fields["reason"] = enrich_car_numbers(r_val, car_map)

    # Reflow body paragraphs for prose extraction
    flat = " ".join(clean_text.split())

    # Car / Driver fallback from title or prose ("in relation to Car 1")
    if "car_no" not in fields:
        title_party, _ = _extract_title_party_and_subject(doc.title)
        cars = extract_cars_from_text(title_party) or extract_cars_from_text(doc.title)
        if not cars:
            cars = extract_cars_from_text(flat)
        if cars:
            fields["car_no"] = cars[0]
            if car_map and cars[0] in car_map:
                fields["driver"] = normalize_driver_name(car_map[cars[0]])

    # Summoned person / entity in prose ("Tim Malyon is required to report to the Stewards...")
    m_person = re.search(
        r"(?:^|[.\n])\s*([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’\-]+){1,3})\s+is\s+required\s+to\s+report\s+to\s+the\s+Stewards",
        clean_text,
    )
    if m_person:
        cand = " ".join(m_person.group(1).split()).strip()
        if not cand.lower().startswith(("the ", "a ", "any ")):
            fields["summoned_person"] = cand

    # Hearing date/time + timezone
    m_hear_full = re.search(
        r"report\s+to\s+the\s+Stewards\s+on\s+"
        r"(?:[A-Za-z]+,\s+)?(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s+at\s+"
        r"(\d{1,2}):(\d{2})(?:hrs)?\s*"
        r"([A-Za-z][A-Za-z\s]{1,28}?(?:Time|CET|CEST|UTC|GMT|BST|GST|AST|EAT))?",
        flat,
        flags=re.IGNORECASE,
    )
    if m_hear_full:
        day_i = int(m_hear_full.group(1))
        mon_s = m_hear_full.group(2)
        yr_i = int(m_hear_full.group(3))
        hr_i = int(m_hear_full.group(4))
        min_i = int(m_hear_full.group(5))
        tz_s = (m_hear_full.group(6) or "").strip()
        time_fmt = _convert_time_to_eat(hr_i, min_i, tz_s, day=day_i, month_name=mon_s, year=yr_i)
        fields["hearing"] = f"{day_i:02d} {mon_s[:3]} {yr_i}, {time_fmt}"
    else:
        m_hear_short = re.search(
            r"report\s+to\s+the\s+Stewards\s+at\s+(\d{1,2}):(\d{2})(?:hrs)?"
            r"(?:\s*(CET|CEST|UTC|GMT|BST|GST|AST|EAT|CST)\b)?",
            flat,
            flags=re.IGNORECASE,
        )
        if m_hear_short:
            hr_i = int(m_hear_short.group(1))
            min_i = int(m_hear_short.group(2))
            tz_s = (m_hear_short.group(3) or "").strip()
            if tz_s:
                fields["hearing"] = _convert_time_to_eat(hr_i, min_i, tz_s)
            else:
                date_hint = m_date.group(1) if m_date else (doc.published or "")[:8]
                fields["hearing"] = _convert_local_time_to_eat(
                    hr_i, min_i, doc.grand_prix, date_str=date_hint
                )

    # Hearing format
    if re.search(r"\b(?:virtually|video\s+conference|remote)\b", flat, flags=re.IGNORECASE):
        fields["format"] = "Virtual (video conference)"
    elif re.search(r"report\s+to\s+the\s+Stewards", flat, flags=re.IGNORECASE):
        fields["format"] = "In person (Stewards' Room)"

    # Right of Review detection & petitioner
    if "right of review" in flat.lower() or "right of review" in doc.title.lower():
        fields["is_right_of_review"] = "true"
        m_pet = re.search(
            r"competing\s+as\s+([^,\n]+?)(?:,\s+on\b|\s+on\b|\.)",
            flat,
            flags=re.IGNORECASE,
        )
        if m_pet:
            fields["petitioner"] = m_pet.group(1).strip()
        elif fields.get("team"):
            fields["petitioner"] = fields["team"]

    # Referenced document (excluding this doc's own number)
    own_num = fields.get("doc_number") or ""
    ref_nums = [n for n in _DOC_REF_RE.findall(doc.title) if n != own_num]
    if not ref_nums:
        # Look in prose body after the header
        body_part = flat.split("Time", 1)[-1] if "Time" in flat else flat
        ref_nums = [n for n in _DOC_REF_RE.findall(body_part) if n != own_num]
    if ref_nums:
        fields["ref_doc"] = f"Document {ref_nums[0]}"

    # Articles cited
    arts = list(dict.fromkeys(m.group(0) for m in _ARTICLE_RE.finditer(flat)))
    if arts:
        fields["articles"] = ", ".join(arts[:4])

    # Subject
    _, title_subj = _extract_title_party_and_subject(doc.title)
    if title_subj:
        fields["subject"] = enrich_car_numbers(title_subj, car_map)
    elif fields.get("is_right_of_review"):
        ref_s = f" ({fields['ref_doc']})" if fields.get("ref_doc") else ""
        fields["subject"] = f"Right of Review{ref_s}"

    return fields


def _what_it_means_from_summons(
    s_fields: dict[str, str],
    car_map: dict[str, str] | None = None,
) -> str | None:
    """Pure rule-based plain-English explanation of a Stewards' Summons."""
    if s_fields.get("is_right_of_review"):
        pet = s_fields.get("petitioner") or s_fields.get("team") or "The petitioner"
        # Shorten common team sponsor suffix for readability if long
        pet_short = pet.split()[0] if pet.lower().startswith("mclaren") else pet
        ref_doc = s_fields.get("ref_doc") or "the earlier decision"
        return (
            f"{pet_short} asks the stewards to reopen {ref_doc}; "
            "a two-part hearing decides if there's a significant new element."
        )

    who = ""
    if s_fields.get("driver") and s_fields.get("car_no"):
        who = f"{s_fields['driver']} (Car {s_fields['car_no']})"
    elif s_fields.get("car_no"):
        drv = (car_map or {}).get(s_fields["car_no"])
        who = f"{drv} (Car {s_fields['car_no']})" if drv else f"Car {s_fields['car_no']}"
    elif s_fields.get("summoned_person"):
        who = s_fields["summoned_person"]

    hearing = s_fields.get("hearing")
    subj = s_fields.get("subject") or ""
    if who and hearing and subj:
        return f"Stewards' hearing for {who} at {hearing} regarding {subj}."
    if who and hearing:
        return f"Stewards' hearing for {who} at {hearing}."
    if who and subj:
        return f"Stewards summoned {who} regarding {subj}."
    return None


def _build_summons_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
) -> tuple[str, str] | None:
    if "summons" not in doc.title.lower():
        return None
    s = _extract_summons_fields(doc, text, car_map)
    if not any(
        k in s for k in ("hearing", "reason", "recipient", "is_right_of_review", "car_no", "driver")
    ):
        return None

    header_plain = f"📄 {enrich_car_numbers(doc.title, car_map)}"
    kv_rows: list[tuple[str, str]] = []

    title_party, _ = _extract_title_party_and_subject(doc.title)
    if title_party.upper() == "FIA" and s.get("summoned_person"):
        kv_rows.append(("Summoned", f"{s['summoned_person']} (FIA)"))
    elif s.get("recipient"):
        kv_rows.append(("Recipient", s["recipient"]))

    if s.get("car_no") and s.get("driver"):
        kv_rows.append(("Car / Driver", f"Car {s['car_no']} ({s['driver']})"))
    elif s.get("car_no"):
        kv_rows.append(("Car", f"#{s['car_no']}"))
    elif s.get("driver"):
        kv_rows.append(("Driver", s["driver"]))

    if s.get("doc_number"):
        kv_rows.append(("Document", f"Doc {s['doc_number']}"))
    if s.get("date_time"):
        kv_rows.append(("Issued", s["date_time"]))
    if s.get("hearing"):
        kv_rows.append(("Hearing", s["hearing"]))
    if s.get("format"):
        kv_rows.append(("Format", s["format"]))
    if s.get("subject"):
        kv_rows.append(("Subject", s["subject"]))
    if s.get("ref_doc"):
        kv_rows.append(("Referenced Doc", s["ref_doc"]))
    if s.get("articles"):
        kv_rows.append(("Articles", s["articles"]))
    if s.get("reason"):
        kv_rows.append(("Reason", s["reason"]))

    meaning = _what_it_means_from_summons(s, car_map)

    rich_parts = [f"<h1>{_esc(header_plain)}</h1>"]
    if kv_rows:
        rich_parts.append(_render_rich_kv_table(kv_rows))
    if meaning:
        rich_parts.append(f"<p><b>What it means:</b> {_esc(meaning)}</p>")

    plain_lines = [f"<b>{_esc(header_plain)}</b>"]
    for k, v in kv_rows:
        plain_lines.append(f"<b>{_esc(k)}:</b> {_esc(v)}")
    if meaning:
        plain_lines.append(f"<b>What it means:</b> {_esc(meaning)}")
    return "\n".join(rich_parts), "\n".join(plain_lines)


def _extract_stewards_fields(text: str) -> dict[str, str]:
    """Extract structured Stewards' Decision fields (no cover-page or signature bleed)."""
    field_patterns = [
        ("no_driver", r"No\s*/\s*Driver"),
        ("competitor", r"Competitor"),
        ("time", r"Time"),
        ("session", r"Session"),
        ("fact", r"Fact"),
        ("infringement", r"Infringement"),
        ("decision", r"Decision"),
        ("reason", r"Reasons?"),
    ]

    cleaned = _strip_stewards_signatures(_strip_cover_page(text))

    start_match = re.search(r"(?m)^No\s*/\s*Driver\b", cleaned)
    if not start_match:
        start_match = re.search(
            r"(?m)^(?:Competitor|Session|Fact|Infringement|Decision)\b", cleaned
        )
    body = cleaned[start_match.start() :] if start_match else cleaned

    label_union = "|".join(pat for _, pat in field_patterns)
    extracted: dict[str, str] = {}
    for key, pat in field_patterns:
        pattern = re.compile(rf"(?ms)^{pat}\s+(.+?)(?=^(?:{label_union})\b|\Z)")
        m = pattern.search(body)
        if m:
            val = " ".join(_strip_stewards_signatures(m.group(1)).split()).strip()
            if val:
                extracted[key] = val

    # Extract penalty points if mentioned in Decision or Reason
    combined_dr = f"{extracted.get('decision', '')} {extracted.get('reason', '')}"
    m_pp = re.search(
        r"(\d+)\s+penalty\s+point(?:s)?(?:\s*\(total[^)]*\))?", combined_dr, flags=re.IGNORECASE
    )
    if m_pp:
        extracted["penalty_points"] = m_pp.group(0).strip()

    return extracted


def _build_stewards_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
) -> tuple[str, str] | None:
    fields = _extract_stewards_fields(text)
    if not any(k in fields for k in ("fact", "infringement", "decision", "no_driver")):
        return None

    driver_name = ""
    car_no = ""
    if "no_driver" in fields:
        m = re.match(r"^(\d+)\s*[-–]\s*(.+)$", fields["no_driver"])
        if m:
            car_no, driver_name = m.group(1).strip(), m.group(2).strip()
        else:
            driver_name = fields["no_driver"]
    if car_no and not driver_name and car_map:
        driver_name = car_map.get(car_no, "")
    if driver_name:
        driver_name = normalize_driver_name(driver_name)

    decision = fields.get("decision", "")
    dec_low = decision.lower()
    if driver_name:
        if "no further action" in dec_low:
            header_plain = f"📄 {driver_name} — No further action"
        elif "reprimand" in dec_low:
            header_plain = f"📄 {driver_name} — Reprimand"
        elif decision:
            header_plain = f"⚠️ {driver_name} — {decision[:80]}"
        else:
            header_plain = f"📄 {enrich_car_numbers(doc.title, car_map)}"
    else:
        header_plain = f"📄 {enrich_car_numbers(doc.title, car_map)}"

    kv_rows: list[tuple[str, str]] = []
    if driver_name:
        kv_rows.append(("Driver", driver_name))
    if car_no:
        kv_rows.append(("Car", f"#{car_no}"))
    if "competitor" in fields:
        kv_rows.append(("Team", fields["competitor"]))
    if "session" in fields:
        kv_rows.append(("Session", fields["session"]))
    if "time" in fields:
        kv_rows.append(("Time", fields["time"]))
    if "fact" in fields:
        kv_rows.append(("Fact", fields["fact"]))
    if "infringement" in fields:
        kv_rows.append(("Infringement", fields["infringement"]))
    if decision:
        kv_rows.append(("Decision", decision))
    if "penalty_points" in fields:
        kv_rows.append(("Penalty points", fields["penalty_points"]))
    if "reason" in fields and not any(k in fields for k in ("fact", "infringement", "decision")):
        kv_rows.append(("Reason", _shorten_sentences(fields["reason"], max_sentences=2)))

    meaning = what_it_means_from_decision(decision)

    rich_parts = [f"<h1>{_esc(header_plain)}</h1>"]
    if kv_rows:
        rich_parts.append(_render_rich_kv_table(kv_rows))
    if meaning:
        rich_parts.append(f"<p><b>What it means:</b> {_esc(meaning)}</p>")
    rich_html = "\n".join(rich_parts)

    # Plain fallback
    plain_lines = [f"<b>{_esc(header_plain)}</b>"]
    for k, v in kv_rows:
        plain_lines.append(f"<b>{_esc(k)}:</b> {_esc(v)}")
    if meaning:
        plain_lines.append(f"<b>What it means:</b> {_esc(meaning)}")
    if "reason" in fields and not any(k == "Reason" for k, _ in kv_rows):
        short_r = _shorten_sentences(fields["reason"], max_sentences=2)
        if short_r:
            plain_lines.append(f"<b>Reason:</b> {_esc(short_r)}")
    plain_html = "\n".join(plain_lines)
    return rich_html, plain_html


def _build_deleted_laps_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
) -> tuple[str, str] | None:
    if "deleted lap" not in doc.title.lower():
        return None

    rows: list[list[str]] = []
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        # Common FIA deleted lap format: "<lap> <car_no> <DRIVER> <tod> <turn> <lap_time>"
        m = re.search(
            r"\b(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\- ]{2,28}?)\s+.*?\b(\d:\d{2}\.\d{3})\b",
            line,
        )
        if m:
            car_no = m.group(1)
            drv = normalize_driver_name((car_map or {}).get(car_no) or m.group(2).strip())
            lap_m = re.search(r"\bLap\s+(\d{1,2})\b", line, flags=re.IGNORECASE)
            turn_m = re.search(r"\b(?:Turn|T)\s*(\d{1,2})\b", line, flags=re.IGNORECASE)
            lap_s = lap_m.group(1) if lap_m else "—"
            turn_s = f"T{turn_m.group(1)}" if turn_m else "—"
            time_del = m.group(3)
            rows.append([f"#{car_no}", drv, lap_s, turn_s, time_del])
            if len(rows) >= 20:
                break

    header = f"📄 {enrich_car_numbers(doc.title, car_map)}"
    if not rows:
        return None

    rich_html = "\n".join(
        [
            f"<h1>{_esc(header)}</h1>",
            _render_rich_grid_table(["Car", "Driver", "Lap", "Turn", "Time Deleted"], rows),
        ]
    )
    plain_lines = [f"<b>{_esc(header)}</b>"]
    for r in rows[:10]:
        plain_lines.append(f"• {_esc(r[0])} {_esc(r[1])} — {_esc(r[4])} ({_esc(r[3])})")
    return rich_html, "\n".join(plain_lines)


def _build_classification_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
) -> tuple[str, str] | None:
    if "classification" not in doc.title.lower() and "classification" not in text[:500].lower():
        return None

    rows: list[list[str]] = []
    seen_pos: set[str] = set()
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        m = _CLASSIFICATION_ROW_RE.match(line)
        if m:
            pos, car_no, driver_name = m.group(1), m.group(2), m.group(3).strip()
            if pos not in seen_pos and int(pos) <= 10:
                seen_pos.add(pos)
                mapped = normalize_driver_name((car_map or {}).get(car_no) or driver_name)
                rows.append([pos, f"#{car_no}", mapped])
                if len(rows) == 10:
                    break

    header = f"📋 {doc.title} ({doc.grand_prix})"
    if not rows:
        return f"<h1>{_esc(header)}</h1>", f"<b>{_esc(header)}</b>"

    rich_html = "\n".join(
        [
            f"<h1>{_esc(header)}</h1>",
            _render_rich_grid_table(["Pos", "Car", "Driver"], rows),
        ]
    )
    medals = {"1": "🥇", "2": "🥈", "3": "🥉"}
    plain_lines = [f"<b>{_esc(header)}</b>", "<b>Top 3:</b>"]
    for pos, car_s, drv in rows[:3]:
        plain_lines.append(f"{medals.get(pos, pos + '.')} {_esc(drv)} ({_esc(car_s)})")
    return rich_html, "\n".join(plain_lines)


def _build_generic_reply(
    doc: FIADocument,
    text: str,
    car_map: dict[str, str] | None,
) -> tuple[str, str]:
    header_skip_prefixes = (
        "from ",
        "to ",
        "document ",
        "date ",
        "time ",
        "title ",
        "description ",
        "enclosed ",
        "the stewards",
        "page ",
    )
    body_text = _strip_stewards_signatures(_strip_cover_page(text))

    # Filter out header/metadata lines, keeping body lines to reflow into paragraphs/sentences
    paragraphs: list[str] = []
    current_para: list[str] = []
    for raw_line in body_text.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            continue
        if len(line) < 6:
            continue
        low = line.lower()
        # Apply header skip-prefixes only to short header/metadata lines (< 60 chars)
        if len(line) < 60 and any(low.startswith(p) for p in header_skip_prefixes):
            continue
        if re.fullmatch(r"[\d\s.\-–—/:]+", line):
            continue
        if doc.grand_prix.lower() in low and len(line) <= len(doc.grand_prix) + 10:
            continue
        if re.fullmatch(r"\d{1,2}\s*[-–—]\s*\d{1,2}\s+[A-Za-z]+\s+\d{4}", line):
            continue
        if _is_signature_name_line(line):
            continue
        current_para.append(line)
    if current_para:
        paragraphs.append(" ".join(current_para))

    meaningful: list[str] = []
    for para in paragraphs:
        for sent in re.split(r"(?<=[.!?])\s+", para):
            s = sent.strip()
            if len(s) >= 12:
                meaningful.append(enrich_car_numbers(s, car_map))
            if len(meaningful) >= 4:
                break
        if len(meaningful) >= 4:
            break

    if not meaningful:
        return f"<p>{_esc(UNAVAILABLE_SUMMARY)}</p>", UNAVAILABLE_SUMMARY

    header = f"📄 {enrich_car_numbers(doc.title, car_map)}"
    plain_lines = [f"<b>{_esc(header)}</b>"]
    rich_items: list[str] = []
    for item in meaningful:
        clipped = item[:220] + "…" if len(item) > 220 else item
        plain_lines.append(f"• {_esc(clipped)}")
        rich_items.append(f"<li>{_esc(clipped)}</li>")

    rich_html = f"<h1>{_esc(header)}</h1>\n<ul>\n" + "\n".join(rich_items) + "\n</ul>"
    return rich_html, "\n".join(plain_lines)


def build_fia_reply(
    doc: FIADocument,
    pdf_bytes: bytes,
    *,
    car_map: dict[str, str] | None = None,
    context: dict[str, object] | None = None,
) -> tuple[str, str]:
    """Return (rich_html, plain_fallback_html) for an FIA document reply."""
    try:
        text = extract_pdf_text(pdf_bytes)
    except Exception:
        return f"<p>{_esc(UNAVAILABLE_SUMMARY)}</p>", UNAVAILABLE_SUMMARY

    if not text:
        return f"<p>{_esc(UNAVAILABLE_SUMMARY)}</p>", UNAVAILABLE_SUMMARY

    summons = _build_summons_reply(doc, text, car_map)
    if summons:
        return summons[0][:30000], summons[1][:4090]

    rulings = _build_rulings_reply(doc, text, car_map, context)
    if rulings:
        return rulings[0][:30000], rulings[1][:4090]

    stewards = _build_stewards_reply(doc, text, car_map)
    if stewards:
        return stewards[0][:30000], stewards[1][:4090]

    deleted = _build_deleted_laps_reply(doc, text, car_map)
    if deleted:
        return deleted[0][:30000], deleted[1][:4090]

    classification = _build_classification_reply(doc, text, car_map)
    if classification:
        return classification[0][:30000], classification[1][:4090]

    generic = _build_generic_reply(doc, text, car_map)
    return generic[0][:30000], generic[1][:4090]


def summarize_fia_pdf(
    doc: FIADocument,
    pdf_bytes: bytes,
    *,
    car_map: dict[str, str] | None = None,
) -> str:
    """Backward-compatible plain HTML summary helper."""
    _, plain = build_fia_reply(doc, pdf_bytes, car_map=car_map)
    return plain
