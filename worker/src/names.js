/**
 * Shared driver name casing normaliser (mirrors bot/formatter_base.py:normalize_driver_name).
 *
 * Examples:
 *   "Lando NORRIS" -> "Lando Norris"
 *   "Nyck DE VRIES" -> "Nyck de Vries"
 *   "Giedo VAN DER GARDE" -> "Giedo van der Garde"
 *   "Bruce MCLAREN" -> "Bruce McLaren"
 *   "ZHOU Guanyu" -> "Zhou Guanyu"
 */

const NAME_PARTICLES = new Set([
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
]);

const ROMAN_SUFFIXES = new Set(["II", "III", "IV", "V"]);

function isAlpha(ch) {
  return /\p{L}/u.test(ch);
}

function isUpper(ch) {
  return isAlpha(ch) && ch === ch.toUpperCase() && ch !== ch.toLowerCase();
}

function isLower(ch) {
  return isAlpha(ch) && ch === ch.toLowerCase() && ch !== ch.toUpperCase();
}

function normalizeSubtoken(sub, isFirstWord) {
  if (!sub) return sub;
  const chars = Array.from(sub);
  const alpha = chars.filter(isAlpha);
  if (!alpha.length) return sub;

  const hasUpper = alpha.some(isUpper);
  const hasLower = alpha.some(isLower);
  if (hasUpper && hasLower) return sub;

  const low = sub.toLowerCase();
  if (!hasUpper) {
    if (!isFirstWord && NAME_PARTICLES.has(low)) return low;
    return chars[0].toUpperCase() + chars.slice(1).join("");
  }

  const up = sub.toUpperCase();
  if (ROMAN_SUFFIXES.has(up)) return up;
  if (up === "JR" || up === "JR.") return up.endsWith(".") ? "Jr." : "Jr";
  if (!isFirstWord && NAME_PARTICLES.has(low)) return low;

  for (const apos of ["'", "’"]) {
    const idx = sub.indexOf(apos);
    if (idx === 1 && idx < sub.length - 1) {
      const head = sub.slice(0, 1);
      const tail = sub.slice(2);
      const headOut = !isFirstWord && head.toLowerCase() === "d" ? head.toLowerCase() : head.toUpperCase();
      return `${headOut}${apos}${normalizeSubtoken(tail, true)}`;
    }
  }

  if (chars.length >= 4 && up.startsWith("MC") && isAlpha(chars[2])) {
    return `Mc${chars[2].toUpperCase()}${chars.slice(3).join("").toLowerCase()}`;
  }

  return chars[0].toUpperCase() + chars.slice(1).join("").toLowerCase();
}

export function normalizeDriverName(name) {
  const raw = String(name ?? "").trim().replace(/\s+/g, " ");
  if (!raw) return "";
  const words = raw.split(" ");
  if (words.length === 1) {
    const alpha = Array.from(raw).filter(isAlpha);
    if (alpha.length > 0 && alpha.every(isUpper) && alpha.length <= 3) {
      return raw;
    }
  }
  return words
    .map((word, idx) => {
      if (word.includes("-")) {
        return word
          .split("-")
          .map((part, pIdx) => normalizeSubtoken(part, idx === 0 && pIdx === 0))
          .join("-");
      }
      return normalizeSubtoken(word, idx === 0);
    })
    .join(" ");
}
