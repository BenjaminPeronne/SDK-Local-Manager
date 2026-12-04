"use client";

import { useState } from "react";
import { KeyRound, TriangleAlert } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/common/notice";
import { DefaultPasswordInput } from "@/components/common/default-password-input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { DEFAULT_ADMIN_PASSWORD } from "@/lib/odoo-defaults";

type AdminPasswordDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedDatabaseOrNotify: (action: string) => string;
  selectedDb: string;
  selectedProject: Project | undefined;
};

export function AdminPasswordDialog({
  canUseDb,
  createJob,
  loading,
  onOpenChange,
  open,
  selectedDatabaseOrNotify,
  selectedDb,
  selectedProject,
}: AdminPasswordDialogProps) {
  const [adminPassword, setAdminPassword] = useState(DEFAULT_ADMIN_PASSWORD);
  const [submitting, setSubmitting] = useState(false);
  async function confirmAdminPasswordReset() {
    const db = selectedDatabaseOrNotify("la réinitialisation du mot de passe admin");
    if (!db || !selectedProject || !adminPassword.trim()) return;
    // Un second clic pendant l'envoi relancerait la même modification.
    setSubmitting(true);
    try {
      const job = await createJob("reset_admin_password", {
        project: selectedProject.name,
        db,
        password: adminPassword,
      });
      if (job) onOpenChange(false);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Modifier le mot de passe administrateur · {selectedDb || "base"}</DialogTitle>
          <DialogDescription>
            Remplace le mot de passe du compte administrateur et le réactive si besoin. Odoo sera arrêté brièvement.
            L’identifiant de connexion est affiché dans le journal de l’action.
          </DialogDescription>
        </DialogHeader>
        <label className="grid gap-1.5 text-sm font-medium">
          Nouveau mot de passe
          <DefaultPasswordInput
            value={adminPassword}
            onChange={setAdminPassword}
            defaultValue={DEFAULT_ADMIN_PASSWORD}
            defaultHint="Mot de passe habituel des bases locales."
            disabled={submitting}
          />
        </label>
        <Notice tone="warning" icon={TriangleAlert} title="Ce qui sera perdu">
          L’ancien mot de passe administrateur. À utiliser uniquement sur une copie locale ou une base de test.
        </Notice>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            disabled={!canUseDb || loading || submitting || !adminPassword.trim()}
            onClick={confirmAdminPasswordReset}
          >
            <KeyRound className="h-4 w-4" />
            {submitting ? "Modification…" : "Modifier le mot de passe"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
