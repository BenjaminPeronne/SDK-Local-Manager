// Le serveur envoie l'échec en une phrase : origine, code de sortie, erreur brute d'Odoo et cause
// probable à la suite. On la découpe pour n'afficher d'emblée que l'erreur lisible et la cause.
export type JobErrorParts = {
  source: "odoo" | "manager" | null;
  summary: string;
  cause: string;
  // Message complet, seulement quand le résumé en a retiré quelque chose (code de sortie, classe Python).
  detail: string;
};

const SOURCE_PREFIXES = [
  { pattern: /^Erreur d['’]Odoo \([^)]*\)\s*:\s*/, source: "odoo" },
  { pattern: /^Erreur du gestionnaire\s*:\s*/, source: "manager" },
] as const;

export function splitJobError(message: string): JobErrorParts {
  const full = message.trim();
  let rest = full;
  let source: JobErrorParts["source"] = null;
  for (const prefix of SOURCE_PREFIXES) {
    const match = rest.match(prefix.pattern);
    if (match) {
      source = prefix.source;
      rest = rest.slice(match[0].length);
      break;
    }
  }
  const causeAt = rest.search(/Cause probable\s*:/);
  const cause = causeAt >= 0 ? rest.slice(causeAt).trim() : "";
  if (causeAt >= 0) rest = rest.slice(0, causeAt).trim();

  const odooAt = rest.search(/Dernière erreur Odoo\s*:/);
  if (odooAt < 0) return { source, summary: rest, cause, detail: "" };
  const summary = rest
    .slice(odooAt)
    .replace(/^Dernière erreur Odoo\s*:\s*/, "")
    .replace(/^[\w.]*(?:Error|Exception|Warning)\s*:\s*/, "")
    .trim();
  return { source, summary: summary || rest, cause, detail: full };
}
