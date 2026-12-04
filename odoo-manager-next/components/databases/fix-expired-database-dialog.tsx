"use client";

import { useState } from "react";
import { CalendarClock, TriangleAlert } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Notice } from "@/components/common/notice";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type FixExpiredDatabaseDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedDb: string;
  selectedProject: Project | undefined;
};

export function FixExpiredDatabaseDialog({
  canUseDb,
  createJob,
  loading,
  onOpenChange,
  open,
  selectedDb,
  selectedProject,
}: FixExpiredDatabaseDialogProps) {
  const [submitting, setSubmitting] = useState(false);

  async function confirmFix() {
    // Un second clic pendant l'envoi relancerait la même correction.
    setSubmitting(true);
    try {
      const job = await createJob("fix_expired_database", { project: selectedProject?.name, db: selectedDb });
      if (job) onOpenChange(false);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Corriger l’expiration de {selectedDb || "la base"}</DialogTitle>
          <DialogDescription>
            Le message « Cette base a expiré » disparaît au prochain chargement de la page, pour un an. La base ne
            contacte plus Odoo, ce qui remettrait l’ancienne date. Odoo sera arrêté brièvement. À relancer si la base
            expire à nouveau.
          </DialogDescription>
        </DialogHeader>
        <Notice tone="warning" icon={TriangleAlert} title="Base de test uniquement">
          À utiliser sur une copie locale ou une base de test, jamais sur la production.
        </Notice>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            disabled={!selectedProject || !canUseDb || loading || submitting}
            onClick={confirmFix}
          >
            <CalendarClock className="h-4 w-4" />
            {submitting ? "Correction…" : "Corriger la base"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
