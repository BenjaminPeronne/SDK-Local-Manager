/** Contrôles immédiats alignés sur validate_new_db ; le serveur revérifie au lancement. */
export function databaseNameError(name: string, existing: readonly string[] = []): string {
  if (!name) return "Saisis un nom pour la nouvelle base.";
  if (/[\x00-\x1f\x7f]/.test(name)) return "Le nom contient un caractère de contrôle interdit.";
  if (new TextEncoder().encode(name).length > 63) return "Le nom dépasse 63 octets ; raccourcis-le.";
  if (name === "." || name === "..") return "Ce nom ne peut pas être utilisé pour une base.";
  if (name !== name.trim() || /[/\\]/.test(name))
    return "Retire les espaces aux extrémités et les barres obliques du nom.";
  if (existing.includes(name)) return "Une base de ce nom figure déjà dans le projet.";
  return "";
}

/**
 * Nom proposé pour la base restaurée depuis un fichier : celui de la base sauvegardée, sans l'extension
 * ni l'horodatage qu'Odoo ajoute (client_2026-11-30_10-20-30.zip → client). Une base du même nom existe
 * déjà dans le projet : « _copie », puis un numéro.
 */
export function databaseNameFromBackupFile(filename: string, existing: readonly string[] = []): string {
  const base =
    filename
      .replace(/\.(zip|dump|sql)$/i, "")
      .split("__")[0]
      .replace(/[_-]\d{4}-\d{2}-\d{2}([_T-]\d{2}[-:]\d{2}([-:]\d{2})?)?$/, "")
      .replace(/[^\p{L}\p{N}_]+/gu, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 50) || "base_restauree";
  if (!existing.includes(base)) return base;
  for (let index = 1; ; index += 1) {
    const candidate = index === 1 ? `${base}_copie` : `${base}_copie${index}`;
    if (!existing.includes(candidate)) return candidate;
  }
}
