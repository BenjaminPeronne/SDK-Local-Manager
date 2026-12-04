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
  const expectedName = selectedProject?.name.toUpperCase() ?? "";
  const nameMatches = Boolean(selectedProject) && deleteConfirm.trim().toLowerCase() === expectedName.toLowerCase();
  const mismatchShown = deleteConfirm.trim() !== "" && !nameMatches;
  // Fermeture bloquée pendant l'envoi ; le champ repart vide à chaque ouverture.
  function handleOpenChange(next: boolean) {
    if (!next) {
      if (submitting) return;
      setDeleteConfirm("");
    }
    onOpenChange(next);
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Supprimer {selectedProject?.name.toUpperCase()}</DialogTitle>
          <DialogDescription>
            Le projet part dans la corbeille : tu peux le récupérer pendant 30 jours depuis Paramètres › Espace disque.
            Ensuite, il est supprimé définitivement.
          </DialogDescription>
        </DialogHeader>
        <label htmlFor="delete-project-confirm" className="text-sm font-medium">
          Pour confirmer, écris <span className="font-mono">{expectedName}</span>
        </label>
        <Input
          id="delete-project-confirm"
          autoFocus
          aria-invalid={mismatchShown}
          aria-describedby={mismatchShown ? "delete-project-mismatch" : undefined}
          value={deleteConfirm}
          onChange={(event) => setDeleteConfirm(event.target.value)}
          placeholder={selectedProject?.name.toUpperCase()}
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
        />
        {mismatchShown && (
          <p id="delete-project-mismatch" className="-mt-2 text-sm text-muted-foreground">
            Le nom ne correspond pas encore.
          </p>
        )}
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => handleOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={!nameMatches || submitting}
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
            {submitting ? "Suppression…" : "Supprimer"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
