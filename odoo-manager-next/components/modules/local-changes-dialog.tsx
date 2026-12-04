"use client";

import { Archive, Loader2, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

/** Choix envoyé au serveur (voir LOCAL_CHANGES_CHOICES) : mettre de côté ou effacer. */
export type LocalChangesChoice = "stash" | "discard";

/**
 * Le dossier du dépôt contient des fichiers modifiés à la main, pas encore enregistrés : avant de changer
 * de branche ou de mettre à jour, l'utilisateur choisit de les garder de côté ou de les effacer.
 */
export function LocalChangesDialog({
  open,
  onOpenChange,
  repositoryName,
  files,
  submitting,
  onChoose,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  repositoryName: string;
  files: string[];
  submitting: boolean;
  onChoose: (choice: LocalChangesChoice) => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Des fichiers ont été modifiés dans {repositoryName}</DialogTitle>
          <DialogDescription>
            {files.length === 1 ? "Un fichier a été changé" : `${files.length} fichiers ont été changés`} dans ce
            dossier sans être enregistrés. Pour continuer, choisis ce qu’on en fait.
          </DialogDescription>
        </DialogHeader>
        <details className="rounded-md border bg-muted/40 px-3 py-2 text-sm">
          <summary className="cursor-pointer text-muted-foreground">Voir les fichiers concernés</summary>
          <ul className="mt-2 grid max-h-40 gap-1 overflow-y-auto font-mono text-xs">
            {files.map((file) => (
              <li key={file} className="break-all">
                {file}
              </li>
            ))}
          </ul>
        </details>
        <ul className="grid gap-2 text-sm">
          <li className="flex items-start gap-3">
            <Archive className="mt-0.5 h-4 w-4 shrink-0 text-primary" aria-hidden="true" />
            <span>
              <span className="font-medium">Les garder de côté (conseillé) :</span>{" "}
              <span className="text-muted-foreground">
                tes changements sont rangés à part, rien n’est perdu : tu pourras les récupérer plus tard.
              </span>
            </span>
          </li>
          <li className="flex items-start gap-3">
            <Trash2 className="mt-0.5 h-4 w-4 shrink-0 text-destructive" aria-hidden="true" />
            <span>
              <span className="font-medium">Les effacer :</span>{" "}
              <span className="text-muted-foreground">
                les fichiers reviennent à leur dernière version enregistrée. Tes changements seront perdus pour de bon.
              </span>
            </span>
          </li>
        </ul>
        <DialogFooter>
          <Button variant="outline" className="sm:mr-auto" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            variant="outline"
            className="text-destructive"
            disabled={submitting}
            onClick={() => onChoose("discard")}
          >
            <Trash2 className="h-4 w-4" />
            Les effacer
          </Button>
          <Button data-dialog-submit disabled={submitting} onClick={() => onChoose("stash")}>
            {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Archive className="h-4 w-4" />}
            {submitting ? "En cours…" : "Les garder de côté"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
