"use client";

import { useEffect, useState } from "react";
import { Check, Folder, Pipette } from "lucide-react";
import { cn } from "@/lib/utils";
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

// L'orange est la couleur par défaut des sections : sans valeur enregistrée, la section reste orange.
const DEFAULT_FOLDER_COLOR = "#df752c";
const FOLDER_COLORS = [
  { label: "Orange", value: undefined },
  { label: "Rouge", value: "#dc4c50" },
  { label: "Jaune", value: "#ad7909" },
  { label: "Vert", value: "#298754" },
  { label: "Turquoise", value: "#128587" },
  { label: "Bleu", value: "#327acf" },
  { label: "Indigo", value: "#5e63c8" },
  { label: "Violet", value: "#9761c7" },
  { label: "Rose", value: "#cc598c" },
] as const;

/** Un orange enregistré explicitement revient à la couleur par défaut : une seule pastille orange. */
function storedColor(value?: string) {
  const color = value?.toLowerCase();
  return color === DEFAULT_FOLDER_COLOR ? undefined : color;
}

/** Nom d'une section de la liste des projets : création (avec un projet à y ranger) ou renommage. */
export function ProjectSectionDialog({
  open,
  onOpenChange,
  initialName,
  initialColor,
  project,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Nom actuel quand on renomme ; vide pour une nouvelle section. */
  initialName: string;
  initialColor?: string;
  /** Projet rangé dans la nouvelle section dès sa création. */
  project?: string;
  onSubmit: (name: string, color?: string) => void;
}) {
  const [name, setName] = useState(initialName);
  const [color, setColor] = useState(storedColor(initialColor));
  useEffect(() => {
    if (open) {
      setName(initialName);
      setColor(storedColor(initialColor));
    }
  }, [open, initialName, initialColor]);
  const renaming = Boolean(initialName);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>{renaming ? "Modifier la section" : "Nouvelle section"}</DialogTitle>
          <DialogDescription>
            {project
              ? `${project} sera rangé dans cette section.`
              : "Les sections regroupent les projets dans la liste et se replient d’un clic."}
          </DialogDescription>
        </DialogHeader>
        <label className="grid gap-1.5 text-sm font-medium">
          Nom de la section
          <Input
            autoFocus
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="Clients, Formations…"
            maxLength={60}
            autoComplete="off"
          />
        </label>
        <fieldset className="space-y-3">
          <legend className="mb-1 text-sm font-medium">Couleur de la section</legend>
          <div className="flex items-center gap-2 rounded-lg border bg-muted/40 px-3 py-2">
            <Folder className="h-5 w-5 shrink-0 text-primary" style={{ color }} aria-hidden="true" />
            <span className="min-w-0 flex-1 truncate text-sm font-semibold">
              {name.trim() || "Aperçu de la section"}
            </span>
          </div>
          <div className="grid grid-cols-9 gap-2" role="group" aria-label="Palette de la section">
            {FOLDER_COLORS.map(({ label, value }) => (
              <button
                type="button"
                key={label}
                aria-label={label}
                aria-pressed={color === value}
                title={label}
                className={cn(
                  "relative flex h-10 items-center justify-center rounded-lg border bg-card hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                  color === value && "border-primary ring-1 ring-primary",
                )}
                onClick={() => setColor(value)}
              >
                <span
                  className="h-5 w-5 rounded-full"
                  style={{ backgroundColor: value ?? DEFAULT_FOLDER_COLOR }}
                  aria-hidden="true"
                />
                {color === value && (
                  <Check
                    className="absolute right-0.5 top-0.5 h-3 w-3 rounded-sm bg-card text-foreground"
                    aria-hidden="true"
                  />
                )}
              </button>
            ))}
          </div>
          <label className="relative inline-flex cursor-pointer items-center gap-2 rounded-md border px-3 py-1.5 text-sm font-medium hover:bg-hover focus-within:ring-2 focus-within:ring-ring">
            <Pipette className="h-4 w-4" aria-hidden="true" />
            Couleur personnalisée
            {color && !FOLDER_COLORS.some(({ value }) => value === color) && (
              <span className="font-mono text-xs text-muted-foreground">{color.toUpperCase()}</span>
            )}
            <input
              type="color"
              value={color || DEFAULT_FOLDER_COLOR}
              onChange={(event) => setColor(event.target.value)}
              className="absolute inset-0 h-full w-full cursor-pointer opacity-0"
            />
          </label>
        </fieldset>
        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Annuler
          </Button>
          <Button
            data-dialog-submit
            disabled={!name.trim()}
            onClick={() => {
              onSubmit(name.trim(), color);
              onOpenChange(false);
            }}
          >
            {renaming ? "Enregistrer" : "Créer"}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
