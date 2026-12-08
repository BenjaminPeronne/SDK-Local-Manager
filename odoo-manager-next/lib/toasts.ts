import type { Toast } from "./types.ts";

// Au-delà, les plus anciens partent : une rafale d'erreurs ne doit pas couvrir l'écran.
const MAX_VISIBLE_TOASTS = 4;

/**
 * Ajoute une notification. Même clé : elle remplace l'ancienne à sa place (le lancement d'une
 * action devient sa fin). Même message : un seul toast, avec le compte.
 */
export function addToast(current: Toast[], next: Omit<Toast, "count">): Toast[] {
  const replaced = next.key ? current.find((toast) => toast.key === next.key) : undefined;
  if (replaced) return current.map((toast) => (toast === replaced ? { ...next, id: toast.id } : toast));
  const repeated = current.find((toast) => toast.kind === next.kind && toast.message === next.message);
  if (repeated) {
    return current.map((toast) =>
      toast === repeated
        ? { ...toast, count: (toast.count ?? 1) + 1, shownAt: next.shownAt, action: next.action ?? toast.action }
        : toast,
    );
  }
  return [...current, next].slice(-MAX_VISIBLE_TOASTS);
}
