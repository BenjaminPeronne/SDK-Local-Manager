"use client";

import { useState } from "react";
import { TriangleAlert, UserCheck } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Notice } from "@/components/common/notice";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

type TestUserDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedDatabaseOrNotify: (action: string) => string;
  selectedDb: string;
  selectedProject: Project | undefined;
};

export function TestUserDialog({
  canUseDb,
  createJob,
  loading,
  onOpenChange,
  open,
  selectedDatabaseOrNotify,
  selectedDb,
  selectedProject,
}: TestUserDialogProps) {
  const [login, setLogin] = useState("recette");
  const [withSettings, setWithSettings] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const trimmedLogin = login.trim();

  async function confirmTestUser() {
    const db = selectedDatabaseOrNotify("la création de l’utilisateur de recette");
    if (!db || !selectedProject || !trimmedLogin) return;
    // Un second clic pendant l'envoi relancerait la même création.
    setSubmitting(true);
    try {
      const job = await createJob("create_test_user", {
        project: selectedProject.name,
        db,
        login: trimmedLogin,
        with_settings: withSettings,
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
          <DialogTitle>Créer un utilisateur de recette · {selectedDb || "base"}</DialogTitle>
          <DialogDescription>
            Crée un compte qui a tous les droits sur les applications installées, sauf les Ressources humaines : fiches
            employés, paie, congés, recrutement, notes de frais. Si le compte existe déjà, ses droits sont remis à jour.
            Odoo sera arrêté brièvement. Le détail des droits donnés s’affiche dans le suivi de la tâche.
          </DialogDescription>
        </DialogHeader>
        <label className="block space-y-2 text-sm">
          <span>Identifiant</span>
          <Input
            value={login}
            autoComplete="off"
            maxLength={64}
            disabled={submitting}
            onChange={(event) => setLogin(event.target.value)}
          />
          <span className="block text-xs text-muted-foreground">
            Le mot de passe sera identique : {trimmedLogin || "…"}
          </span>
        </label>
        <label className="flex items-start gap-3 rounded-md border bg-muted/35 p-3 text-sm">
          <Checkbox
            className="mt-0.5"
            checked={withSettings}
            disabled={submitting}
            onCheckedChange={(checked) => setWithSettings(checked === true)}
          />
          <span>
            <span className="block font-medium">Donner accès aux Paramètres</span>
            <span className="mt-0.5 block text-xs text-muted-foreground">
              Permet de régler les applications, mais aussi de modifier les droits des utilisateurs, y compris les siens
              : le compte pourrait alors s’ouvrir les Ressources humaines.
            </span>
          </span>
        </label>
        <Notice tone="warning" icon={TriangleAlert} title="Mot de passe facile à deviner">
          À utiliser uniquement sur une copie locale ou une base de test.
        </Notice>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            disabled={!canUseDb || loading || submitting || !trimmedLogin}
            onClick={confirmTestUser}
          >
            <UserCheck className="h-4 w-4" />
            {submitting ? "Création…" : "Créer ou mettre à jour l’utilisateur"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
