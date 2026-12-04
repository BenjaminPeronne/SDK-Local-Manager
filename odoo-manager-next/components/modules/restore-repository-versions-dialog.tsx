"use client";

import { useState } from "react";
import { TriangleAlert, Undo2 } from "lucide-react";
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

/** Confirme le retour à la version du dépôt : la copie importée cesse d'être utilisée. */
export function RestoreRepositoryVersionsDialog({
  modules,
  onCancel,
  onSubmit,
}: {
  modules: string[];
  onCancel: () => void;
  onSubmit: () => Promise<void>;
}) {
  const [submitting, setSubmitting] = useState(false);
  const count = modules.length;

  return (
    <Dialog open={count > 0} onOpenChange={(open) => !open && !submitting && onCancel()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Revenir à la version du dépôt{count > 1 ? ` pour ${count} modules` : ""}</DialogTitle>
          <DialogDescription>
            Le projet utilise de nouveau la version du dépôt d’origine à la place de la copie importée.
          </DialogDescription>
        </DialogHeader>
        <Notice tone="warning" icon={TriangleAlert} title="Ce qui ne sera plus utilisé">
          La copie importée de ces modules. Elle est mise de côté, pas effacée.
        </Notice>
        <div className="max-h-52 overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {modules.map((name) => (
            <div key={name}>{name}</div>
          ))}
        </div>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={onCancel}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            disabled={submitting}
            onClick={async () => {
              // Un second clic pendant l'envoi relancerait le même retour.
              setSubmitting(true);
              try {
                await onSubmit();
              } finally {
                setSubmitting(false);
              }
            }}
          >
            <Undo2 className="h-4 w-4" />
            {submitting ? "Retour en cours…" : "Revenir à la version du dépôt"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
