"use client";

import { useEffect, useState } from "react";
import { Trash2, TriangleAlert } from "lucide-react";
import type { Project } from "@/lib/types";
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
import { Input } from "@/components/ui/input";

export function DropDatabaseDialog({
  open,
  onOpenChange,
  project,
  databases,
  disabled,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  project?: Project;
  databases: readonly string[];
  disabled: boolean;
  onSubmit: () => Promise<void>;
}) {
  const [confirm, setConfirm] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const multiple = databases.length > 1;
  const confirmation = multiple ? "SUPPRIMER" : (databases[0] ?? "");
  const mismatch = confirm !== "" && confirm !== confirmation;

  useEffect(() => {
    if (!open) setConfirm("");
  }, [open]);

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Supprimer {multiple ? `${databases.length} bases` : databases[0] || "la base"}</DialogTitle>
          <DialogDescription>
            {project ? `Projet : ${project.name}. ` : ""}
            {multiple
              ? "Les bases ci-dessous et leurs fichiers joints sont supprimés."
              : "La base et ses fichiers joints sont supprimés, même si Odoo n’arrive pas à l’ouvrir."}
          </DialogDescription>
        </DialogHeader>
        {multiple && (
          <ul className="max-h-40 shrink-0 list-disc space-y-1 overflow-y-auto rounded-md border py-2 pl-7 pr-3 text-sm">
            {databases.map((database) => (
              <li key={database} className="break-all">
                {database}
              </li>
            ))}
          </ul>
        )}
        <Notice tone="danger" icon={TriangleAlert} title="Ce qui sera perdu">
          {multiple ? "Ces bases" : "Cette base"} et {multiple ? "leurs" : "ses"} fichiers joints, sans retour possible.
          Fais une sauvegarde avant si tu en as besoin.
        </Notice>
        <label className="grid gap-1.5 text-sm font-medium">
          <span>
            Pour confirmer, écris <span className="break-all font-mono">{confirmation}</span>
          </span>
          <Input
            value={confirm}
            onChange={(event) => setConfirm(event.target.value)}
            placeholder={confirmation}
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            autoFocus
            disabled={submitting}
            aria-invalid={mismatch}
            aria-describedby="drop-database-mismatch"
          />
          <span id="drop-database-mismatch" className="text-xs font-normal text-muted-foreground">
            {mismatch ? (multiple ? "Le mot ne correspond pas encore." : "Le nom ne correspond pas encore.") : ""}
          </span>
        </label>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={disabled || submitting || !confirmation || confirm !== confirmation}
            onClick={async () => {
              // Un second clic pendant l'envoi lancerait une deuxième suppression.
              setSubmitting(true);
              try {
                await onSubmit();
              } finally {
                setSubmitting(false);
              }
            }}
          >
            <Trash2 className="h-4 w-4" />
            {submitting ? "Suppression…" : multiple ? `Supprimer les ${databases.length} bases` : "Supprimer la base"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
