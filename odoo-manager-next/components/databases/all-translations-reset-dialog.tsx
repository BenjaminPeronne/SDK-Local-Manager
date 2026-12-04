"use client";

import { type Dispatch, type SetStateAction, useState } from "react";
import { Languages, Loader2, TriangleAlert } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Notice } from "@/components/common/notice";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";

type AllTranslationsResetDialogProps = {
  canUseDb: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  selectedDatabaseOrNotify: (action: string) => string;
  selectedDb: string;
  selectedProject: Project | undefined;
  selectedTranslationLanguages: Set<string>;
  setSelectedTranslationLanguages: Dispatch<SetStateAction<Set<string>>>;
  translationLanguages: { code: string; name: string }[] | null;
};

export function AllTranslationsResetDialog({
  canUseDb,
  createJob,
  loading,
  onOpenChange,
  open,
  selectedDatabaseOrNotify,
  selectedDb,
  selectedProject,
  selectedTranslationLanguages,
  setSelectedTranslationLanguages,
  translationLanguages,
}: AllTranslationsResetDialogProps) {
  const [submitting, setSubmitting] = useState(false);
  const count = selectedTranslationLanguages.size;

  async function confirmAllTranslationsReset() {
    const db = selectedDatabaseOrNotify("la réinitialisation des traductions");
    if (!db || !selectedProject || !count) return;
    const allSelected = count === translationLanguages?.length;
    // Un second clic pendant l'envoi relancerait la même réinitialisation.
    setSubmitting(true);
    try {
      const job = await createJob("reset_all_translations", {
        project: selectedProject.name,
        db,
        languages: allSelected ? "" : Array.from(selectedTranslationLanguages).join(","),
      });
      if (job) onOpenChange(false);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !submitting && onOpenChange(next)}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Réinitialiser les traductions · {selectedDb || "base"}</DialogTitle>
          <DialogDescription>
            Recharge les termes de <strong>tous les modules installés</strong> depuis les traductions fournies avec
            chaque module, comme l’option « Écraser les termes existants » de Paramètres › Traductions › Langues. Les
            données et les vues ne sont pas mises à jour. Odoo sera arrêté brièvement.
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-2">
          <div className="text-sm font-medium">Langues</div>
          {translationLanguages === null ? (
            <p className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              Lecture des langues installées…
            </p>
          ) : translationLanguages.length ? (
            <div className="grid gap-2 sm:grid-cols-2">
              {translationLanguages.map((language) => (
                <label
                  key={language.code}
                  className="flex cursor-pointer items-center gap-2 rounded-md border p-2.5 text-sm hover:bg-hover"
                >
                  <Checkbox
                    checked={selectedTranslationLanguages.has(language.code)}
                    disabled={submitting}
                    onCheckedChange={(checked) =>
                      setSelectedTranslationLanguages((current) => {
                        const next = new Set(current);
                        if (checked === true) next.add(language.code);
                        else next.delete(language.code);
                        return next;
                      })
                    }
                  />
                  <span className="min-w-0">
                    <span className="block truncate">{language.name}</span>
                    <span className="block font-mono text-xs text-muted-foreground">{language.code}</span>
                  </span>
                </label>
              ))}
            </div>
          ) : (
            <p className="text-sm text-muted-foreground">Aucune langue active trouvée dans la base.</p>
          )}
        </div>
        <Notice tone="warning" icon={TriangleAlert} title="Ce qui sera perdu">
          Les traductions modifiées à la main dans Odoo, pour les langues cochées.
        </Notice>
        <DialogFooter>
          <Button variant="outline" disabled={submitting} onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            variant="destructive"
            disabled={!canUseDb || loading || submitting || !count}
            onClick={confirmAllTranslationsReset}
          >
            <Languages className="h-4 w-4" />
            {submitting ? "Réinitialisation…" : `Réinitialiser (${count} langue${count > 1 ? "s" : ""})`}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
