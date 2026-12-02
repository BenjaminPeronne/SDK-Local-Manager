"use client";

import { useEffect, useState } from "react";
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
  const [color, setColor] = useState(initialColor);
  useEffect(() => {
    if (open) {
      setName(initialName);
      setColor(initialColor);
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
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label className="flex items-center gap-3 text-sm font-medium">
            Couleur du dossier
            <Input
              type="color"
              value={color || "#e07a2e"}
              onChange={(event) => setColor(event.target.value)}
              className="h-9 w-12 cursor-pointer p-1"
            />
          </label>
          {color && (
            <Button type="button" size="sm" variant="ghost" onClick={() => setColor(undefined)}>
              Couleur par défaut
            </Button>
          )}
        </div>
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
