"use client";

import { useState } from "react";
import { ShieldCheck, TriangleAlert } from "lucide-react";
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
import { SimplifiedNeutralizationNotice } from "@/components/databases/simplified-neutralization-notice";

type NeutralizeDatabaseDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedDb: string;
  selectedProject: Project | undefined;
};

export function NeutralizeDatabaseDialog({
  canUseDb,
  createJob,
  loading,
  onOpenChange,
  open,
  selectedDb,
  selectedProject,
}: NeutralizeDatabaseDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Neutraliser {selectedDb || "la base"}</DialogTitle>
          <DialogDescription>
            La base n’envoie plus d’e-mails et ses tâches automatiques s’arrêtent, dont le contrôle d’abonnement. Les
            e-mails restent visibles dans la boîte de test si elle est démarrée. Odoo s’arrête quelques secondes.
          </DialogDescription>
        </DialogHeader>
        <SimplifiedNeutralizationNotice odooVersion={selectedProject?.odoo_version} />
        <Notice tone="warning" icon={TriangleAlert} title="Ce qui sera perdu">
          Les réglages d’envoi et de réception des e-mails, sans retour automatique. À faire seulement sur une copie
          locale ou une base de test, jamais sur la production.
        </Notice>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={!selectedProject || !canUseDb || loading || submitting}
            onClick={async () => {
              // Un second clic pendant l'envoi relancerait la neutralisation.
              setSubmitting(true);
              let job: Job | null;
              try {
                job = await createJob("neutralize_database", {
                  project: selectedProject?.name,
                  db: selectedDb,
                });
              } finally {
                setSubmitting(false);
              }
              if (job) onOpenChange(false);
            }}
          >
            <ShieldCheck className="h-4 w-4" />
            {submitting ? "Neutralisation…" : "Neutraliser la base"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
