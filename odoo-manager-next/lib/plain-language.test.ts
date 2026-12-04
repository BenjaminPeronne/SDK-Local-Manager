import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";

function sourceFiles(directory: URL): URL[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const url = new URL(entry.name + (entry.isDirectory() ? "/" : ""), directory);
    if (entry.isDirectory()) return sourceFiles(url);
    return entry.name.endsWith(".tsx") ? [url] : [];
  });
}

// Les textes affichés parlent aux chefs de projet : le problème en mots simples, puis l'action.
// Le détail technique reste possible dans un repli « Détails » (<details>), qui n'est pas lu ici.
const JARGON =
  /\b(PostgreSQL|conteneurs?|crons?|SMTP|Mailpit|Traefik|Ed25519|id_ed25519|to upgrade|to remove)\b|~\/\.ssh|\.po\b|-u all/i;

// shortcut: ne lit que le texte entre balises et quelques attributs visibles, pas les chaînes construites
// en JavaScript ; à étendre si du jargon revient par ce chemin.
function visibleTexts(source: string): string[] {
  const withoutDetails = source
    .replace(/<details\b[\s\S]*?<\/details>/g, "")
    .replace(/\/\*[\s\S]*?\*\//g, "")
    .replace(/^\s*\/\/.*$/gm, "");
  // Entre deux chevrons, un morceau de code (génériques, ternaires) contient ces signes ; un texte affiché non.
  const between = [...withoutDetails.matchAll(/>([^<>{}]*[A-Za-zÀ-ÿ][^<>{}]*)</g)]
    .map((match) => match[1])
    .filter((text) => !/=>|&&|\|\||;|=|\?\s*\(/.test(text));
  const attributes = [
    ...withoutDetails.matchAll(/\b(?:title|label|placeholder|aria-label|confirmLabel)="([^"]+)"/g),
  ].map((match) => match[1]);
  return [...between, ...attributes].map((text) => text.replace(/\s+/g, " ").trim()).filter(Boolean);
}

test("visible interface texts avoid technical jargon", () => {
  const files = [new URL("../app/", import.meta.url), new URL("../components/", import.meta.url)].flatMap(sourceFiles);
  const hits = files.flatMap((file) =>
    visibleTexts(readFileSync(file, "utf8"))
      .filter((text) => JARGON.test(text))
      .map((text) => `${file.pathname.split("/odoo-manager-next/")[1]} : ${text}`),
  );
  assert.deepEqual(hits, []);
});
