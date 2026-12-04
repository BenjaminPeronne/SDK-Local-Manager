"use client";

import { type ChangeEvent, type Dispatch, type KeyboardEvent, type SetStateAction, useRef, useState } from "react";
import {
  ArrowLeft,
  CheckCircle2,
  CloudDownload,
  Copy,
  FolderOpen,
  KeyRound,
  Loader2,
  RefreshCcw,
  Settings,
  Trash2,
} from "lucide-react";
import { api } from "@/lib/api";
import { desktopBridge, type GitLabStatus, type StoredRikaCredentials } from "@/lib/desktop";
import { pickDirectory } from "@/lib/desktop-runtime";
import { gitlabTokenDate, gitlabTokenNotice } from "@/lib/gitlab-token";
import { windowsPathFromMount } from "@/lib/projects";
import type {
  Job,
  ManagerErrorEntry,
  ManagerSettings,
  MigrationCandidate,
  MigrationSnapshot,
  ModuleInfo,
  ProjectCreationPrerequisites,
  SshPublicKey,
  SystemStatus,
  Toast,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { InteractiveCard } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ThemeToggle } from "@/components/theme-toggle";
import appIcon from "@/app/icon.png";
import localIcon from "@/app/local-icon.png";
import { Notice } from "@/components/common/notice";
import { MigrationProposal } from "@/components/projects/migration-proposal";
import { AllowedOriginsPanel } from "@/components/settings/allowed-origins-panel";
import { DiskUsagePanel } from "@/components/settings/disk-usage-panel";
import { PerformancePanel } from "@/components/settings/performance-panel";
import { UninstallPanel } from "@/components/settings/uninstall-panel";
import {
  SETTINGS_SECTIONS,
  SettingsGroup,
  SettingsSection,
  type SettingsSectionId,
} from "@/components/settings/settings-section";

const SETTING_LABELS = {
  workspace: "Dossier des projets",
  legacy_workspace: "Dossier des anciens projets",
  migration_banner_dismissed: "Proposition de migration",
  interface_layout: "Mise en page",
  fast_project_creation: "Création rapide des projets",
  interface_icon: "Icône affichée",
  sticky_header: "En-tête fixe",
  seasonal_decorations: "Décorations de saison",
  docker_executable: "Commande Docker",
  traefik_directory: "Dossier de l’accès aux projets",
  docker_poll_interval: "Délai entre deux vérifications",
  api_port: "Port local du gestionnaire",
  allowed_origins: "Adresses de l’interface",
  tune_postgres: "Optimisation du serveur des bases",
  auto_stop_projects: "Arrêt automatique des projets",
  auto_stop_hours: "Durée avant l’arrêt automatique",
} satisfies Partial<Record<keyof ManagerSettings, string>>;

type SettingKey = keyof typeof SETTING_LABELS;
type TextSetting = "workspace" | "docker_executable" | "traefik_directory" | "docker_poll_interval" | "api_port";
type SaveError = { message: string; retry?: () => void };

type SettingsDialogProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  desktopRuntime: boolean;
  gitlabStatus: GitLabStatus | null;
  jobs: Job[];
  loadCreationPrerequisites: () => Promise<ProjectCreationPrerequisites | null>;
  loading: boolean;
  loadingManagerErrors: boolean;
  loadManagerErrors: () => Promise<void>;
  managerErrorLogPath: string;
  managerErrors: ManagerErrorEntry[];
  migration: MigrationSnapshot | null;
  migrationCandidates: MigrationCandidate[];
  onOpenChange: (open: boolean) => void;
  open: boolean;
  openSshAssistant: (regenerate?: boolean, provider?: "gitlab" | "github") => Promise<void>;
  openGitlabTokenAssistant: () => void;
  pushToast: (kind: Toast["kind"], message: string) => void;
  refreshMigration: () => Promise<void>;
  refreshOverview: () => Promise<void>;
  refreshSystemStatus: () => Promise<void>;
  requestProjectMigration: (project: string, force?: boolean) => Promise<void>;
  selectedSshKey: SshPublicKey;
  setGitlabStatus: Dispatch<SetStateAction<GitLabStatus | null>>;
  setManagerErrors: Dispatch<SetStateAction<ManagerErrorEntry[]>>;
  setMigrationBannerClosed: Dispatch<SetStateAction<boolean>>;
  setModules: Dispatch<SetStateAction<ModuleInfo[]>>;
  setOnboardingOpen: Dispatch<SetStateAction<boolean>>;
  setSelectedDb: Dispatch<SetStateAction<string>>;
  setSelectedProjectName: Dispatch<SetStateAction<string>>;
  setSettings: Dispatch<SetStateAction<ManagerSettings | null>>;
  setSettingsDraft: Dispatch<SetStateAction<ManagerSettings | null>>;
  setSettingsSection: Dispatch<SetStateAction<SettingsSectionId>>;
  setStoredRikaCredentials: Dispatch<SetStateAction<StoredRikaCredentials | null>>;
  settings: ManagerSettings | null;
  settingsDraft: ManagerSettings | null;
  settingsSection: SettingsSectionId;
  storedRikaCredentials: StoredRikaCredentials | null;
  systemStatus: SystemStatus | null;
  /** Backend dans l'environnement Linux sous Windows : la migration des anciens projets s'y applique. */
  wslBackend: boolean;
};

export function SettingsDialog({
  createJob,
  desktopRuntime,
  gitlabStatus,
  jobs,
  loadCreationPrerequisites,
  loading,
  loadingManagerErrors,
  loadManagerErrors,
  managerErrorLogPath,
  managerErrors,
  migration,
  migrationCandidates,
  onOpenChange,
  open,
  openSshAssistant,
  openGitlabTokenAssistant,
  pushToast,
  refreshMigration,
  refreshOverview,
  refreshSystemStatus,
  requestProjectMigration,
  selectedSshKey,
  setGitlabStatus,
  setManagerErrors,
  setMigrationBannerClosed,
  setModules,
  setOnboardingOpen,
  setSelectedDb,
  setSelectedProjectName,
  setSettings,
  setSettingsDraft,
  setSettingsSection,
  setStoredRikaCredentials,
  settings,
  settingsDraft,
  settingsSection,
  storedRikaCredentials,
  systemStatus,
  wslBackend,
}: SettingsDialogProps) {
  const saveQueue = useRef(Promise.resolve());
  const pendingValues = useRef(new Map<SettingKey, { serialized: string | undefined }>());
  const [savingCount, setSavingCount] = useState(0);
  const [saveMessage, setSaveMessage] = useState("");
  const [saveErrors, setSaveErrors] = useState<Partial<Record<SettingKey, SaveError>>>({});
  const [selectingWorkspace, setSelectingWorkspace] = useState(false);
  const [savingLegacyWorkspace, setSavingLegacyWorkspace] = useState(false);
  const [portRestartNeeded, setPortRestartNeeded] = useState(false);
  const gitlabNotice = gitlabTokenNotice(gitlabStatus);
  function reopenInitialConfiguration() {
    onOpenChange(false);
    setOnboardingOpen(true);
    void loadCreationPrerequisites();
  }
  async function copyManagerErrors() {
    const content = managerErrors
      .map((entry) =>
        [
          `[${entry.timestamp}] ${entry.source}${entry.project ? ` · ${entry.project}` : ""}`,
          entry.message,
          entry.details || "",
        ]
          .filter(Boolean)
          .join("\n"),
      )
      .join("\n\n");
    try {
      await navigator.clipboard.writeText(content);
      pushToast("success", "Journal d’erreurs copié.");
    } catch {
      pushToast("error", "Impossible de copier le journal d’erreurs.");
    }
  }
  async function clearManagerErrors() {
    try {
      await api<{ ok: boolean }>("/api/errors", { method: "DELETE" });
      setManagerErrors([]);
      pushToast("success", "Journal d’erreurs effacé.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible d’effacer le journal d’erreurs.");
    }
  }
  function editSetting<K extends SettingKey>(key: K, value: ManagerSettings[K]) {
    setSettingsDraft((current) => current && { ...current, [key]: value });
    setSaveErrors((current) => (current[key] ? { ...current, [key]: undefined } : current));
    setSaveMessage("");
  }

  function saveSetting<K extends SettingKey>(key: K, value: ManagerSettings[K]) {
    const request = { serialized: JSON.stringify(value) };
    const queued = pendingValues.current.get(key);
    if (queued && queued.serialized === request.serialized) return;

    editSetting(key, value);
    pendingValues.current.set(key, request);
    setSavingCount((count) => count + 1);
    if (key === "legacy_workspace") setSavingLegacyWorkspace(true);
    // Chaque requête ne transmet qu'un réglage. La file conserve l'ordre des clics, y compris
    // quand un champ perd le focus au moment où l'utilisateur modifie un autre réglage.
    saveQueue.current = saveQueue.current.then(async () => {
      try {
        const { settings: saved } = await api<{ settings: ManagerSettings }>("/api/settings", {
          method: "POST",
          body: JSON.stringify({ [key]: value, ...(key === "workspace" && { create_workspace: true }) }),
        });
        if (!(key in saved)) {
          throw new Error(
            "Ce réglage n’est pas reconnu par le service local. Redémarre le gestionnaire puis réessaie.",
          );
        }
        setSettings(saved);
        setSettingsDraft((draft) =>
          draft
            ? {
                ...draft,
                workspace_exists: saved.workspace_exists,
                active_browser_origins: saved.active_browser_origins,
                [key]: JSON.stringify(draft[key]) === request.serialized ? saved[key] : draft[key],
              }
            : saved,
        );

        if (key === "migration_banner_dismissed" && !saved.migration_banner_dismissed) {
          setMigrationBannerClosed(false);
        }
        if (key === "workspace") {
          setSelectedProjectName("");
          setSelectedDb("");
          setModules([]);
          await Promise.all([refreshOverview(), refreshSystemStatus(), refreshMigration()]);
        } else if (key === "legacy_workspace" || key === "migration_banner_dismissed") {
          await refreshMigration();
        } else if (key === "docker_executable" || key === "traefik_directory") {
          await refreshSystemStatus();
        }
        if (key === "api_port") setPortRestartNeeded(true);
        setSaveMessage("Enregistré");
      } catch (error) {
        if (pendingValues.current.get(key) === request) {
          setSaveErrors((current) => ({
            ...current,
            [key]: {
              message: error instanceof Error ? error.message : "Enregistrement impossible.",
              retry: () => saveSetting(key, value),
            },
          }));
        }
      } finally {
        if (pendingValues.current.get(key) === request) {
          pendingValues.current.delete(key);
          if (key === "legacy_workspace") setSavingLegacyWorkspace(false);
        }
        setSavingCount((count) => count - 1);
      }
    });
  }

  function textSetting<K extends TextSetting>(key: K, parse: (text: string) => ManagerSettings[K]) {
    return {
      "data-autosave-input": true,
      "aria-invalid": Boolean(saveErrors[key]),
      onChange: (event: ChangeEvent<HTMLInputElement>) => editSetting(key, parse(event.target.value)),
      onBlur: (event: React.FocusEvent<HTMLInputElement>) => {
        const value = parse(event.target.value);
        if (key === "workspace" && !String(value).trim()) {
          setSaveErrors((current) => ({ ...current, [key]: { message: "Indique un dossier." } }));
          return;
        }
        if (key === "api_port" && (!Number.isInteger(value) || Number(value) < 1024 || Number(value) > 65535)) {
          setSaveErrors((current) => ({
            ...current,
            [key]: { message: "Indique un port compris entre 1024 et 65535." },
          }));
          return;
        }
        if (key === "docker_poll_interval" && (!Number.isInteger(value) || Number(value) < 3 || Number(value) > 60)) {
          setSaveErrors((current) => ({
            ...current,
            [key]: { message: "Indique un délai compris entre 3 et 60 secondes." },
          }));
          return;
        }
        if (settings?.[key] !== value || pendingValues.current.has(key)) saveSetting(key, value);
      },
      onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => {
        if (event.key === "Enter" && !event.nativeEvent.isComposing) {
          event.preventDefault();
          event.currentTarget.blur();
        }
      },
    };
  }

  async function selectWorkspaceDirectory() {
    if (!settingsDraft || !desktopRuntime) return;
    setSelectingWorkspace(true);
    try {
      const selected = await pickDirectory(settingsDraft.workspace);
      if (selected) {
        saveSetting("workspace", selected);
      }
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible d’ouvrir le sélecteur de dossier.");
    } finally {
      setSelectingWorkspace(false);
    }
  }
  async function chooseLegacyWorkspace() {
    try {
      const selected = await pickDirectory(windowsPathFromMount(migration?.source || ""));
      if (selected) saveSetting("legacy_workspace", selected);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible d’ouvrir le sélecteur de dossier.");
    }
  }
  const hasSaveErrors = Object.values(saveErrors).some(Boolean);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        showCloseButton={false}
        className="settings-panel !fixed inset-0 !m-0 h-dvh max-h-none w-screen max-w-none gap-0 overflow-hidden !rounded-none !bg-background !p-0"
        onEscapeKeyDown={() => {
          const field = document.activeElement;
          if (field instanceof HTMLInputElement && field.hasAttribute("data-autosave-input")) field.blur();
        }}
      >
        <div className="flex min-h-0 flex-1 flex-col md:flex-row">
          <div className="shrink-0 border-b md:w-64 md:border-b-0 md:p-4 lg:w-[280px]">
            <DialogHeader className="px-3 py-2 md:items-start md:gap-3 md:px-0 md:pb-3">
              {/* Close de Radix Themes rend toujours son enfant (asChild) : pas de bouton dans un bouton. */}
              <DialogClose>
                <Button variant="ghost" size="sm">
                  <ArrowLeft className="h-4 w-4" />
                  Retour aux projets
                </Button>
              </DialogClose>
              <DialogTitle className="px-3 text-[22px] font-extrabold">Paramètres</DialogTitle>
              <DialogDescription className="sr-only">Réglages et outils du gestionnaire.</DialogDescription>
            </DialogHeader>
            {settingsDraft && (
              <nav
                className="flex gap-1 overflow-x-auto p-2 md:flex-col md:overflow-x-visible md:p-0"
                aria-label="Sections des paramètres"
              >
                {SETTINGS_SECTIONS.map((section) => {
                  const Icon = section.icon;
                  const active = settingsSection === section.id;
                  return (
                    <button
                      key={section.id}
                      type="button"
                      aria-current={active ? "page" : undefined}
                      className={cn(
                        "flex shrink-0 items-center gap-2.5 rounded-[10px] px-3 py-2.5 text-left text-sm transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
                        active
                          ? "bg-card font-semibold text-foreground shadow-sm"
                          : "text-muted-foreground hover:bg-hover hover:text-foreground",
                      )}
                      onClick={() => setSettingsSection(section.id)}
                    >
                      <Icon className="h-4 w-4 shrink-0" />
                      <span className="min-w-0 flex-1 whitespace-nowrap">{section.label}</span>
                      {section.id === "diagnostic" && managerErrors.length > 0 && (
                        <Badge variant="warning" className="shrink-0">
                          {managerErrors.length}
                        </Badge>
                      )}
                    </button>
                  );
                })}
              </nav>
            )}
          </div>
          <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-muted/40 dark:bg-background md:my-2.5 md:mr-2.5 md:rounded-[18px] md:border md:shadow-sm">
            <div className="flex shrink-0 flex-wrap items-start gap-x-4 px-5 pt-5 sm:px-6 lg:px-7">
              {/* Un seul grand titre par section, au même endroit : SettingsSection n'en affiche plus. */}
              <h3 id="general-settings-title" className="text-[26px] font-extrabold">
                {SETTINGS_SECTIONS.find((section) => section.id === settingsSection)?.label}
              </h3>
              {/* Les erreurs restent entières : une boîte à hauteur fixe coupait les messages longs. */}
              <div className="ml-auto grid min-w-0 max-w-full gap-1.5 pt-1.5">
                <p
                  className={cn(
                    "flex items-center justify-end gap-1.5 text-sm",
                    saveMessage && !hasSaveErrors && savingCount === 0
                      ? "font-semibold text-emerald-700 dark:text-emerald-400"
                      : "text-muted-foreground",
                  )}
                  role="status"
                >
                  {saveMessage && !hasSaveErrors && savingCount === 0 && (
                    <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                  )}
                  {savingCount > 0 ? "Enregistrement…" : !hasSaveErrors ? saveMessage : ""}
                </p>
                {Object.entries(saveErrors).map(
                  ([key, error]) =>
                    error && (
                      <div
                        key={key}
                        className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-red-700 dark:text-red-300"
                      >
                        <p role="alert" className="min-w-0 break-words">
                          {SETTING_LABELS[key as SettingKey]} — {error.message}
                        </p>
                        {error.retry && (
                          <Button size="sm" variant="outline" onClick={error.retry}>
                            Réessayer
                          </Button>
                        )}
                      </div>
                    ),
                )}
              </div>
            </div>
            {settingsDraft ? (
              <div className="min-h-0 flex-1 overflow-y-auto px-5 py-5 sm:px-6">
                {settingsSection === "general" && (
                  <section aria-labelledby="general-settings-title" className="grid gap-4">
                    <div className="divide-y overflow-hidden rounded-[14px] border bg-card">
                      <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-5 sm:px-6">
                        <div className="min-w-[13rem] flex-1">
                          <label htmlFor="projects-workspace" className="text-[15px] font-bold">
                            Dossier des projets
                          </label>
                          <p id="projects-workspace-help" className="mt-1 text-[13px] text-muted-foreground">
                            Tous tes projets Odoo y sont rangés. Le changement est enregistré dès que tu appuies sur
                            Entrée ou que tu quittes le champ.
                          </p>
                        </div>
                        <div className="flex w-full min-w-0 gap-2 lg:w-auto lg:flex-[1.2]">
                          <Input
                            id="projects-workspace"
                            className="min-w-0 flex-1"
                            value={settingsDraft.workspace}
                            {...textSetting("workspace", (value) => value)}
                            placeholder="/chemin/vers/Odoo-projects"
                            aria-describedby="projects-workspace-help"
                          />
                          <Button
                            className="shrink-0"
                            type="button"
                            variant="outline"
                            disabled={!desktopRuntime || selectingWorkspace}
                            title={desktopRuntime ? "Choisir un dossier" : "Disponible dans l’application installée"}
                            onClick={selectWorkspaceDirectory}
                          >
                            {selectingWorkspace ? (
                              <Loader2 className="h-4 w-4 animate-spin" />
                            ) : (
                              <FolderOpen className="h-4 w-4" />
                            )}
                            Choisir
                          </Button>
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center justify-between gap-4 px-5 py-5 sm:px-6">
                        <span className="text-[15px] font-bold">Thème</span>
                        <ThemeToggle />
                      </div>
                      <label className="flex cursor-pointer items-start gap-3 px-5 py-5 sm:px-6">
                        <Checkbox
                          className="mt-0.5"
                          checked={settingsDraft.seasonal_decorations ?? true}
                          onCheckedChange={(checked) => saveSetting("seasonal_decorations", checked === true)}
                        />
                        <span>
                          <span className="block text-[15px] font-bold">Décorations de saison</span>
                          <span className="mt-1 block text-[13px] text-muted-foreground">
                            Petites touches festives sur le logo pendant les fêtes.
                          </span>
                        </span>
                      </label>
                    </div>

                    {wslBackend && (
                      <SettingsGroup>
                        <div className="grid min-w-0 gap-3">
                          <div>
                            <div className="text-sm font-medium">Anciens projets Windows</div>
                            <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                              Dossier où l’ancienne version rangeait les projets. Il est détecté automatiquement ;
                              choisis-le si tes projets sont ailleurs, sur un autre disque ou dans un dossier déplacé.
                            </p>
                          </div>
                          <div className="flex min-w-0 flex-wrap items-center gap-2 text-sm">
                            <code className="min-w-0 break-all rounded bg-muted px-2 py-1 font-mono text-xs">
                              {migration?.source ? windowsPathFromMount(migration.source) : "Aucun dossier trouvé"}
                            </code>
                            <Badge variant="outline">
                              {settings?.legacy_workspace ? "Choisi manuellement" : "Détecté automatiquement"}
                            </Badge>
                          </div>
                          {migration?.available && migrationCandidates.length === 0 && (
                            <p className="text-xs text-muted-foreground">Aucun projet à copier dans ce dossier.</p>
                          )}
                          {migration?.source && !migration.available && (
                            <p className="text-xs text-muted-foreground">Ce dossier n’est plus accessible.</p>
                          )}
                          <div className="flex flex-col gap-2 sm:flex-row">
                            <Button
                              type="button"
                              variant="outline"
                              disabled={savingLegacyWorkspace}
                              onClick={() => void chooseLegacyWorkspace()}
                            >
                              {savingLegacyWorkspace ? (
                                <Loader2 className="h-4 w-4 animate-spin" />
                              ) : (
                                <FolderOpen className="h-4 w-4" />
                              )}
                              Choisir le dossier…
                            </Button>
                            {settings?.legacy_workspace && (
                              <Button
                                type="button"
                                variant="ghost"
                                disabled={savingLegacyWorkspace}
                                onClick={() => saveSetting("legacy_workspace", "")}
                              >
                                <RefreshCcw className="h-4 w-4" />
                                Revenir à la détection automatique
                              </Button>
                            )}
                          </div>
                        </div>
                      </SettingsGroup>
                    )}

                    {migration?.available && migrationCandidates.length > 0 && (
                      <SettingsGroup>
                        <div className="grid gap-3">
                          <div>
                            <div className="text-sm font-medium">Projets restés sur le disque Windows</div>
                            <p className="mt-1 text-xs leading-relaxed text-muted-foreground" title={migration.source}>
                              Les copier ici fait démarrer Odoo en quelques secondes au lieu d’une minute. Le dossier
                              d’origine n’est pas modifié : tant qu’il est là, la proposition reste disponible.
                            </p>
                          </div>
                          <div className="grid gap-2 text-sm">
                            <MigrationProposal
                              candidates={migrationCandidates}
                              loading={loading}
                              onMigrate={(project, force) => {
                                onOpenChange(false);
                                void requestProjectMigration(project, force);
                              }}
                            />
                          </div>
                          <label className="flex cursor-pointer items-start gap-3 text-sm">
                            <Checkbox
                              className="mt-0.5"
                              checked={!settingsDraft.migration_banner_dismissed}
                              onCheckedChange={(checked) => saveSetting("migration_banner_dismissed", checked !== true)}
                            />
                            <span className="min-w-0">
                              <span className="block font-medium">Proposer la copie sur l’écran d’accueil</span>
                              <span className="mt-1 block text-xs font-normal leading-relaxed text-muted-foreground">
                                Décoché, le bandeau ne revient plus. La copie reste possible depuis ici.
                              </span>
                            </span>
                          </label>
                        </div>
                      </SettingsGroup>
                    )}

                    <div className="flex flex-wrap items-center justify-between gap-4 rounded-[14px] border bg-card px-5 py-5 sm:px-6">
                      <div>
                        <div className="text-sm font-medium">Mettre à jour tous les projets</div>
                        <p className="mt-1 text-xs text-muted-foreground">
                          Récupère le code et la version d’Odoo de chaque projet, l’un après l’autre.
                        </p>
                      </div>
                      <Button variant="outline" disabled={loading} onClick={() => void createJob("update_all")}>
                        <CloudDownload className="h-4 w-4" />
                        Tout mettre à jour
                      </Button>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-4 rounded-[14px] border bg-card px-5 py-5 sm:px-6">
                      <div>
                        <div className="text-sm font-medium">Vérifier le poste</div>
                        <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                          Vérifie le dossier des projets, Docker Desktop, l’accès GitLab et l’ouverture des projets dans
                          le navigateur.
                        </p>
                      </div>
                      <Button type="button" variant="outline" onClick={reopenInitialConfiguration}>
                        <Settings className="h-4 w-4" />
                        Lancer la vérification
                      </Button>
                    </div>
                  </section>
                )}

                {settingsSection === "appearance" && (
                  <SettingsSection title="Apparence" description="Organisation des écrans et éléments affichés.">
                    <SettingsGroup>
                      <div className="grid gap-3">
                        <div>
                          <div className="text-sm font-medium">Mise en page</div>
                          <p className="mt-1 text-xs text-muted-foreground">
                            L’interface affinée réorganise Bases, Modules, Activité et Réglages du projet : moins de
                            vide, colonnes alignées, survols et focus plus visibles, sortie technique dépliée à la
                            demande. Aucune action ni information n’est retirée.
                          </p>
                        </div>
                        <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Interface">
                          {(
                            [
                              ["classic", "Classique", "Onglets sous l’en-tête du projet, sur toute la largeur."],
                              [
                                "refined",
                                "Affinée",
                                "Onglets et actions dans l’en-tête, zone de travail en panneau arrondi.",
                              ],
                            ] as const
                          ).map(([value, title, description]) => (
                            <InteractiveCard
                              key={value}
                              role="radio"
                              aria-checked={(settingsDraft.interface_layout ?? "refined") === value}
                              className={cn(
                                "p-3 text-left",
                                (settingsDraft.interface_layout ?? "refined") === value && "border-primary bg-selected",
                              )}
                              onClick={() => saveSetting("interface_layout", value)}
                            >
                              <span className="block text-sm font-medium">{title}</span>
                              <span className="mt-1 block text-xs text-muted-foreground">{description}</span>
                            </InteractiveCard>
                          ))}
                        </div>
                      </div>
                    </SettingsGroup>
                    <SettingsGroup>
                      <div className="grid gap-2">
                        <div>
                          <div className="text-sm font-medium">Icône affichée</div>
                          <p className="mt-1 text-xs font-normal text-muted-foreground">
                            Choisis l’identité visuelle utilisée dans le gestionnaire.
                          </p>
                        </div>
                        <div className="grid gap-2 sm:grid-cols-2" role="radiogroup" aria-label="Icône affichée">
                          <InteractiveCard
                            className={cn(
                              "flex min-h-24 items-center gap-3 p-3",
                              settingsDraft.interface_icon === "manager" &&
                                "border-primary bg-selected ring-1 ring-primary/25",
                            )}
                            role="radio"
                            aria-checked={settingsDraft.interface_icon === "manager"}
                            onClick={() => saveSetting("interface_icon", "manager")}
                          >
                            <img
                              src={appIcon.src}
                              alt=""
                              aria-hidden="true"
                              className="h-14 w-14 shrink-0 rounded-[13px] object-cover"
                            />
                            <span className="min-w-0 flex-1">
                              <span className="block text-sm font-semibold">SDK Local Manager</span>
                              <span className="mt-1 block text-xs text-muted-foreground">Logo Sudokeys</span>
                            </span>
                            {settingsDraft.interface_icon === "manager" && (
                              <CheckCircle2 className="h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
                            )}
                          </InteractiveCard>
                          <InteractiveCard
                            className={cn(
                              "flex min-h-24 items-center gap-3 p-3",
                              settingsDraft.interface_icon === "local" &&
                                "border-primary bg-selected ring-1 ring-primary/25",
                            )}
                            role="radio"
                            aria-checked={settingsDraft.interface_icon === "local"}
                            onClick={() => saveSetting("interface_icon", "local")}
                          >
                            <img
                              src={localIcon.src}
                              alt=""
                              aria-hidden="true"
                              className="h-14 w-14 shrink-0 rounded-full object-cover"
                            />
                            <span className="min-w-0 flex-1">
                              <span className="block text-sm font-semibold">Logo Local</span>
                              <span className="mt-1 block text-xs text-muted-foreground">Nouvelle icône</span>
                            </span>
                            {settingsDraft.interface_icon === "local" && (
                              <CheckCircle2 className="h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
                            )}
                          </InteractiveCard>
                        </div>
                      </div>
                    </SettingsGroup>
                    <div className="divide-y overflow-hidden rounded-md border bg-card">
                      <label className="flex cursor-pointer items-start gap-3 p-3 text-sm transition-colors hover:bg-hover">
                        <Checkbox
                          className="mt-0.5"
                          checked={settingsDraft.fast_project_creation ?? false}
                          onCheckedChange={(checked) => saveSetting("fast_project_creation", checked === true)}
                        />
                        <span className="min-w-0">
                          <span className="block font-medium">Créer les projets en une seule étape</span>
                          <span className="mt-1 block text-xs font-normal text-muted-foreground">
                            Affiche le nom, la version et la source sur un seul écran, avec le bouton Créer le projet.
                          </span>
                        </span>
                      </label>
                      <label className="flex cursor-pointer items-start gap-3 p-3 text-sm transition-colors hover:bg-hover">
                        <Checkbox
                          className="mt-0.5"
                          checked={settingsDraft.sticky_header}
                          onCheckedChange={(checked) => saveSetting("sticky_header", checked === true)}
                        />
                        <span className="min-w-0">
                          <span className="block font-medium">En-tête fixe</span>
                          <span className="mt-1 block text-xs font-normal leading-relaxed text-muted-foreground">
                            Garde le nom du projet, les actions et les onglets visibles pendant le défilement. L’en-tête
                            se compacte dès que la page défile. Sur les fenêtres étroites, il reste non fixe pour
                            préserver la place.
                          </span>
                        </span>
                      </label>
                    </div>
                  </SettingsSection>
                )}

                {settingsSection === "accounts" && (
                  <SettingsSection
                    title="Comptes et accès"
                    description="Clé d’accès, GitLab, GitHub et identifiants mémorisés."
                  >
                    <SettingsGroup className="gap-3">
                      <div className="flex min-w-0 items-start gap-3">
                        <KeyRound className="mt-0.5 h-5 w-5 shrink-0 text-primary" />
                        <div className="min-w-0 flex-1">
                          <div className="text-sm font-semibold">Clé d’accès pour GitLab et GitHub</div>
                          <p className="mt-1 break-words text-sm leading-relaxed text-muted-foreground">
                            {selectedSshKey
                              ? `${selectedSshKey.name} · ${selectedSshKey.public_key}`
                              : "Aucune clé trouvée sur ce poste."}
                          </p>
                        </div>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button type="button" variant="outline" onClick={() => openSshAssistant()}>
                          <KeyRound className="h-4 w-4" />
                          {selectedSshKey ? "Gérer la clé" : "Configurer une clé"}
                        </Button>
                        {selectedSshKey && (
                          <Button type="button" variant="outline" onClick={() => openSshAssistant(true)}>
                            <RefreshCcw className="h-4 w-4" />
                            Régénérer la clé
                          </Button>
                        )}
                      </div>
                    </SettingsGroup>

                    <SettingsGroup className="gap-3">
                      <div>
                        <div className="text-sm font-semibold">Accès GitHub</div>
                        <p className="mt-1 text-sm leading-relaxed text-muted-foreground">
                          La même clé donne accès aux dépôts GitHub autorisés. Ajoute-la à ton compte GitHub pour
                          t’identifier.
                        </p>
                      </div>
                      <Button
                        type="button"
                        variant="outline"
                        className="justify-self-start"
                        onClick={() => openSshAssistant(false, "github")}
                      >
                        <KeyRound className="h-4 w-4" />
                        {selectedSshKey ? "Gérer la clé GitHub" : "Générer une clé pour GitHub"}
                      </Button>
                    </SettingsGroup>

                    {gitlabStatus && (
                      <SettingsGroup className="gap-3">
                        <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                          <div className="min-w-0">
                            <div className="flex items-center gap-2 text-sm font-semibold">
                              Recherche de dépôts GitLab
                              {gitlabStatus.expired && <Badge variant="danger">Jeton expiré</Badge>}
                            </div>
                            <p className="mt-1 text-xs text-muted-foreground">
                              {gitlabStatus.expired
                                ? `${gitlabNotice?.text ?? ""} La recherche de dépôts est en pause : remplace le jeton pour la retrouver.`
                                : gitlabStatus.connected
                                  ? `Connecté à gitlab.sudokeys.com${gitlabStatus.username ? ` en tant que @${gitlabStatus.username}` : ""}.${gitlabStatus.expiresAt ? ` Le jeton expire le ${gitlabTokenDate(gitlabStatus.expiresAt)}.` : ""} À la création d’un projet, tu peux chercher le dépôt et sa branche par leur nom, ou coller son lien.`
                                  : "Facultative et désactivée : à la création d’un projet, tu colles le lien du dépôt. Connecte GitLab pour chercher un dépôt et sa branche par leur nom ; l’assistant te guide pas à pas."}
                            </p>
                          </div>
                          {(gitlabStatus.connected || gitlabStatus.expired) && (
                            <Button
                              type="button"
                              variant="outline"
                              className="shrink-0"
                              onClick={async () => {
                                try {
                                  setGitlabStatus(await window.sdkDesktop!.gitlabDisconnect());
                                  pushToast("success", "GitLab déconnecté.");
                                } catch {
                                  pushToast("error", "Impossible de déconnecter GitLab.");
                                }
                              }}
                            >
                              <Trash2 className="h-4 w-4" />
                              Déconnecter
                            </Button>
                          )}
                        </div>
                        {gitlabNotice && !gitlabNotice.expired && (
                          <p className="text-xs text-amber-700 dark:text-amber-300">
                            {gitlabNotice.text} Remplace-le avant cette date pour garder la recherche de dépôts.
                          </p>
                        )}
                        {!gitlabStatus.available && (
                          <p className="text-xs text-amber-700 dark:text-amber-300">{gitlabStatus.reason}</p>
                        )}
                        {gitlabStatus.available && (!gitlabStatus.connected || gitlabNotice) && (
                          <Button
                            type="button"
                            variant={gitlabNotice ? "default" : "outline"}
                            onClick={openGitlabTokenAssistant}
                          >
                            <KeyRound className="h-4 w-4" />
                            {gitlabStatus.connected || gitlabStatus.expired ? "Remplacer le jeton" : "Connecter GitLab"}
                          </Button>
                        )}
                      </SettingsGroup>
                    )}

                    {storedRikaCredentials?.available && (
                      <SettingsGroup className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                        <div className="min-w-0">
                          <div className="text-sm font-semibold">Identifiants RIKA</div>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {storedRikaCredentials.login
                              ? `${storedRikaCredentials.login} · ${storedRikaCredentials.password ? "identifiant et mot de passe" : "identifiant seul"} dans le coffre-fort du système.`
                              : "Aucun identifiant mémorisé sur cet ordinateur."}
                          </p>
                        </div>
                        {storedRikaCredentials.login && (
                          <Button
                            type="button"
                            variant="outline"
                            onClick={async () => {
                              try {
                                await window.sdkDesktop?.clearRikaCredentials();
                                setStoredRikaCredentials({ ...storedRikaCredentials, login: "", password: "" });
                                pushToast("success", "Identifiants RIKA oubliés.");
                              } catch {
                                pushToast("error", "Impossible d’effacer les identifiants RIKA.");
                              }
                            }}
                          >
                            <Trash2 className="h-4 w-4" />
                            Oublier
                          </Button>
                        )}
                      </SettingsGroup>
                    )}
                  </SettingsSection>
                )}

                {settingsSection === "advanced" && (
                  <SettingsSection
                    title="Avancé"
                    description="Réglages réservés aux développeurs : la façon dont le gestionnaire lance Odoo et ouvre les projets dans le navigateur."
                  >
                    <p id="advanced-autosave-help" className="text-xs text-muted-foreground">
                      Chaque réglage est enregistré dès que tu appuies sur Entrée ou que tu quittes le champ.
                    </p>
                    <SettingsGroup className="items-start sm:grid-cols-2">
                      <label className="grid gap-1.5 text-sm font-medium">
                        Commande Docker
                        <Input
                          value={settingsDraft.docker_executable}
                          {...textSetting("docker_executable", (value) => value)}
                          placeholder="docker"
                          aria-describedby="advanced-autosave-help"
                        />
                        <span className="text-xs font-normal leading-relaxed text-muted-foreground">
                          Programme utilisé pour lancer Odoo. Laisse « docker » sauf s’il est installé ailleurs.
                        </span>
                      </label>

                      <label className="grid min-w-0 gap-1.5 text-sm font-medium">
                        Dossier de l’accès aux projets
                        <Input
                          value={settingsDraft.traefik_directory}
                          {...textSetting("traefik_directory", (value) => value)}
                          placeholder="Détection automatique si vide"
                          aria-describedby="advanced-autosave-help"
                        />
                        <span className="text-xs font-normal leading-relaxed text-muted-foreground">
                          Dossier de l’outil qui ouvre les projets dans le navigateur. Laisse vide pour le trouver
                          automatiquement.
                        </span>
                      </label>

                      <label className="grid gap-1.5 text-sm font-medium">
                        Délai entre deux vérifications (secondes)
                        <Input
                          type="number"
                          min={3}
                          max={60}
                          value={settingsDraft.docker_poll_interval || ""}
                          {...textSetting("docker_poll_interval", Number)}
                          aria-describedby="advanced-autosave-help"
                        />
                        <span className="text-xs font-normal leading-relaxed text-muted-foreground">
                          Fréquence à laquelle le gestionnaire regarde si tes projets tournent toujours.
                        </span>
                      </label>

                      <label className="grid gap-1.5 text-sm font-medium">
                        Port local du gestionnaire
                        <Input
                          type="number"
                          min={1024}
                          max={65535}
                          value={settingsDraft.api_port || ""}
                          {...textSetting("api_port", Number)}
                          aria-describedby="advanced-autosave-help"
                        />
                        <span className="text-xs font-normal leading-relaxed text-muted-foreground">
                          Numéro utilisé par l’application pour communiquer avec son service sur ce poste. S’il est déjà
                          pris, un autre numéro libre est choisi automatiquement.
                        </span>
                      </label>
                    </SettingsGroup>
                    {portRestartNeeded && (
                      <Notice
                        tone="warning"
                        icon={RefreshCcw}
                        title="Redémarrage nécessaire"
                        actions={
                          desktopBridge()?.relaunch && (
                            <Button size="sm" onClick={() => void desktopBridge()?.relaunch?.()}>
                              Redémarrer maintenant
                            </Button>
                          )
                        }
                      >
                        Le nouveau port sera utilisé au prochain démarrage de l’application.
                      </Notice>
                    )}
                    {/* L'application de bureau a sa propre adresse : la liste ne sert qu'à l'interface ouverte dans un navigateur. */}
                    {!desktopRuntime && (
                      <AllowedOriginsPanel
                        settingsDraft={settingsDraft}
                        onChange={(origins) => saveSetting("allowed_origins", origins)}
                      />
                    )}
                  </SettingsSection>
                )}
                {settingsSection === "advanced" && desktopRuntime && (
                  <div className="mt-8">
                    <UninstallPanel createJob={createJob} jobs={jobs} pushToast={pushToast} />
                  </div>
                )}

                {settingsSection === "performance" && (
                  <PerformancePanel
                    createJob={createJob}
                    jobs={jobs}
                    settingsDraft={settingsDraft}
                    saveSetting={saveSetting}
                    pushToast={pushToast}
                  />
                )}

                {settingsSection === "disk" && <DiskUsagePanel createJob={createJob} jobs={jobs} />}

                {settingsSection === "diagnostic" && (
                  <SettingsSection
                    title="Diagnostic"
                    description="Ports, fichiers de configuration et erreurs du gestionnaire."
                  >
                    <SettingsGroup className="gap-3 text-sm">
                      <div>
                        <div className="font-semibold">Ports utilisés ou contactés</div>
                        <p className="mt-1 text-xs text-muted-foreground">
                          Les ports internes des projets ne sont pas réservés sur Windows, sauf si le projet les ouvre
                          explicitement.
                        </p>
                      </div>
                      <div className="grid gap-x-4 gap-y-2 text-sm sm:grid-cols-[5rem_minmax(0,1fr)]">
                        <code>{settingsDraft.api_port_actual || settingsDraft.api_port}</code>
                        <span>Service de l’application, joignable uniquement depuis ce poste</span>
                        <code>{systemStatus?.traefik?.http_port ?? 80}</code>
                        <span>
                          Accès aux projets dans le navigateur
                          {systemStatus?.traefik?.external && systemStatus.traefik.container
                            ? ` (déjà installé : ${systemStatus.traefik.container})`
                            : ""}
                        </span>
                        <code>8069</code>
                        <span>Odoo, à l’intérieur de chaque projet</span>
                        <code>5432</code>
                        <span>Serveur des bases de chaque projet</span>
                        <code>10022</code>
                        <span>Connexion sécurisée sortante vers GitLab Sudokeys</span>
                        <code>3000</code>
                        <span>Interface, uniquement en mode développement</span>
                      </div>
                      {settingsDraft.api_port_actual && settingsDraft.api_port_actual !== settingsDraft.api_port && (
                        <p className="text-xs text-amber-700 dark:text-amber-300">
                          Le port {settingsDraft.api_port} était occupé au démarrage. Cette session utilise
                          automatiquement le port {settingsDraft.api_port_actual}.
                        </p>
                      )}
                    </SettingsGroup>

                    <SettingsGroup className="gap-1 text-sm">
                      <div>
                        <span className="font-semibold">Plateforme</span> :{" "}
                        {settingsDraft.platform || systemStatus?.docker.platform || "-"}
                      </div>
                      <div className="mt-1 break-all">
                        <span className="font-semibold">Configuration</span> : {settingsDraft.config_file || "-"}
                      </div>
                    </SettingsGroup>
                    <SettingsGroup className="gap-3">
                      <div className="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
                        <div className="min-w-0">
                          <div className="text-sm font-semibold">Journal d’erreurs du gestionnaire</div>
                          <p className="mt-1 text-xs leading-relaxed text-muted-foreground">
                            Les erreurs de l’application et des actions sont gardées sur ce poste. Les mots de passe,
                            jetons et secrets détectés sont masqués.
                          </p>
                          {managerErrorLogPath && (
                            <p className="mt-1 break-all text-xs text-muted-foreground">
                              Fichier : {managerErrorLogPath}
                            </p>
                          )}
                        </div>
                        <Badge className="shrink-0" variant={managerErrors.length ? "warning" : "secondary"}>
                          {managerErrors.length} erreur(s)
                        </Badge>
                      </div>
                      <div className="max-h-72 divide-y overflow-y-auto rounded-lg border">
                        {loadingManagerErrors ? (
                          <div className="flex items-center gap-2 p-2 text-xs text-muted-foreground">
                            <Loader2 className="h-4 w-4 animate-spin" /> Chargement…
                          </div>
                        ) : managerErrors.length ? (
                          managerErrors.map((entry) => (
                            <details key={entry.id} className="px-3 py-2.5 text-sm">
                              <summary className="cursor-pointer break-words font-medium">
                                {entry.timestamp} · {entry.source}
                                {entry.project ? ` · ${entry.project}` : ""}
                              </summary>
                              <p className="mt-2 whitespace-pre-wrap break-words text-destructive">{entry.message}</p>
                              {entry.details && (
                                <pre className="log-terminal mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words rounded bg-slate-950 p-2 text-xs text-slate-100">
                                  {entry.details}
                                </pre>
                              )}
                            </details>
                          ))
                        ) : (
                          <p className="p-2 text-xs text-muted-foreground">Aucune erreur enregistrée.</p>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          variant="outline"
                          onClick={loadManagerErrors}
                          disabled={loadingManagerErrors}
                        >
                          <RefreshCcw className="h-4 w-4" /> Actualiser
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={copyManagerErrors}
                          disabled={!managerErrors.length}
                        >
                          <Copy className="h-4 w-4" /> Copier
                        </Button>
                        <Button
                          type="button"
                          variant="outline"
                          onClick={clearManagerErrors}
                          disabled={!managerErrors.length}
                        >
                          <Trash2 className="h-4 w-4" /> Effacer
                        </Button>
                      </div>
                    </SettingsGroup>
                  </SettingsSection>
                )}
              </div>
            ) : (
              <div className="m-5 flex items-center gap-2 rounded-md border bg-muted/40 p-3 text-sm text-muted-foreground">
                <Loader2 className="h-4 w-4 animate-spin" />
                Chargement des paramètres…
              </div>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}
