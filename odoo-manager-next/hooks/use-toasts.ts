"use client";

import { useCallback, useRef, useState } from "react";
import { API_BASE } from "@/lib/api";
import { apiTokenHeaders } from "@/lib/browser-token";
import { addToast } from "@/lib/toasts";
import type { Toast, ToastAction } from "@/lib/types";

export type PushToast = (
  kind: Toast["kind"],
  message: string,
  options?: { action?: ToastAction; key?: string },
) => void;

/**
 * Notifications éphémères ; les erreurs sont aussi remontées au journal du backend.
 *
 * Leur disparition est gérée par la pile affichée (pause au survol) : ce hook ne tient que la liste.
 */
export function useToasts() {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const toastId = useRef(1);

  const dismissToast = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id));
  }, []);

  const pushToast = useCallback<PushToast>((kind, message, options) => {
    const toast = { id: toastId.current++, kind, message, shownAt: Date.now(), ...options };
    setToasts((current) => addToast(current, toast));
    if (kind === "error") {
      void fetch(`${API_BASE}/api/errors/report`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...apiTokenHeaders() },
        body: JSON.stringify({ message }),
      }).catch(() => undefined);
    }
  }, []);

  return { toasts, pushToast, dismissToast };
}
