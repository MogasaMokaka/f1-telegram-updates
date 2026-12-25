"""Shared driver name casing normaliser (zero internal dependencies)."""

from __future__ import annotations

_NAME_PARTICLES = frozenset(
    {
        "de",
        "del",
        "della",
        "der",
        "van",
        "von",
        "da",
        "di",
        "du",
        "la",
        "le",
        "dos",
        "das",
        "ten",
        "ter",
    }
)
_NAME_ROMAN_SUFFIXES = frozenset({"II", "III", "IV", "V"})


def _normalize_name_subtoken(sub: str, *, is_first_word: bool) -> str:
    """Normalize one hyphen-free token of a driver name, preserving proper mixed case."""
    if not sub:
        return sub
    alpha = [ch for ch in sub if ch.isalpha()]
    if not alpha:
        return sub
    has_upper = any(ch.isupper() for ch in alpha)
    has_lower = any(ch.islower() for ch in alpha)
    if has_upper and has_lower:
        return sub
    low = sub.lower()
    if not has_upper:
        if not is_first_word and low in _NAME_PARTICLES:
            return low
        return sub[0].upper() + sub[1:]
    up = sub.upper()
    if up in _NAME_ROMAN_SUFFIXES:
        return up
    if up in ("JR", "JR."):
        return "Jr." if up.endswith(".") else "Jr"
    if not is_first_word and low in _NAME_PARTICLES:
        return low
    for apos in ("'", "’"):
        if apos in sub:
            head, tail = sub.split(apos, 1)
            if len(head) == 1 and tail:
                head_out = (
                    head.lower() if (not is_first_word and head.lower() == "d") else head.upper()
                )
                tail_out = _normalize_name_subtoken(tail, is_first_word=True)
                return f"{head_out}{apos}{tail_out}"
    if len(sub) >= 4 and up.startswith("MC") and sub[2].isalpha():
        return "Mc" + sub[2].upper() + sub[3:].lower()
    return sub[0].upper() + sub[1:].lower()


def normalize_driver_name(name: str) -> str:
    """Normalize driver name casing across Jolpica, OpenF1, FIA PDFs, and exports.

    Examples:
      "Lando NORRIS" -> "Lando Norris"
      "Nyck DE VRIES" -> "Nyck de Vries"
      "Giedo VAN DER GARDE" -> "Giedo van der Garde"
      "Bruce MCLAREN" -> "Bruce McLaren"
      "ZHOU Guanyu" -> "Zhou Guanyu"
    Preserves short standalone uppercase tokens (<=3 alpha chars like "VER", "FIA").
    """
    raw = " ".join(str(name or "").split())
    if not raw:
        return ""
    words = raw.split(" ")
    if len(words) == 1:
        alpha = [ch for ch in raw if ch.isalpha()]
        if alpha and all(ch.isupper() for ch in alpha) and len(alpha) <= 3:
            return raw
    out_words: list[str] = []
    for idx, word in enumerate(words):
        if "-" in word:
            parts = word.split("-")
            norm_parts = [
                _normalize_name_subtoken(p, is_first_word=(idx == 0 and p_idx == 0))
                for p_idx, p in enumerate(parts)
            ]
            out_words.append("-".join(norm_parts))
        else:
            out_words.append(_normalize_name_subtoken(word, is_first_word=(idx == 0)))
    return " ".join(out_words)
