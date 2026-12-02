import type { HTMLAttributes, ReactNode } from "react";
import { Bug, FolderOpen, Gauge, HardDrive, KeyRound, Palette, SlidersHorizontal } from "lucide-react";
import { cn } from "@/lib/utils";

export const SETTINGS_SECTIONS = [
  { id: "general", label: "Général", icon: FolderOpen },
  { id: "appearance", label: "Apparence", icon: Palette },
  { id: "accounts", label: "Comptes et accès", icon: KeyRound },
  { id: "advanced", label: "Avancé", icon: SlidersHorizontal },
  { id: "performance", label: "Performances", icon: Gauge },
  { id: "disk", label: "Espace disque", icon: HardDrive },
  { id: "diagnostic", label: "Diagnostic", icon: Bug },
] as const;

export type SettingsSectionId = (typeof SETTINGS_SECTIONS)[number]["id"];

export function SettingsSection({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children: ReactNode;
}) {
  return (
    // Le titre est affiché en grand en haut du panneau des paramètres ; il reste le nom de la région.
    <section aria-label={title} className="grid gap-4">
      <p className="text-sm text-muted-foreground">{description}</p>
      {children}
    </section>
  );
}

export function SettingsGroup({ className, ...props }: HTMLAttributes<HTMLDivElement>) {
  return <div className={cn("grid gap-4 rounded-md border bg-card p-4", className)} {...props} />;
}
