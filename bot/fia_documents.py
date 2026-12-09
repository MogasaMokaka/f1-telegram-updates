"""FIA Formula One official documents scraper and PDF summarizer."""

from __future__ import annotations

from dataclasses import dataclass
import html
import io
import re
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from pypdf import PdfReader
import requests

FIA_BASE_URL = "https://www.fia.com"
FIA_CHAMPIONSHIP_DOCS_URL = "https://www.fia.com/documents/championship"
FIA_F1_FALLBACK_PATH = "/documents/championship/championships/fia-formula-one-world-championship-14"
SCRAPE_TIMEOUT_SECONDS = 30
PDF_DOWNLOAD_TIMEOUT_SECONDS = 30
MAX_CAPTION_LENGTH = 1024
UNAVAILABLE_SUMMARY = "Summary unavailable, see the document above."

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) f1-telegram-updates/1.0"

_DOC_NUM_RE = re.compile(r"^Doc(?:ument)?\s+(\d+)\s*[-–:]\s*(.+)$", re.IGNORECASE)
_CLASSIFICATION_ROW_RE = re.compile(
    r"^([123])\s+(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+)+)(?:\s*\*)?$"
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


def is_notable_fia_document(doc: FIADocument) -> bool:
    """Return True if an FIA document should be posted to the channel.

    Allowed categories:
    - Stewards' decisions
    - Penalties / infringements
    - Summons
    - Race director notes
    - Final/provisional race, sprint, and qualifying classifications
    """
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


def is_loud_fia_document(doc: FIADocument) -> bool:
    """Return True for FIA penalty/stewards' decision docs (LOUD); False for other FIA docs (SILENT)."""
    t = doc.title.lower()
    return any(kw in t for kw in ("decision", "infringement", "penalty", "penalties"))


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


_GRID_ROW_RE = re.compile(
    r"^(\d{1,2})\s+(\d{1,3})\s+([A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+(?:\s+[A-ZÀ-ÿ][A-Za-zÀ-ÿ'’.\-]+)+)(?:\s*\*)?$"
)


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


def _esc(value: str) -> str:
    return html.escape(value, quote=False)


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


def _parse_document_row(row: BeautifulSoup, grand_prix: str) -> FIADocument | None:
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
    client = session or requests
    headers = {"User-Agent": USER_AGENT}

    f1_url = urljoin(FIA_BASE_URL, FIA_F1_FALLBACK_PATH)
    try:
        index_resp = client.get(FIA_CHAMPIONSHIP_DOCS_URL, headers=headers, timeout=timeout)
        if index_resp.ok:
            f1_url = find_f1_documents_url(index_resp.text)
    except requests.RequestException:
        # Fall back directly to the official F1 championship documents page if the index times out.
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
    client = session or requests
    try:
        resp = client.get(pdf_url, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        resp.raise_for_status()
    except requests.RequestException as exc:
        raise FIADocumentsError(f"Failed to download FIA PDF: {exc}") from exc

    path_name = urlparse(pdf_url).path.rsplit("/", 1)[-1] or "fia_document.pdf"
    if not path_name.lower().endswith(".pdf"):
        path_name += ".pdf"
    return resp.content, path_name


def format_document_caption(doc: FIADocument) -> str:
    """Format a Telegram sendDocument HTML caption strictly under 1024 characters."""
    lines = [
        f"📄 <b>{_esc(doc.title)}</b>",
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
    # Normalize non-breaking spaces and carriage returns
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


def _extract_stewards_fields(text: str) -> dict[str, str]:
    """Extract structured Stewards' Decision fields strictly from PDF text."""
    field_patterns = [
        ("no_driver", r"No\s*/\s*Driver"),
        ("competitor", r"Competitor"),
        ("time", r"Time"),
        ("session", r"Session"),
        ("fact", r"Fact"),
        ("infringement", r"Infringement"),
        ("decision", r"Decision"),
        ("reason", r"Reason"),
    ]

    # Find the section starting at "No / Driver" if present so header "Time" isn't confused
    start_match = re.search(r"(?m)^No\s*/\s*Driver\b", text)
    body = text[start_match.start() :] if start_match else text

    # Stop before standard FIA footer ("Competitors are reminded that they have the right to appeal")
    footer_match = re.search(
        r"(?i)Competitors\s+are\s+reminded\s+that\s+they\s+have\s+the\s+right\s+to\s+appeal",
        body,
    )
    if footer_match:
        body = body[: footer_match.start()]

    label_union = "|".join(pat for _, pat in field_patterns)
    extracted: dict[str, str] = {}
    for key, pat in field_patterns:
        pattern = re.compile(
            rf"(?ms)^{pat}\s+(.+?)(?=^(?:{label_union})\b|\Z)"
        )
        m = pattern.search(body)
        if m:
            val = " ".join(m.group(1).split()).strip()
            if val:
                extracted[key] = val

    return extracted


def _summarize_stewards_decision(doc: FIADocument, text: str) -> str | None:
    fields = _extract_stewards_fields(text)
    if not any(k in fields for k in ("fact", "infringement", "decision", "no_driver")):
        return None

    lines = [f"⚖️ <b>Stewards' Summary — {_esc(doc.title)}</b>"]

    if "no_driver" in fields:
        raw_nd = fields["no_driver"]
        m = re.match(r"^(\d+)\s*[-–]\s*(.+)$", raw_nd)
        if m:
            lines.append(f"<b>Driver:</b> {_esc(m.group(2).strip())} (Car #{_esc(m.group(1))})")
        else:
            lines.append(f"<b>Driver / Car:</b> {_esc(raw_nd)}")

    if "competitor" in fields:
        lines.append(f"<b>Competitor:</b> {_esc(fields['competitor'])}")
    if "session" in fields:
        lines.append(f"<b>Session:</b> {_esc(fields['session'])}")
    if "fact" in fields:
        lines.append(f"<b>Fact:</b> {_esc(fields['fact'])}")
    if "infringement" in fields:
        lines.append(f"<b>Infringement:</b> {_esc(fields['infringement'])}")
    if "decision" in fields:
        lines.append(f"<b>Decision:</b> {_esc(fields['decision'])}")
    if "reason" in fields:
        short_reason = _shorten_sentences(fields["reason"], max_sentences=3)
        if short_reason:
            lines.append(f"<b>Reason:</b> {_esc(short_reason)}")

    return "\n".join(lines)


def _summarize_classification(doc: FIADocument, text: str) -> str | None:
    if "classification" not in doc.title.lower() and "classification" not in text[:500].lower():
        return None

    top3: list[tuple[str, str, str]] = []
    seen_pos: set[str] = set()
    for raw_line in text.splitlines():
        line = " ".join(raw_line.split())
        m = _CLASSIFICATION_ROW_RE.match(line)
        if m:
            pos, car_no, driver_name = m.group(1), m.group(2), m.group(3).strip()
            if pos not in seen_pos:
                seen_pos.add(pos)
                top3.append((pos, car_no, driver_name))
                if len(top3) == 3:
                    break

    lines = [f"📋 <b>{_esc(doc.title)}</b> ({_esc(doc.grand_prix)})"]
    if top3:
        lines.append("<b>Top 3:</b>")
        medals = {"1": "🥇", "2": "🥈", "3": "🥉"}
        for pos, car_no, driver_name in top3:
            lines.append(f"{medals.get(pos, pos + '.')} {_esc(driver_name)} (#{_esc(car_no)})")
    return "\n".join(lines)


def _summarize_generic(doc: FIADocument, text: str) -> str:
    skip_prefixes = (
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
    # If there is an "Enclosed ..." cover sheet line followed by a blank line, start after the cover sheet.
    body_text = text
    enclosed_match = re.search(r"(?im)^Enclosed\b.*?(?:\n\s*\n)", text, flags=re.DOTALL)
    if enclosed_match:
        after_cover = text[enclosed_match.end() :].strip()
        if after_cover:
            body_text = after_cover

    meaningful: list[str] = []
    for raw_line in body_text.splitlines():
        line = " ".join(raw_line.split())
        if not line:
            continue
        low = line.lower()
        if any(low.startswith(p) for p in skip_prefixes):
            continue
        if re.fullmatch(r"[\d\s.\-/:]+", line):
            continue
        if len(line) < 6:
            continue
        # Skip event header repeat (e.g. "2026 ABU DHABI GRAND PRIX" or date range)
        if doc.grand_prix.lower() in low and len(line) <= len(doc.grand_prix) + 10:
            continue
        if re.fullmatch(r"\d{1,2}\s*-\s*\d{1,2}\s+[A-Za-z]+\s+\d{4}", line):
            continue
        meaningful.append(line)
        if len(meaningful) >= 4:
            break

    if not meaningful:
        return UNAVAILABLE_SUMMARY

    lines = [f"📝 <b>Summary — {_esc(doc.title)}</b>"]
    for item in meaningful:
        clipped = item[:220] + "…" if len(item) > 220 else item
        lines.append(f"• {_esc(clipped)}")
    return "\n".join(lines)


def summarize_fia_pdf(doc: FIADocument, pdf_bytes: bytes) -> str:
    """Build a factual Telegram HTML summary from PDF bytes (never invents details)."""
    try:
        text = extract_pdf_text(pdf_bytes)
    except Exception:
        return UNAVAILABLE_SUMMARY

    if not text:
        return UNAVAILABLE_SUMMARY

    # 1. Stewards' decisions / infringements / penalties
    stewards_summary = _summarize_stewards_decision(doc, text)
    if stewards_summary:
        return stewards_summary[:4090]

    # 2. Classifications
    classification_summary = _summarize_classification(doc, text)
    if classification_summary:
        return classification_summary[:4090]

    # 3. Anything else: first meaningful 3-4 lines of body
    return _summarize_generic(doc, text)[:4090]
