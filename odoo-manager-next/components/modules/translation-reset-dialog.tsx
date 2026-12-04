"use client";

import { type Dispatch, type SetStateAction, useState } from "react";
import { Languages, TriangleAlert } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Notice } from "@/components/common/notice";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type TranslationResetDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  pendingTranslationResetModules: string[];
  selectedDatabaseOrNotify: (action: string) => string;
  selectedDb: string;
  selectedProject: Project | undefined;
  setPendingTranslationResetModules: Dispatch<SetStateAction<string[]>>;
};

export function TranslationResetDialog({
  canUseDb,
  createJob,
  loading,
  pendingTranslationResetModules,
  selectedDatabaseOrNotify,
  selectedDb,
  selectedProject,
  setPendingTranslationResetModules,
}: TranslationResetDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  const count = pendingTranslationResetModules.length;

  async function confirmTranslationReset() {
    const db = selectedDatabaseOrNotify("la réinitialisation des traductions");
    if (!db || !selectedProject || !count) return;
    // Un second clic pendant l'envoi relancerait la même réinitialisation.
    setSubmitting(true);
    try {
      const job = await createJob("reset_module_translations", {
        project: selectedProject.name,
        db,
        modules: pendingTranslationResetModules.join(","),
      });
      if (job) setPendingTranslationResetModules([]);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog
      open={count > 0}
      onOpenChange={(open) => {
        if (!open && !submitting) setPendingTranslationResetModules([]);
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Réinitialiser les traductions {count > 1 ? `de ${count} modules` : "d’un module"}</DialogTitle>
          <DialogDescription>
            Les traductions de ces modules sont rechargées sur {selectedDb || "la base sélectionnée"} depuis celles
            fournies avec le code.
          </DialogDescription>
        </DialogHeader>
        <Notice tone="warning" icon={TriangleAlert} title="Ce qui sera perdu">
          Les traductions modifiées à la main dans Odoo pour ces modules.
        </Notice>
        <div className="max-h-52 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {pendingTranslationResetModules.map((name) => (
            <div key={name}>{name}</div>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => setPendingTranslationResetModules([])}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={!canUseDb || loading || submitting}
            onClick={confirmTranslationReset}
          >
            <Languages className="h-4 w-4" />
            {submitting ? "Réinitialisation…" : `Réinitialiser (${count})`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
