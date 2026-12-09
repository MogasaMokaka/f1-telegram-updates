"""Tests for bot.fia_documents using saved real FIA HTML and PDF fixtures."""

from __future__ import annotations

from pathlib import Path

from bot.fia_documents import (
    UNAVAILABLE_SUMMARY,
    FIADocument,
    find_f1_documents_url,
    format_document_caption,
    parse_fia_documents_html,
    summarize_fia_pdf,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_find_f1_documents_url_and_parse_html() -> None:
    html_text = (FIXTURES_DIR / "fia_documents.html").read_text(encoding="utf-8")
    f1_url = find_f1_documents_url(html_text)
    assert "fia-formula-one-world-championship" in f1_url

    docs = parse_fia_documents_html(html_text, limit=5)
    assert len(docs) == 5
    first = docs[0]
    assert first.grand_prix == "Abu Dhabi Grand Prix"
    assert first.doc_number == "64"
    assert first.title == "Championship Points"
    assert first.published
    assert first.pdf_url.startswith("https://www.fia.com/")
    assert first.pdf_url.endswith(".pdf")

    caption = format_document_caption(first)
    assert len(caption) < 1024
    assert "📄" in caption
    assert "Championship Points" in caption
    assert "Abu Dhabi Grand Prix" in caption
    assert "Doc 64" in caption


def test_summarize_stewards_decision_pdf() -> None:
    pdf_bytes = (FIXTURES_DIR / "fia_sample_decision.pdf").read_bytes()
    doc = FIADocument(
        title="Infringement - Car 1 - Leaving the track and gaining an advantage",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="62",
        published="06.12.26 18:35 CET",
        pdf_url="https://www.fia.com/example.pdf",
    )
    summary = summarize_fia_pdf(doc, pdf_bytes)
    assert "Lando Norris" in summary
    assert "#1" in summary
    assert "McLaren" in summary
    assert "Race" in summary
    assert "Fact:" in summary
    assert "Infringement:" in summary
    assert "5 second time penalty" in summary
    assert "What it means:" in summary
    assert "5 seconds added to their race time" in summary


def test_summarize_classification_pdf() -> None:
    pdf_bytes = (FIXTURES_DIR / "fia_sample_classification.pdf").read_bytes()
    doc = FIADocument(
        title="Final Race Classification",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="63",
        published="06.12.26 19:47 CET",
        pdf_url="https://www.fia.com/example.pdf",
    )
    summary = summarize_fia_pdf(doc, pdf_bytes)
    assert "Final Race Classification" in summary
    assert "Max VERSTAPPEN" in summary
    assert "Oscar PIASTRI" in summary
    assert "Kimi ANTONELLI" in summary


def test_summarize_generic_pdf_and_corrupt_pdf_fallback() -> None:
    pdf_bytes = (FIXTURES_DIR / "fia_sample_latest.pdf").read_bytes()
    doc = FIADocument(
        title="Championship Points",
        grand_prix="Abu Dhabi Grand Prix",
        doc_number="64",
        published="06.12.26 19:55 CET",
        pdf_url="https://www.fia.com/example.pdf",
    )
    summary = summarize_fia_pdf(doc, pdf_bytes)
    assert summary != UNAVAILABLE_SUMMARY
    assert "Championship Points" in summary

    # Corrupt PDF bytes -> exact fallback message
    assert summarize_fia_pdf(doc, b"not a valid pdf") == UNAVAILABLE_SUMMARY
