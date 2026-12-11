"use client";

import { useState, type Dispatch, type ReactNode, type SetStateAction } from "react";
import { CloudDownload, ExternalLink, FolderOpen, Save, Trash2 } from "lucide-react";
import type { Job, Project } from "@/lib/types";
import { Button } from "@/components/ui/button";
import { TabsContent } from "@/components/ui/tabs";
import { RefinedPanel, RefinedRow, RefinedSectionHeader } from "@/components/common/refined-layout";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";

// Versions pour lesquelles Odoo fixe ses outils ; « image » garde celle livrée avec Odoo.
const PYTHON_VERSIONS = ["3.10", "3.12"];

type ProjectSettingsTabProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  openUrl: (url?: string) => Promise<void>;
  openFolder: (folder: string) => Promise<void>;
  /** Dossier du projet tel que le backend le voit ; vide tant que l'aperçu n'est pas chargé. */
  projectFolder: string;
  selectedProject: Project | undefined;
  selectedProjectReady: boolean;
  setDeleteDialogOpen: Dispatch<SetStateAction<boolean>>;
};

function SettingsGroup({
  id,
  title,
  danger,
  children,
}: {
  id: string;
  title: string;
  danger?: boolean;
  children: ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="space-y-2">
      <h4
        id={id}
        className={danger ? "text-sm font-semibold text-destructive" : "text-sm font-semibold text-muted-foreground"}
      >
        {title}
      </h4>
      {children}
    </section>
  );
}

// Contenu de init/requirements_pip.txt : paquets Python du projet, en plus de ceux d'Odoo.
function PipRequirementsPanel({
  project,
  disabled,
  createJob,
}: {
  project: Project;
  disabled: boolean;
  createJob: ProjectSettingsTabProps["createJob"];
}) {
  const saved = project.pip_requirements ?? "";
  // Nul tant que rien n'est saisi ; gardé après un échec, pour corriger sans tout retaper.
  const [draft, setDraft] = useState<string | null>(null);
  const value = draft ?? saved;
  const dirty = draft !== null && draft !== saved;

  // Enregistrement réussi : la liste relue sur le disque rattrape la saisie, qui redevient celle du fichier.
  const [previousSaved, setPreviousSaved] = useState(saved);
  if (saved !== previousSaved) {
    setPreviousSaved(saved);
    if (draft === saved) setDraft(null);
  }

  return (
    <RefinedPanel>
      <RefinedRow
        title="Paquets Python du projet"
        description={
          <>
            Un paquet par ligne, avec sa version si besoin (google-genai, pandas&lt;2, requests==2.31.0).
            <span className="block">
              Installés dans le conteneur dès l&apos;enregistrement, puis à chaque démarrage.
            </span>
          </>
        }
      >
        <Button
          variant="outline"
          disabled={disabled || !dirty}
          onClick={() => createJob("set_pip_requirements", { project: project.name, pip_requirements: value })}
        >
          <Save className="h-4 w-4" />
          Enregistrer et installer
        </Button>
      </RefinedRow>
      <div className="px-4 pb-4">
        <Textarea
          aria-label="Paquets Python du projet"
          className="font-mono text-sm"
          rows={6}
          spellCheck={false}
          placeholder={"google-genai\npandas<2"}
          value={value}
          disabled={disabled}
          onChange={(event) => setDraft(event.target.value)}
        />
      </div>
    </RefinedPanel>
  );
}

export function ProjectSettingsTab({
  createJob,
  openUrl,
  openFolder,
  projectFolder,
  selectedProject,
  selectedProjectReady,
  setDeleteDialogOpen,
}: ProjectSettingsTabProps) {
  return (
    <TabsContent value="actions">
      <div className="space-y-6">
        <RefinedSectionHeader
          title="Réglages du projet"
          description={selectedProject ? `Paramètres et actions de ${selectedProject.name}.` : undefined}
        />
        <SettingsGroup id="project-settings-general" title="Général">
          <RefinedPanel>
            <RefinedRow
              title="Version et accès à Odoo"
              description={
                selectedProject?.odoo_version
                  ? `Odoo ${selectedProject.odoo_version} · sur cet ordinateur`
                  : "Sur cet ordinateur"
              }
            >
              {selectedProject && (
                <Button variant="outline" onClick={() => openUrl(selectedProject.url)}>
                  <ExternalLink className="h-4 w-4" />
                  Ouvrir Odoo
                </Button>
              )}
            </RefinedRow>
            {projectFolder && (
              <RefinedRow
                title="Dossier du projet"
                description={<span className="font-mono text-xs">{projectFolder}</span>}
              >
                <Button variant="outline" onClick={() => openFolder(projectFolder)}>
                  <FolderOpen className="h-4 w-4" />
                  Ouvrir le dossier
                </Button>
              </RefinedRow>
            )}
            <RefinedRow
              title="Version de Python"
              description={
                <>
                  À changer seulement si un module du projet demande une version plus récente.
                  <span className="block">Le projet redémarre ; la première préparation prend quelques minutes.</span>
                </>
              }
            >
              <Select
                value={selectedProject?.python_version || "image"}
                disabled={!selectedProjectReady}
                onValueChange={(value) =>
                  createJob("set_python_version", {
                    project: selectedProject?.name,
                    python_version: value === "image" ? "" : value,
                  })
                }
              >
                <SelectTrigger id="project-python-version" aria-label="Version de Python">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="image">Celle d&apos;origine</SelectItem>
                  {PYTHON_VERSIONS.map((version) => (
                    <SelectItem key={version} value={version}>
                      Python {version}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </RefinedRow>
          </RefinedPanel>
          {selectedProject && (
            <PipRequirementsPanel
              key={selectedProject.name}
              project={selectedProject}
              disabled={!selectedProjectReady}
              createJob={createJob}
            />
          )}
        </SettingsGroup>
        <SettingsGroup id="project-settings-updates" title="Mises à jour">
          <RefinedPanel>
            <RefinedRow
              title="Mettre à jour ce projet"
              description={
                <>
                  Récupère le dernier code et la dernière version d&apos;Odoo.
                  <span className="block">Le projet redémarre pendant la mise à jour.</span>
                </>
              }
            >
              <Button
                variant="outline"
                disabled={!selectedProjectReady}
                onClick={() => createJob("update_project", { project: selectedProject?.name })}
              >
                <CloudDownload className="h-4 w-4" />
                Mettre à jour
              </Button>
            </RefinedRow>
          </RefinedPanel>
        </SettingsGroup>
        <SettingsGroup id="project-settings-danger" title="Zone sensible" danger>
          <RefinedPanel className="border-destructive/40 bg-transparent">
            <RefinedRow
              title="Supprimer le projet"
              description={
                "Le projet part dans la corbeille : tu peux le récupérer pendant 30 jours depuis Paramètres › Espace disque. Il faudra écrire son nom pour confirmer."
              }
            >
              <Button
                variant="outline"
                className="border-destructive/60 text-destructive hover:bg-destructive/10"
                disabled={!selectedProjectReady}
                onClick={() => setDeleteDialogOpen(true)}
              >
                <Trash2 className="h-4 w-4" />
                Supprimer…
              </Button>
            </RefinedRow>
          </RefinedPanel>
        </SettingsGroup>
      </div>
    </TabsContent>
  );
}
