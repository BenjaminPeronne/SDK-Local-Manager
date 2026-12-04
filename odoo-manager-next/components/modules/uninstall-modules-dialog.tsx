"use client";

import { type Dispatch, type SetStateAction, useState } from "react";
import { PackageX, TriangleAlert } from "lucide-react";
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

type UninstallModulesDialogProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  pendingUninstallModules: string[];
  refreshModules: () => Promise<void>;
  schedule: (callback: () => void | Promise<void>, delay: number) => void;
  selectedDb: string;
  selectedProject: Project | undefined;
  setPendingUninstallModules: Dispatch<SetStateAction<string[]>>;
  setSelectedModules: Dispatch<SetStateAction<Set<string>>>;
};

export function UninstallModulesDialog({
  createJob,
  loading,
  onOpenChange,
  open,
  pendingUninstallModules,
  refreshModules,
  schedule,
  selectedDb,
  selectedProject,
  setPendingUninstallModules,
  setSelectedModules,
}: UninstallModulesDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  const count = pendingUninstallModules.length;

  async function confirmUninstall() {
    if (!selectedProject || !selectedDb || !count) return;
    // Un second clic pendant l'envoi lancerait une deuxième désinstallation.
    setSubmitting(true);
    let job: Job | null;
    try {
      job = await createJob("uninstall_module", {
        project: selectedProject.name,
        db: selectedDb,
        modules: pendingUninstallModules.join(","),
      });
    } finally {
      setSubmitting(false);
    }
    if (job) {
      onOpenChange(false);
      setPendingUninstallModules([]);
      setSelectedModules(new Set());
      schedule(refreshModules, 2500);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Désinstaller {count > 1 ? `${count} modules` : "1 module"}</DialogTitle>
          <DialogDescription>
            Les modules sont retirés de la base {selectedDb || "sélectionnée"}. Leur code reste dans le projet.
          </DialogDescription>
        </DialogHeader>
        <Notice tone="danger" icon={TriangleAlert} title="Ce qui sera perdu">
          Les données créées par ces modules dans la base sont effacées.
        </Notice>
        <div className="max-h-52 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {pendingUninstallModules.map((name) => (
            <div key={name}>{name}</div>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            variant="destructive"
            data-dialog-submit
            disabled={!count || loading || submitting}
            onClick={confirmUninstall}
          >
            <PackageX className="h-4 w-4" />
            {submitting ? "Désinstallation…" : `Désinstaller (${count})`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
