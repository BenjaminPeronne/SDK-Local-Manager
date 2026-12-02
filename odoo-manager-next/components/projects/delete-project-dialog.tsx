"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

type DeleteProjectDialogProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedProject: Project | undefined;
};

export function DeleteProjectDialog({ createJob, onOpenChange, open, selectedProject }: DeleteProjectDialogProps) {
  const [deleteConfirm, setDeleteConfirm] = useState("");
  const [submitting, setSubmitting] = useState(false);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Supprimer {selectedProject?.name.toUpperCase()}</DialogTitle>
          <DialogDescription>
            Le projet part dans la corbeille : tu peux le récupérer pendant 30 jours depuis Paramètres, section Espace
            disque. Ensuite, il est supprimé définitivement. Saisis le nom du projet pour confirmer.
          </DialogDescription>
        </DialogHeader>
        <Input
          value={deleteConfirm}
          onChange={(event) => setDeleteConfirm(event.target.value)}
          placeholder={selectedProject?.name.toUpperCase()}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
        />
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={
              !selectedProject ||
              deleteConfirm.trim().toLowerCase() !== selectedProject.name.toLowerCase() ||
              submitting
            }
            onClick={async () => {
              // Un second clic pendant l'envoi lancerait une deuxième suppression, vouée à échouer.
              setSubmitting(true);
              try {
                await createJob("delete_project", { project: selectedProject?.name });
                setDeleteConfirm("");
                onOpenChange(false);
              } finally {
                setSubmitting(false);
              }
            }}
          >
            <Trash2 className="h-4 w-4" />
            Supprimer
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
