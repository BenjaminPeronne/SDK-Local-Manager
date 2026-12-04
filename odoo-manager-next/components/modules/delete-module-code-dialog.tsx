"use client";

import { type Dispatch, type SetStateAction, useState } from "react";
import { Trash2, TriangleAlert } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Notice } from "@/components/common/notice";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type DeleteModuleCodeDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  deleteCodeUninstallFirst: boolean;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  pendingDeleteCodeModules: string[];
  refreshModules: () => Promise<void>;
  schedule: (callback: () => void | Promise<void>, delay: number) => void;
  selectedDb: string;
  selectedProject: Project | undefined;
  setDeleteCodeUninstallFirst: Dispatch<SetStateAction<boolean>>;
  setPendingDeleteCodeModules: Dispatch<SetStateAction<string[]>>;
  setSelectedModules: Dispatch<SetStateAction<Set<string>>>;
};

export function DeleteModuleCodeDialog({
  canUseDb,
  createJob,
  deleteCodeUninstallFirst,
  loading,
  onOpenChange,
  open,
  pendingDeleteCodeModules,
  refreshModules,
  schedule,
  selectedDb,
  selectedProject,
  setDeleteCodeUninstallFirst,
  setPendingDeleteCodeModules,
  setSelectedModules,
}: DeleteModuleCodeDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  const count = pendingDeleteCodeModules.length;

  async function confirmDeleteCode() {
    if (!selectedProject || !count) return;
    // Un second clic pendant l'envoi lancerait une deuxième suppression.
    setSubmitting(true);
    let job: Job | null;
    try {
      job = await createJob("delete_module_code", {
        project: selectedProject.name,
        db: deleteCodeUninstallFirst ? selectedDb : "",
        modules: pendingDeleteCodeModules.join(","),
        uninstall_first: deleteCodeUninstallFirst,
      });
    } finally {
      setSubmitting(false);
    }
    if (job) {
      onOpenChange(false);
      setPendingDeleteCodeModules([]);
      setSelectedModules(new Set());
      schedule(refreshModules, 2500);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Supprimer le code {count > 1 ? `de ${count} modules` : "d’un module"}</DialogTitle>
          <DialogDescription>
            Le code de ces modules est retiré du dossier du projet. Les autres modules ne changent pas.
          </DialogDescription>
        </DialogHeader>
        <Notice tone="danger" icon={TriangleAlert} title="Ce qui sera perdu">
          Le code supprimé ne peut pas être récupéré depuis l’application.
        </Notice>
        <div className="max-h-52 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {pendingDeleteCodeModules.map((name) => (
            <div key={name}>{name}</div>
          ))}
        </div>
        <label className="flex items-start gap-2 rounded-md border bg-muted/40 p-3 text-sm">
          <Checkbox
            className="mt-1"
            checked={deleteCodeUninstallFirst}
            disabled={!canUseDb || submitting}
            onCheckedChange={(checked) => setDeleteCodeUninstallFirst(checked === true)}
          />
          <span>
            <span className="block font-medium">Désinstaller d’abord de la base</span>
            <span className="block text-xs text-muted-foreground">
              Conseillé si le module est encore installé : la base ne cherchera plus un code absent. Ses données dans la
              base sont alors effacées.
            </span>
          </span>
        </label>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            variant="destructive"
            data-dialog-submit
            disabled={!count || loading || submitting}
            onClick={confirmDeleteCode}
          >
            <Trash2 className="h-4 w-4" />
            {submitting ? "Suppression…" : `Supprimer le code (${count})`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
