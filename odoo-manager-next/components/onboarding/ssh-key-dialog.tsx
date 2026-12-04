"use client";

import { type Dispatch, type SetStateAction, useState } from "react";
import { AlertTriangle, Copy, ExternalLink, KeyRound, Loader2, RefreshCcw } from "lucide-react";
import { api } from "@/lib/api";
import type { ProjectCreationPrerequisites, SshPublicKey, Toast } from "@/lib/types";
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
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

type SshKeyDialogProps = {
  creationPrerequisites: ProjectCreationPrerequisites | null;
  provider: "gitlab" | "github";
  loadCreationPrerequisites: () => Promise<ProjectCreationPrerequisites | null>;
  loadSshKeys: () => Promise<SshPublicKey[]>;
  onOpenChange: (open: boolean) => void;
  open: boolean;
  openUrl: (url?: string) => Promise<void>;
  pushToast: (kind: Toast["kind"], message: string) => void;
  selectedSshKey: SshPublicKey;
  selectedSshKeyName: string;
  setSelectedSshKeyName: Dispatch<SetStateAction<string>>;
  setSshComment: Dispatch<SetStateAction<string>>;
  setSshKeyBackup: Dispatch<SetStateAction<string>>;
  setSshRegenerateConfirmed: Dispatch<SetStateAction<boolean>>;
  setSshRegenerateMode: Dispatch<SetStateAction<boolean>>;
  sshComment: string;
  sshKeyBackup: string;
  sshKeys: SshPublicKey[];
  sshRegenerateConfirmed: boolean;
  sshRegenerateMode: boolean;
  startSshKeyRegeneration: (keys?: SshPublicKey[]) => void;
};

export function SshKeyDialog({
  creationPrerequisites,
  provider,
  loadCreationPrerequisites,
  loadSshKeys,
  onOpenChange,
  open,
  openUrl,
  pushToast,
  selectedSshKey,
  selectedSshKeyName,
  setSelectedSshKeyName,
  setSshComment,
  setSshKeyBackup,
  setSshRegenerateConfirmed,
  setSshRegenerateMode,
  sshComment,
  sshKeyBackup,
  sshKeys,
  sshRegenerateConfirmed,
  sshRegenerateMode,
  startSshKeyRegeneration,
}: SshKeyDialogProps) {
  const [generatingSshKey, setGeneratingSshKey] = useState(false);
  const providerName = provider === "github" ? "GitHub" : "GitLab";
  const keysUrl =
    provider === "github" ? creationPrerequisites?.github_ssh_keys_url : creationPrerequisites?.gitlab_ssh_keys_url;
  async function requestSshKeyGeneration(replace = false) {
    setGeneratingSshKey(true);
    try {
      const key = await api<SshPublicKey & { created: boolean; message: string; backup?: string }>(
        "/api/system/ssh-key/generate",
        {
          method: "POST",
          body: JSON.stringify({ comment: sshComment, replace }),
        },
      );
      pushToast("success", key.message);
      setSshRegenerateMode(false);
      setSshRegenerateConfirmed(false);
      setSshKeyBackup(key.backup || "");
      await loadSshKeys();
      setSelectedSshKeyName(key.name);
      await loadCreationPrerequisites();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de générer la clé.");
    } finally {
      setGeneratingSshKey(false);
    }
  }
  async function copySshPublicKey() {
    const key = sshKeys.find((item) => item.name === selectedSshKeyName);
    if (!key) return;
    try {
      await navigator.clipboard.writeText(key.public_key);
      pushToast("success", "Clé publique copiée.");
    } catch {
      pushToast("error", "Impossible de copier la clé publique.");
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90vh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Clé {providerName}</DialogTitle>
          <DialogDescription>
            Le gestionnaire génère la clé sur cette machine. Seule la clé publique est affichée et peut être copiée.
          </DialogDescription>
        </DialogHeader>
        {sshKeys.length === 0 ? (
          <div className="space-y-4">
            <div className="grid gap-1.5">
              <label className="text-sm font-medium" htmlFor="ssh-key-comment">
                E-mail professionnel ou commentaire
              </label>
              <Input
                id="ssh-key-comment"
                value={sshComment}
                onChange={(event) => setSshComment(event.target.value)}
                placeholder="prenom.nom@sudokeys.com"
                autoComplete="email"
              />
              <p className="text-xs text-muted-foreground">Ce texte sert à identifier la clé sur cet ordinateur.</p>
            </div>
            <Button
              data-dialog-submit
              className="w-full"
              onClick={() => requestSshKeyGeneration()}
              disabled={generatingSshKey}
            >
              {generatingSshKey ? <Loader2 className="h-4 w-4 animate-spin" /> : <KeyRound className="h-4 w-4" />}
              Générer ma clé
            </Button>
          </div>
        ) : sshRegenerateMode ? (
          <div className="space-y-4">
            <Notice tone="warning" icon={AlertTriangle} title="Régénérer la clé">
              <ul className="list-disc space-y-1 pl-4">
                <li>Une nouvelle clé remplace l’actuelle sur cet ordinateur.</li>
                <li>L’ancienne n’est pas supprimée : elle est mise de côté.</li>
                <li>
                  Tant que la nouvelle clé n’est pas ajoutée dans GitLab et GitHub, les accès qui utilisaient l’ancienne
                  peuvent échouer. Mets aussi à jour les autres services concernés.
                </li>
              </ul>
            </Notice>
            <details className="rounded-md border bg-muted/40 p-3 text-xs">
              <summary className="cursor-pointer font-medium">Détails</summary>
              <p className="mt-2 break-all text-muted-foreground">
                Clé remplacée : <code>~/.ssh/id_ed25519</code> · Ancienne clé déplacée dans{" "}
                <code>~/.ssh/odoo-manager-backups</code>
              </p>
            </details>
            <div className="grid gap-1.5">
              <label className="text-sm font-medium" htmlFor="ssh-key-regenerate-comment">
                E-mail professionnel ou commentaire
              </label>
              <Input
                id="ssh-key-regenerate-comment"
                value={sshComment}
                onChange={(event) => setSshComment(event.target.value)}
                placeholder="prenom.nom@sudokeys.com"
                autoComplete="email"
              />
            </div>
            <label className="flex cursor-pointer items-start gap-2 text-sm">
              <Checkbox
                className="mt-0.5"
                checked={sshRegenerateConfirmed}
                onCheckedChange={(checked) => setSshRegenerateConfirmed(checked === true)}
              />
              J’ai compris que je devrai ajouter la nouvelle clé publique aux services concernés.
            </label>
            <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
              <Button variant="outline" onClick={() => setSshRegenerateMode(false)} disabled={generatingSshKey}>
                Annuler
              </Button>
              <Button
                data-dialog-submit
                variant="destructive"
                onClick={() => requestSshKeyGeneration(true)}
                disabled={!sshRegenerateConfirmed || generatingSshKey}
              >
                {generatingSshKey ? <Loader2 className="h-4 w-4 animate-spin" /> : <RefreshCcw className="h-4 w-4" />}
                Régénérer la clé
              </Button>
            </div>
          </div>
        ) : (
          <div className="space-y-4">
            {sshKeyBackup && (
              <div className="rounded-md border border-emerald-300 bg-emerald-50 p-3 text-sm text-emerald-950 dark:border-emerald-800 dark:bg-emerald-950/45 dark:text-emerald-100">
                <div className="font-medium">Nouvelle clé générée</div>
                <p className="mt-1 text-xs leading-5">
                  Copie-la puis ajoute-la dans {providerName}. Pense à retirer l’ancienne clé des services concernés
                  ensuite. L’ancienne clé est conservée sur cet ordinateur.
                </p>
                <details className="mt-2 text-xs">
                  <summary className="cursor-pointer font-medium">Détails</summary>
                  <p className="mt-1 break-all">
                    Ancienne clé conservée dans : <code>{sshKeyBackup}</code>
                  </p>
                </details>
              </div>
            )}
            {sshKeys.length > 1 && (
              <div className="grid gap-1.5">
                <label className="text-sm font-medium" htmlFor="ssh-public-key-select">
                  Clé publique
                </label>
                <Select value={selectedSshKey?.name || ""} onValueChange={setSelectedSshKeyName}>
                  <SelectTrigger id="ssh-public-key-select">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {sshKeys.map((key) => (
                      <SelectItem key={key.name} value={key.name}>
                        {key.name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}
            <div className="grid gap-1.5">
              <label className="text-sm font-medium" htmlFor="ssh-public-key">
                Clé publique à ajouter dans {providerName}
              </label>
              <Textarea
                id="ssh-public-key"
                className="min-h-32 resize-y break-all font-mono text-xs"
                readOnly
                value={selectedSshKey?.public_key || ""}
              />
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <Button variant="outline" onClick={copySshPublicKey} disabled={!selectedSshKey}>
                <Copy className="h-4 w-4" />
                Copier la clé
              </Button>
              <Button onClick={() => openUrl(keysUrl)} disabled={!keysUrl}>
                <ExternalLink className="h-4 w-4" />
                Ouvrir {providerName}
              </Button>
            </div>
            <p className="text-xs leading-5 text-muted-foreground">
              Dans {providerName}, ajoute une nouvelle clé, colle cette valeur dans le champ de la clé, donne-lui un
              titre correspondant à cet ordinateur, puis valide.
            </p>
            <div className="flex flex-col gap-2 border-t pt-4 sm:flex-row sm:items-center sm:justify-between">
              <p className="text-xs text-muted-foreground">Clé compromise, perdue ou à renouveler ?</p>
              <Button variant="outline" onClick={() => startSshKeyRegeneration()} disabled={generatingSshKey}>
                <RefreshCcw className="h-4 w-4" />
                Régénérer la clé
              </Button>
            </div>
            <DialogFooter>
              <Button onClick={() => onOpenChange(false)}>Terminé</Button>
            </DialogFooter>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}
