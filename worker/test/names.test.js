import assert from "node:assert/strict";
import test from "node:test";

import { normalizeDriverName } from "../src/names.js";

test("normalizeDriverName fixes all-caps surnames and preserves particles, Mc..., O'..., and Zhou Guanyu", () => {
  const cases = [
    ["Lando NORRIS", "Lando Norris"],
    ["MAX VERSTAPPEN", "Max Verstappen"],
    ["Liam LAWSON", "Liam Lawson"],
    ["Andrea Kimi ANTONELLI", "Andrea Kimi Antonelli"],
    ["Nyck DE VRIES", "Nyck de Vries"],
    ["Nyck de Vries", "Nyck de Vries"],
    ["NYCK DE VRIES", "Nyck de Vries"],
    ["Giedo VAN DER GARDE", "Giedo van der Garde"],
    ["Pedro DE LA ROSA", "Pedro de la Rosa"],
    ["Bruce MCLAREN", "Bruce McLaren"],
    ["Patricio O'WARD", "Patricio O'Ward"],
    ["Jérôme D'AMBROSIO", "Jérôme d'Ambrosio"],
    ["ZHOU Guanyu", "Zhou Guanyu"],
    ["Zhou GUANYU", "Zhou Guanyu"],
    ["Zhou Guanyu", "Zhou Guanyu"],
    ["Jean-Eric VERGNE", "Jean-Eric Vergne"],
    ["Nico HÜLKENBERG", "Nico Hülkenberg"],
    ["Carlos SAINZ JR.", "Carlos Sainz Jr."],
    ["Car 1", "Car 1"],
    ["VER", "VER"],
    ["FIA", "FIA"],
  ];
  for (const [raw, expected] of cases) {
    assert.equal(normalizeDriverName(raw), expected, `${raw} -> ${expected}`);
  }
});
