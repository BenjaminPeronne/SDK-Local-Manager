"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Boxes, Database, Loader2, Logs, Play, Settings, Ticket } from "lucide-react";
import { useApiAvailability } from "@/hooks/use-api-availability";
import { useAppUpdate } from "@/hooks/use-app-update";
import { useUpdateInstaller } from "@/hooks/use-update-installer";
import { useDatabaseDependencies } from "@/hooks/use-database-dependencies";
import { useHiddenBelowStickyHeader } from "@/hooks/use-hidden-below-sticky-header";
import { useMediaQuery } from "@/hooks/use-media-query";
import { useProjectScroll } from "@/hooks/use-project-scroll";
import { useJobs } from "@/hooks/use-jobs";
import { useLiveUpdates } from "@/hooks/use-live-updates";
import { useManagerState } from "@/hooks/use-manager-state";
import { useScheduledTimeouts } from "@/hooks/use-scheduled-timeouts";
import { useStickyProjectHeader } from "@/hooks/use-sticky-project-header";
import { useToasts } from "@/hooks/use-toasts";
import { useDismissedNotice } from "@/hooks/use-dismissed-notice";
import { api, API_BASE, ApiUnavailableError, isProjectGone, uploadDatabaseBackup } from "@/lib/api";
import { withApiToken } from "@/lib/browser-token";
import { databaseToKeep, readRememberedDatabases, writeRememberedDatabases } from "@/lib/database-selection";
import { DOCKER_START_WAIT_MS, dockerSummary, traefikNeedsAttention } from "@/lib/system-notices";
import {
  desktopBridge,
  desktopErrorMessage,
  type DiskEncryption,
  type GitLabStatus,
  type StoredRikaCredentials,
  type WslStatus,
} from "@/lib/desktop";
import {
  applicationVersion,
  FALLBACK_APP_VERSION,
  isDesktopRuntime,
  openDockerDesktopNative,
  openExternalUrl,
  openFolder as openDesktopFolder,
  requestTaskNotificationPermission,
  sendSystemNotification,
} from "@/lib/desktop-runtime";
import { isJobActive, isJobUnfinished, PROJECT_ARRIVAL_PREFIXES } from "@/lib/jobs";
import { latestModuleSourcesJob, type ModuleSourceGroup } from "@/lib/module-sources";
import { moduleRepositoryUrlError, socleAppInstalled } from "@/lib/modules";
import { gitlabTokenNotice } from "@/lib/gitlab-token";
import { noticeSnoozed } from "@/lib/notice-snooze";
import { firstOdooDatabase } from "@/lib/projects";
import { deletionDate, deletionLabel, notificationKey, upcomingDeletions } from "@/lib/retention";
import type {
  AddonLinksStatus,
  DatabaseMenuAction,
  ExternalLogView,
  FilestoreStatus,
  Job,
  ManagerErrorEntry,
  ManagerSettings,
  MigrationSnapshot,
  ModuleInfo,
  ModuleRepository,
  PendingDatabaseAction,
  PendingModuleOperation,
  Project,
  ProjectCreationPrerequisites,
  ProjectDiagnostics,
  RestoreDatabasePayload,
  RestoreRemoteBackupPayload,
  SocleCatalog,
  SocleInstallPlan,
  SshPublicKey,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { isWslSetupPending } from "@/lib/wsl-setup";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Notice } from "@/components/common/notice";
import { ToastStack } from "@/components/common/toast-stack";
import { AdminPasswordDialog } from "@/components/databases/admin-password-dialog";
import { AllTranslationsResetDialog } from "@/components/databases/all-translations-reset-dialog";
import { CreateDatabaseDialog } from "@/components/databases/create-database-dialog";
import { DatabasesTab } from "@/components/databases/databases-tab";
import { DependenciesDialog } from "@/components/databases/dependencies-dialog";
import { DropDatabaseDialog } from "@/components/databases/drop-database-dialog";
import { DuplicateDatabaseDialog } from "@/components/databases/duplicate-database-dialog";
import { FixExpiredDatabaseDialog } from "@/components/databases/fix-expired-database-dialog";
import { NeutralizeDatabaseDialog } from "@/components/databases/neutralize-database-dialog";
import { RestoreDatabaseDialog } from "@/components/databases/restore-database-dialog";
import { TestUserDialog } from "@/components/databases/test-user-dialog";
import { ActivityTab } from "@/components/jobs/activity-tab";
import { CancelJobDialog } from "@/components/jobs/cancel-job-dialog";
import { ProjectActivity } from "@/components/jobs/job-activity";
import { DeleteModuleCodeDialog } from "@/components/modules/delete-module-code-dialog";
import type { ModuleSelectionBarProps } from "@/components/modules/module-selection-bar";
import { ModulesTab } from "@/components/modules/modules-tab";
import { RepositoryImportDialog } from "@/components/modules/repository-import-dialog";
import { TranslationResetDialog } from "@/components/modules/translation-reset-dialog";
import { UninstallModulesDialog } from "@/components/modules/uninstall-modules-dialog";
import { UpdateAllModulesDialog } from "@/components/modules/update-all-modules-dialog";
import { ZipImportDialog } from "@/components/modules/zip-import-dialog";
import { AddonLinksNotice } from "@/components/notices/addon-links-notice";
import { ApiUnavailableNotice } from "@/components/notices/api-unavailable-notice";
import { DegradedBackendNotice } from "@/components/notices/degraded-backend-notice";
import { DiskEncryptionNotice } from "@/components/notices/disk-encryption-notice";
import { DockerAction, DockerNotice } from "@/components/notices/docker-notice";
import { ICloudNotice } from "@/components/notices/icloud-notice";
import { MigrationNotice } from "@/components/notices/migration-notice";
import { RefinedInterfaceNotice } from "@/components/notices/refined-interface-notice";
import { RetentionNotice } from "@/components/notices/retention-notice";
import { StagingCleanupNotice } from "@/components/notices/staging-cleanup-notice";
import { TraefikAction, TraefikNotice } from "@/components/notices/traefik-notice";
import { GitLabTokenDialog } from "@/components/onboarding/gitlab-token-dialog";
import { SshKeyDialog } from "@/components/onboarding/ssh-key-dialog";
import { CreateProjectDialog } from "@/components/projects/create-project-dialog";
import { DeleteProjectDialog } from "@/components/projects/delete-project-dialog";
import { ProjectHeader } from "@/components/projects/project-header";
import { TicketAnnexesTab } from "@/components/projects/ticket-annexes-tab";
import { ProjectSettingsTab } from "@/components/projects/project-settings-tab";
import type { SettingsSectionId } from "@/components/settings/settings-section";
import { ReleaseNotesAfterUpdate } from "@/components/shell/release-notes";
import { AppSidebar } from "@/components/shell/app-sidebar";
import { LoadingScreen } from "@/components/shell/loading-screen";
import { WelcomeScreen } from "@/components/welcome/welcome-screen";
import { useSeason, useSeasonResting } from "@/hooks/use-season";
import { celebrateWithConfetti } from "@/components/seasonal/confetti";
import { confettiPreviewRequested, type Season } from "@/lib/seasonal";
import appIcon from "./icon.png";
import localIcon from "./local-icon.png";

// Dialogues rares : leur code arrive après le premier affichage au lieu de l'alourdir.
const SocleDialog = dynamic(() => import("@/components/modules/socle-dialog").then((module) => module.SocleDialog));
const OnboardingDialog = dynamic(() =>
  import("@/components/onboarding/onboarding-dialog").then((module) => module.OnboardingDialog),
);
const SettingsDialog = dynamic(() =>
  import("@/components/settings/settings-dialog").then((module) => module.SettingsDialog),
);
const AboutDialog = dynamic(() => import("@/components/shell/about-dialog").then((module) => module.AboutDialog));
const WslSetupDialog = dynamic(() => import("@/components/wsl-setup").then((module) => module.WslSetupDialog));

// Distance de défilement sur laquelle le bandeau des onglets collés passe de transparent à opaque.

// Au-delà, les plus anciennes lignes du suivi en direct sont oubliées : la mémoire et le rendu restent constants.
const LIVE_LOG_MAX_LINES = 2000;
// Le journal en direct redessine toute la page : 4 fois par seconde suffit à le suivre des yeux.
const LIVE_LOG_RENDER_MS = 250;

export default function Home() {
  const [addonLinks, setAddonLinks] = useState<AddonLinksStatus | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsSection, setSettingsSection] = useState<SettingsSectionId>("general");
  const [managerErrors, setManagerErrors] = useState<ManagerErrorEntry[]>([]);
  const [managerErrorLogPath, setManagerErrorLogPath] = useState("");
  const [loadingManagerErrors, setLoadingManagerErrors] = useState(false);
  const [aboutOpen, setAboutOpen] = useState(false);
  const [appVersion, setAppVersion] = useState(FALLBACK_APP_VERSION);
  const [onboardingOpen, setOnboardingOpen] = useState(false);
  const [wslSetupOpen, setWslSetupOpen] = useState(false);
  const [wslStatus, setWslStatus] = useState<WslStatus | null>(null);
  const [migration, setMigration] = useState<MigrationSnapshot | null>(null);
  // Fermeture simple : le bandeau revient au prochain démarrage. Le masquage définitif, lui,
  // est un réglage enregistré (migration_banner_dismissed).
  const [migrationBannerClosed, setMigrationBannerClosed] = useState(false);
  const [createProjectOpen, setCreateProjectOpen] = useState(false);
  const [creationPrerequisites, setCreationPrerequisites] = useState<ProjectCreationPrerequisites | null>(null);
  const [loadingCreationPrerequisites, setLoadingCreationPrerequisites] = useState(false);
  const [sshDialogOpen, setSshDialogOpen] = useState(false);
  const [sshProvider, setSshProvider] = useState<"gitlab" | "github">("gitlab");
  const [sshKeys, setSshKeys] = useState<SshPublicKey[]>([]);
  const [selectedSshKeyName, setSelectedSshKeyName] = useState("");
  const [sshComment, setSshComment] = useState("");
  const [sshRegenerateMode, setSshRegenerateMode] = useState(false);
  const [sshRegenerateConfirmed, setSshRegenerateConfirmed] = useState(false);
  const [sshKeyBackup, setSshKeyBackup] = useState("");
  // Vide tant que l'utilisateur n'a pas choisi de projet : l'application s'ouvre sur l'accueil,
  // et Échap sur un projet éteint y revient en le refermant.
  const [selectedProjectName, setSelectedProjectName] = useState("");
  // Environnement Linux installé mais impossible à démarrer : le backend Windows a pris le relais.
  const [degradedBackendReason, setDegradedBackendReason] = useState("");
  const [wslBackend, setWslBackend] = useState(false);
  const [diskEncryption, setDiskEncryption] = useState<DiskEncryption | null>(null);
  // Base dont l'échéance est en cours de report, sous la forme `projet/base`.
  const [extendingRetention, setExtendingRetention] = useState("");
  // Erreur masquée par l'utilisateur : le bandeau revient seulement si le message change.
  const [dismissedError, setDismissedError] = useState("");

  const [selectedDb, setSelectedDb] = useState("");
  // Base choisie pour chaque projet pendant la session : un rafraîchissement, une sonde Postgres
  // lente ou un aller-retour entre projets ne ramène plus à la première base de la liste.
  const rememberedDatabases = useRef<Record<string, string>>(readRememberedDatabases());
  // Projet auquel appartient `selectedDb` : à l'ouverture d'un autre projet, la base affichée
  // est encore celle du précédent et ne doit pas servir de référence.
  const databaseOwner = useRef("");
  const [modules, setModules] = useState<ModuleInfo[]>([]);
  const [moduleRepositories, setModuleRepositories] = useState<ModuleRepository[]>([]);
  const [loadingModules, setLoadingModules] = useState(false);
  const [modulesContext, setModulesContext] = useState("");
  const [socleDialogOpen, setSocleDialogOpen] = useState(false);
  const [selectedSoclePresets, setSelectedSoclePresets] = useState<Set<string>>(new Set());
  const [socleCatalog, setSocleCatalog] = useState<SocleCatalog | null>(null);
  const [loadingSocleCatalog, setLoadingSocleCatalog] = useState(false);
  const [socleSearch, setSocleSearch] = useState("");
  const [soclePlan, setSoclePlan] = useState<SocleInstallPlan | null>(null);
  const [logDescriptionExpanded, setLogDescriptionExpanded] = useState(false);
  const [externalLogView, setExternalLogView] = useState<ExternalLogView | null>(null);
  const [loading, setLoading] = useState(false);
  const [openingOdoo, setOpeningOdoo] = useState(false);
  const [openingPostgresql, setOpeningPostgresql] = useState(false);
  const [desktopRuntime, setDesktopRuntime] = useState(false);
  const [repositoryOpen, setRepositoryOpen] = useState(false);
  const [repositoryWantedModules, setRepositoryWantedModules] = useState<string[]>([]);
  const [importingModuleSources, setImportingModuleSources] = useState(false);
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [repositoryBranch, setRepositoryBranch] = useState("");
  const [gitlabStatus, setGitlabStatus] = useState<GitLabStatus | null>(null);
  const [gitlabTokenOpen, setGitlabTokenOpen] = useState(false);
  const repositoryUrlError = moduleRepositoryUrlError(repositoryUrl);
  const [zipDialogOpen, setZipDialogOpen] = useState(false);
  const [createDbOpen, setCreateDbOpen] = useState(false);
  const [restoreDbOpen, setRestoreDbOpen] = useState(false);
  const [neutralizeDbOpen, setNeutralizeDbOpen] = useState(false);
  const [dropDbOpen, setDropDbOpen] = useState(false);
  const [duplicateDbOpen, setDuplicateDbOpen] = useState(false);
  const [dependenciesOpen, setDependenciesOpen] = useState(false);
  const [pendingDatabaseAction, setPendingDatabaseAction] = useState<PendingDatabaseAction | null>(null);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [updateAllDialogOpen, setUpdateAllDialogOpen] = useState(false);
  const [updateScope, setUpdateScope] = useState<"imported" | "all">("all");
  const [updateFilestoreStatus, setUpdateFilestoreStatus] = useState<FilestoreStatus | null>(null);
  const [updatePendingModules, setUpdatePendingModules] = useState<PendingModuleOperation[]>([]);
  const [updateLocalExcludedModules, setUpdateLocalExcludedModules] = useState<string[]>([]);
  const [missingModulesToIgnore, setMissingModulesToIgnore] = useState<Set<string>>(new Set());
  const [allowMissingFilestore, setAllowMissingFilestore] = useState(false);
  const [checkingUpdatePrerequisites, setCheckingUpdatePrerequisites] = useState(false);
  const [uninstallDialogOpen, setUninstallDialogOpen] = useState(false);
  const [pendingTranslationResetModules, setPendingTranslationResetModules] = useState<string[]>([]);
  const [adminPasswordOpen, setAdminPasswordOpen] = useState(false);
  const [testUserOpen, setTestUserOpen] = useState(false);
  const [fixExpirationOpen, setFixExpirationOpen] = useState(false);
  const [storedRikaCredentials, setStoredRikaCredentials] = useState<StoredRikaCredentials | null>(null);
  const [allTranslationsOpen, setAllTranslationsOpen] = useState(false);
  const [translationLanguages, setTranslationLanguages] = useState<{ code: string; name: string }[] | null>(null);
  const [selectedTranslationLanguages, setSelectedTranslationLanguages] = useState<Set<string>>(new Set());
  const [deleteCodeDialogOpen, setDeleteCodeDialogOpen] = useState(false);
  const [deleteCodeUninstallFirst, setDeleteCodeUninstallFirst] = useState(true);
  const [pendingUninstallModules, setPendingUninstallModules] = useState<string[]>([]);
  const [jobToCancelId, setJobToCancelId] = useState<number | null>(null);
  const [pendingDeleteCodeModules, setPendingDeleteCodeModules] = useState<string[]>([]);
  const [activeTab, setActiveTab] = useState("bases");
  const projectTabs = useRef<Record<string, string>>({});
  const [pendingCreatedProjectName, setPendingCreatedProjectName] = useState("");
  const [pendingCreatedDatabase, setPendingCreatedDatabase] = useState<{
    jobId: number;
    project: string;
    database: string;
  } | null>(null);
  const lastSynchronizedJobCompletion = useRef("");
  const modulesRequestGeneration = useRef(0);
  const schedule = useScheduledTimeouts();
  // Clic sur « Ouvrir Docker » : Docker Desktop met une minute à répondre, l'écran le dit en attendant.
  const [dockerStartRequestedAt, setDockerStartRequestedAt] = useState(0);
  const { toasts, pushToast, dismissToast } = useToasts();
  // Défini plus bas (il dépend de l'état de la vue) : la notification de fin d'action passe par ce relais.
  const openJobRef = useRef<((job: Job) => void) | null>(null);
  const openJobFromToast = useCallback((job: Job) => openJobRef.current?.(job), []);
  const { apiUnavailable, markApiSuccess, markApiFailure } = useApiAvailability();
  // Lue à la fin d'une action : la saison dépend des réglages, chargés plus bas.
  const seasonRef = useRef<Season | null>(null);
  const celebrateJobSuccess = useCallback(() => {
    if (seasonRef.current === "new-year") celebrateWithConfetti();
  }, []);
  const {
    jobs,
    selectedJobId,
    setSelectedJobId,
    hasRunningJobs,
    runningJobs,
    applyJobs,
    refreshJobs,
    trackCreatedJob,
    focusJob,
  } = useJobs({
    pushToast,
    markApiSuccess,
    markApiFailure,
    onJobSucceeded: celebrateJobSuccess,
    onOpenJob: openJobFromToast,
  });
  const pendingProjectNames = useRef(new Set<string>());
  const {
    overview,
    systemStatus,
    settings,
    setSettings,
    settingsDraft,
    setSettingsDraft,
    applySettings,
    initializing,
    initializationMessage,
    initializationError,
    backendDiagnostics,
    error,
    initializeApplication,
    applyOverview,
    commitSystemStatus,
    refreshOverview,
    refreshSystemStatus,
    loadSettings,
  } = useManagerState({
    pushToast,
    markApiSuccess,
    markApiFailure,
    applyJobs,
    setSelectedJobId,
    setSelectedProjectName,
    pendingProjectNames,
  });
  const selectionContext = JSON.stringify([overview?.workspace || "", selectedProjectName, selectedDb]);
  const [moduleSelection, setModuleSelection] = useState<{ context: string; names: Set<string> }>({
    context: selectionContext,
    names: new Set(),
  });
  const selectedModules = useMemo(
    () => (moduleSelection.context === selectionContext ? moduleSelection.names : new Set<string>()),
    [moduleSelection, selectionContext],
  );
  const setSelectedModules = useCallback<React.Dispatch<React.SetStateAction<Set<string>>>>(
    (update) =>
      setModuleSelection((current) => {
        const names = current.context === selectionContext ? current.names : new Set<string>();
        return { context: selectionContext, names: typeof update === "function" ? update(names) : update };
      }),
    [selectionContext],
  );
  useEffect(() => {
    setModuleSelection((current) =>
      current.context === selectionContext ? current : { context: selectionContext, names: new Set() },
    );
  }, [selectionContext]);
  useEffect(() => {
    if (selectedProjectName) {
      projectTabs.current[JSON.stringify([overview?.workspace || "", selectedProjectName])] = activeTab;
    }
  }, [activeTab, selectedProjectName, overview?.workspace]);
  useLiveUpdates({
    initializing,
    hasRunningJobs,
    dockerPollInterval: settings?.docker_poll_interval,
    refreshJobs,
    refreshOverview,
    refreshSystemStatus,
    applyOverview,
    commitSystemStatus,
  });
  const {
    update: appUpdate,
    availableUpdate,
    dismissUpdate,
    checkNow: checkForUpdate,
    checking: checkingUpdate,
    checkFailure: updateCheckFailure,
  } = useAppUpdate(!initializing && !apiUnavailable);
  // Une seule installation en cours, suivie par l'annonce comme par « À propos ».
  const updateInstaller = useUpdateInstaller(appUpdate);
  const onboardingPrompted = useRef(false);
  const wslSetupPrompted = useRef(false);
  const gitlabTokenChecked = useRef(false);
  const logOutputRef = useRef<HTMLPreElement>(null);
  const logAutoFollow = useRef(true);
  const lastLogOutputSource = useRef("");
  const logStreamRef = useRef<EventSource | null>(null);
  // Dernières lignes du flux de logs en direct, bornées ; null tant qu'aucune n'est arrivée.
  const logStreamLinesRef = useRef<string[] | null>(null);
  const logStreamFrameRef = useRef<number | null>(null);

  const stopLiveLogStream = useCallback(() => {
    logStreamRef.current?.close();
    logStreamRef.current = null;
    if (logStreamFrameRef.current !== null) window.clearTimeout(logStreamFrameRef.current);
    logStreamFrameRef.current = null;
  }, []);

  const scrollLogOutputToBottom = useCallback(() => {
    window.requestAnimationFrame(() => {
      const output = logOutputRef.current;
      if (output) output.scrollTop = output.scrollHeight;
    });
  }, []);

  const enableLogAutoFollow = useCallback(() => {
    logAutoFollow.current = true;
    scrollLogOutputToBottom();
  }, [scrollLogOutputToBottom]);

  const selectedProject = useMemo(
    () => overview?.projects.find((project) => project.name === selectedProjectName),
    [overview, selectedProjectName],
  );
  const selectedProjectOnline = selectedProject?.odoo_status === "running";
  const selectedAppIcon = settings?.interface_icon === "local" ? localIcon : appIcon;
  const odooDatabases = useMemo(
    () => (selectedProject?.databases || []).filter((database) => database !== "postgres"),
    [selectedProject],
  );

  const projectJobs = useMemo(
    () => jobs.filter((job) => job.project === selectedProjectName),
    [jobs, selectedProjectName],
  );
  const selectedJob = useMemo(
    () => projectJobs.find((job) => job.id === selectedJobId) || projectJobs[0],
    [projectJobs, selectedJobId],
  );
  const pendingProjectArrivals = useMemo(
    () =>
      jobs.filter(
        (job) =>
          isJobUnfinished(job) &&
          PROJECT_ARRIVAL_PREFIXES.some((prefix) => job.title.startsWith(prefix)) &&
          Boolean(job.project) &&
          !overview?.projects.some((project) => project.name === job.project),
      ),
    [jobs, overview?.projects],
  );
  const pendingSelectedProjectArrival = useMemo(
    () => pendingProjectArrivals.find((job) => job.project === selectedProjectName),
    [pendingProjectArrivals, selectedProjectName],
  );
  // Vue projet affichée (en-tête, onglets) ; sinon, l'accueil occupe la zone principale.
  const projectViewOpen = Boolean(selectedProject || pendingSelectedProjectArrival);
  const migrationCandidates = useMemo(
    () => (migration?.projects || []).filter((candidate) => !candidate.already_migrated),
    [migration],
  );
  // La proposition disparaît d'elle-même quand les projets ont quitté l'ancien dossier ; la
  // masquer ne fait que retirer le bandeau, jamais l'entrée des réglages.
  const migrationBannerVisible =
    Boolean(migration?.available) && migrationCandidates.length > 0 && !migration?.dismissed && !migrationBannerClosed;
  const traefikInstallRunning = jobs.some((job) => isJobUnfinished(job) && job.title === "Installer Traefik");
  const selectedSshKey = useMemo(
    () => sshKeys.find((key) => key.name === selectedSshKeyName) || sshKeys[0] || null,
    [selectedSshKeyName, sshKeys],
  );
  // Interface affinée : onglets dans l'en-tête et panneau arrondi. C'est l'interface par défaut.
  const refinedInterface = settings?.interface_layout !== "classic";
  const stickyHeader = settings?.sticky_header ?? false;
  const season = useSeason(settings?.seasonal_decorations !== false);
  const seasonResting = useSeasonResting(season);
  useEffect(() => {
    seasonRef.current = season;
    if (season === "new-year" && confettiPreviewRequested(window.location.search)) {
      celebrateWithConfetti({ everyTime: true });
    }
  }, [season]);
  // Sur grand écran, le panneau arrondi défile seul : barre latérale et en-tête restent en place.
  const wideScreen = useMediaQuery("(min-width: 1024px)");
  const [projectPanel, setProjectPanel] = useState<HTMLElement | null>(null);
  const panelScrollRoot = refinedInterface && wideScreen ? projectPanel : null;
  useProjectScroll(
    panelScrollRoot,
    overview?.workspace || "",
    selectedProjectName,
    activeTab,
    activeTab !== "modules" ||
      !selectedProjectOnline ||
      (!loadingModules && modulesContext === JSON.stringify([selectedProjectName, selectedDb])),
  );
  const { projectHeaderRef, projectHeaderHeight, projectTabsRef, projectTabsHeight, projectHeaderCompact } =
    useStickyProjectHeader(stickyHeader, projectViewOpen, selectedProject?.name, panelScrollRoot);
  const [setModuleSelectionBanner, moduleSelectionBannerHidden] = useHiddenBelowStickyHeader(
    stickyHeader,
    projectHeaderHeight,
    projectTabsHeight,
    panelScrollRoot,
  );

  const moduleByName = useMemo(() => new Map(modules.map((module) => [module.name, module])), [modules]);
  const installedSoclePresetIds = useMemo<Set<string>>(
    () => new Set<string>((socleCatalog?.apps ?? []).filter(socleAppInstalled).map((app) => app.id)),
    [socleCatalog],
  );
  const soclePresetsToInstall = useMemo(
    () =>
      Array.from(selectedSoclePresets)
        .filter((presetId) => !installedSoclePresetIds.has(presetId))
        .sort(),
    [selectedSoclePresets, installedSoclePresetIds],
  );
  const detectedImportedModules = useMemo(() => {
    const relevantJobs = jobs
      .filter((job) => job.project === selectedProject?.name && job.status === "done")
      .sort((left, right) => right.id - left.id);
    for (const job of relevantJobs) {
      if (job.result?.kind === "module_update") return [];
      if (job.result?.kind === "repository_modules") return job.result.modules || [];
      // Après un changement de branche, seuls les modules installés sont à mettre à jour.
      if (job.result?.kind === "repository_branch")
        return (job.result.modules || []).filter((name) => {
          const state = moduleByName.get(name)?.state;
          return state === "installed" || state === "to upgrade";
        });
    }
    return [];
  }, [jobs, moduleByName, selectedProject?.name]);
  const openSettingsDialog = useCallback(() => {
    setSettingsOpen(true);
    setStoredRikaCredentials(null);
    window.sdkDesktop
      ?.rikaCredentials()
      .then(setStoredRikaCredentials)
      .catch(() => setStoredRikaCredentials(null));
    const bridge = window.sdkDesktop;
    bridge
      ?.gitlabStatus()
      .then((status) => {
        setGitlabStatus(status);
        // Affiché tout de suite, puis confirmé par GitLab : un jeton expiré ne reste pas « Connecté ».
        if (status.connected) return bridge.gitlabCheck().then(setGitlabStatus);
      })
      .catch(() => setGitlabStatus(null));
    if (!settingsDraft) void loadSettings();
    void loadSshKeys();
    void loadManagerErrors();
  }, [loadSettings, settingsDraft]);

  const loadCreationPrerequisites = useCallback(async () => {
    setLoadingCreationPrerequisites(true);
    try {
      const payload = await api<ProjectCreationPrerequisites>("/api/system/project-creation-prerequisites");
      setCreationPrerequisites(payload);
      markApiSuccess();
      return payload;
    } catch (err) {
      markApiFailure(err);
      pushToast("error", err instanceof Error ? err.message : "Vérification GitLab impossible.");
      return null;
    } finally {
      setLoadingCreationPrerequisites(false);
    }
  }, [markApiFailure, markApiSuccess, pushToast]);

  const openCreateProjectDialog = useCallback(() => {
    setCreateProjectOpen(true);
    void loadCreationPrerequisites();
  }, [loadCreationPrerequisites]);

  const completeOnboarding = useCallback(async () => {
    try {
      const payload = await api<{ settings: ManagerSettings }>("/api/settings", {
        method: "POST",
        body: JSON.stringify({ onboarding_completed: true, create_workspace: true }),
      });
      applySettings(payload.settings);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Enregistrement impossible.");
    }
  }, [applySettings, pushToast]);

  const refreshAddonLinks = useCallback(async () => {
    const projectName = selectedProject?.name;
    if (!projectName) {
      setAddonLinks(null);
      return;
    }
    try {
      const payload = await api<AddonLinksStatus>(`/api/projects/${encodeURIComponent(projectName)}/addon-links`);
      setAddonLinks(payload);
    } catch {
      // Contrôle informatif : son échec ne doit pas bloquer l'ouverture du projet.
      setAddonLinks(null);
    }
  }, [selectedProject?.name]);

  useEffect(() => {
    setAddonLinks(null);
    void refreshAddonLinks();
  }, [refreshAddonLinks]);

  const refreshModules = useCallback(async () => {
    const projectName = selectedProject?.name;
    const generation = ++modulesRequestGeneration.current;
    if (!selectedProjectOnline || !projectName || !selectedDb || selectedDb === "postgres") {
      setModules([]);
      setModulesContext("");
      setModuleRepositories([]);
      setLoadingModules(false);
      return;
    }
    setLoadingModules(true);
    try {
      const payload = await api<{ modules: ModuleInfo[]; repositories?: ModuleRepository[] }>(
        `/api/projects/${encodeURIComponent(projectName)}/modules?db=${encodeURIComponent(selectedDb)}`,
      );
      if (generation !== modulesRequestGeneration.current) return;
      setModules(payload.modules);
      setModulesContext(JSON.stringify([projectName, selectedDb]));
      setModuleRepositories(payload.repositories ?? []);
      setSelectedModules((current) => {
        const available = new Set(payload.modules.map((module) => module.name));
        return new Set(Array.from(current).filter((name) => available.has(name)));
      });
    } catch (err) {
      if (generation !== modulesRequestGeneration.current) return;
      if (isProjectGone(err)) {
        // Projet supprimé entre-temps : pas d'erreur à montrer, la liste des projets suffit à se corriger.
        setModules([]);
        setModuleRepositories([]);
        void refreshOverview();
      } else {
        pushToast("error", err instanceof Error ? err.message : "Impossible de charger les modules.");
      }
    } finally {
      if (generation === modulesRequestGeneration.current) setLoadingModules(false);
    }
  }, [pushToast, refreshOverview, selectedDb, selectedProject?.name, selectedProjectOnline, setSelectedModules]);

  useEffect(() => {
    const completionKey = jobs
      .filter((job) => job.project === selectedProject?.name && !isJobUnfinished(job))
      .map((job) => `${job.id}:${job.status}:${job.finished_at || ""}`)
      .join("|");
    if (!completionKey || completionKey === lastSynchronizedJobCompletion.current) return;
    lastSynchronizedJobCompletion.current = completionKey;
    void Promise.all([refreshOverview(), refreshModules(), refreshAddonLinks()]);
  }, [jobs, refreshAddonLinks, refreshModules, refreshOverview, selectedProject?.name]);

  useEffect(() => {
    setDesktopRuntime(isDesktopRuntime());
    void applicationVersion().then(setAppVersion);
  }, []);

  useEffect(() => {
    if (
      initializing ||
      onboardingPrompted.current ||
      !overview ||
      !settings ||
      settings.onboarding_completed ||
      overview.projects.length > 0
    )
      return;
    onboardingPrompted.current = true;
    setOnboardingOpen(true);
    void loadCreationPrerequisites();
  }, [initializing, loadCreationPrerequisites, overview, settings]);

  // Sous Windows, les projets servis depuis C:\ sont 10 fois plus lents que dans
  // l'environnement Linux : la préparation est proposée dès qu'elle manque.
  useEffect(() => {
    const bridge = desktopBridge();
    if (initializing || !bridge?.wslStatus) return;
    bridge
      .wslStatus()
      .then(setWslStatus)
      .catch(() => setWslStatus(null));
  }, [initializing]);

  // Le repli sur le backend Windows se décide au démarrage : l'interface dit pourquoi le poste
  // est redevenu lent, au lieu de laisser l'utilisateur le découvrir à l'usage.
  useEffect(() => {
    const bridge = desktopBridge();
    if (initializing || !bridge?.backendMode) return;
    bridge
      .backendMode()
      .then((mode) => {
        setDegradedBackendReason(mode?.degradedReason || "");
        setWslBackend(Boolean(mode?.wsl));
      })
      .catch(() => setDegradedBackendReason(""));
  }, [initializing]);

  // Jeton GitLab expiré ou expirant dans la semaine : dit au lancement, pas à la première recherche ratée.
  useEffect(() => {
    const bridge = desktopBridge();
    if (initializing || !bridge || gitlabTokenChecked.current) return;
    gitlabTokenChecked.current = true;
    bridge
      .gitlabCheck()
      .then((status) => {
        setGitlabStatus(status);
        const notice = gitlabTokenNotice(status);
        if (!notice) return;
        pushToast("info", notice.expired ? `${notice.text} La recherche de dépôts est en pause.` : notice.text, {
          action: { label: "Remplacer le jeton", onClick: () => setGitlabTokenOpen(true) },
        });
      })
      .catch(() => undefined);
  }, [initializing, pushToast]);

  // Disque qui porte le dossier des projets : relu quand ce dossier change.
  const workspacePath = systemStatus?.workspace ?? "";
  // Bandeau iCloud masqué pour ce dossier des projets : il revient si le dossier change.
  const [icloudNoticeDismissedFor, dismissICloudNotice] = useDismissedNotice("icloud");
  // Bandeau du chiffrement masqué pour 30 jours seulement : c'est le risque le plus grave, il revient.
  const [encryptionNoticeDismissedAt, dismissEncryptionNotice] = useDismissedNotice("disk-encryption");
  useEffect(() => {
    const bridge = desktopBridge();
    if (initializing || !workspacePath || !bridge?.diskEncryption) return;
    bridge
      .diskEncryption(workspacePath)
      .then(setDiskEncryption)
      .catch(() => setDiskEncryption(null));
  }, [initializing, workspacePath]);

  // Bases supprimées automatiquement dans la semaine, tous projets confondus.
  const retentionDeletions = useMemo(() => upcomingDeletions(overview?.projects ?? []), [overview]);

  // Une notification du système une semaine avant, puis la veille : une seule fois par palier.
  useEffect(() => {
    for (const deletion of retentionDeletions) {
      const key = notificationKey(deletion);
      try {
        if (window.localStorage.getItem(key)) continue;
        window.localStorage.setItem(key, "1");
      } catch {
        continue;
      }
      const when = deletionLabel(deletion.expiresAt).text.toLowerCase();
      void sendSystemNotification(
        `Base ${when}`,
        `${deletion.project} · ${deletion.db}. Ouvre SDK Local Manager pour la garder 30 jours de plus.`,
      ).catch(() => {
        // Une permission refusée ne doit pas gêner l'affichage.
      });
    }
  }, [retentionDeletions]);

  // Une base après l'autre : un seul message à la fin, qu'on en garde une ou toute une liste.
  const extendDatabasesRetention = useCallback(
    async (databases: { project: string; db: string }[]) => {
      const kept: { db: string; expiresAt: number }[] = [];
      const failures: string[] = [];
      for (const { project, db } of databases) {
        setExtendingRetention(`${project}/${db}`);
        try {
          const result = await api<{ database: string; expires_at: number }>(
            `/api/projects/${encodeURIComponent(project)}/database-retention`,
            { method: "POST", body: JSON.stringify({ db }) },
          );
          kept.push({ db, expiresAt: result.expires_at });
        } catch (err) {
          failures.push(
            `${db} : ${err instanceof Error ? err.message : "la base n’a pas pu être gardée plus longtemps."}`,
          );
        }
      }
      setExtendingRetention("");
      if (kept.length === 1) {
        pushToast("success", `La base ${kept[0].db} est gardée jusqu’au ${deletionDate(kept[0].expiresAt)}.`);
      } else if (kept.length > 1) {
        const dates = new Set(kept.map((base) => deletionDate(base.expiresAt)));
        pushToast(
          "success",
          dates.size === 1
            ? `${kept.length} bases sont gardées jusqu’au ${[...dates][0]}.`
            : `${kept.length} bases sont gardées 30 jours de plus.`,
        );
      }
      if (failures.length) pushToast("error", failures.join("\n"));
      if (kept.length) void refreshOverview();
      return failures.length === 0;
    },
    [pushToast, refreshOverview],
  );

  useEffect(() => {
    if (wslSetupPrompted.current || !wslStatus || !isWslSetupPending(wslStatus, appVersion)) return;
    wslSetupPrompted.current = true;
    setWslSetupOpen(true);
  }, [appVersion, wslStatus]);

  useEffect(() => {
    if (!pendingCreatedProjectName || !overview) return;
    const created = overview.projects.find((project) => project.name === pendingCreatedProjectName);
    if (created) {
      pendingProjectNames.current.delete(pendingCreatedProjectName);
      setSelectedProjectName(created.name);
      setSelectedDb(firstOdooDatabase(created));
      setPendingCreatedProjectName("");
      return;
    }
    const job = jobs.find(
      (item) => item.project === pendingCreatedProjectName && item.title.startsWith("Créer le projet "),
    );
    if (job?.status !== "error") return;
    pendingProjectNames.current.delete(pendingCreatedProjectName);
    setSelectedProjectName((currentName) => (currentName === pendingCreatedProjectName ? "" : currentName));
    setPendingCreatedProjectName("");
  }, [jobs, overview, pendingCreatedProjectName]);

  useEffect(() => {
    if (!pendingCreatedDatabase || !overview) return;
    const job = jobs.find((item) => item.id === pendingCreatedDatabase.jobId);
    if (!job || job.status === "error") {
      if (job?.status === "error") setPendingCreatedDatabase(null);
      return;
    }
    if (job.status !== "done") return;
    const project = overview.projects.find((item) => item.name === pendingCreatedDatabase.project);
    if (!project?.databases.includes(pendingCreatedDatabase.database)) return;

    setSelectedProjectName(project.name);
    chooseDatabase(pendingCreatedDatabase.database, project.name);
    setActiveTab("modules");
    setPendingCreatedDatabase(null);
    pushToast("success", `Base ${pendingCreatedDatabase.database} prête. La liste des modules est disponible.`);
  }, [jobs, overview, pendingCreatedDatabase, pushToast]);

  useEffect(() => {
    if (!selectedProject) return;
    const remembered = rememberedDatabases.current[selectedProject.name];
    const sameProject = databaseOwner.current === selectedProject.name;
    databaseOwner.current = selectedProject.name;
    setSelectedDb((current) =>
      databaseToKeep(selectedProject.databases, sameProject ? current : remembered || "", remembered),
    );
  }, [selectedProject]);

  useEffect(() => stopLiveLogStream, [stopLiveLogStream]);

  useEffect(() => {
    stopLiveLogStream();
  }, [selectedProject?.name, stopLiveLogStream]);

  useEffect(() => {
    refreshModules();
  }, [refreshModules]);

  async function createJob(action: string, payload: Record<string, unknown> = {}, launchedMessage?: string) {
    const useGlobalLoading = action !== "repository_modules" && action !== "module_sources";
    if (useGlobalLoading) setLoading(true);
    void requestTaskNotificationPermission().catch(() => {
      // The in-app completion toast remains available if system notifications are refused.
    });
    try {
      const result = await api<{ job: Job }>("/api/jobs", {
        method: "POST",
        body: JSON.stringify({ action, ...payload }),
      });
      trackCreatedJob(result.job);
      setExternalLogView(null);
      enableLogAutoFollow();
      if (result.job.status === "queued") {
        pushToast(
          "info",
          `Action en attente : ${result.job.title}${result.job.waiting_for ? ` (${result.job.waiting_for.toLowerCase()})` : ""}. Elle démarrera automatiquement.`,
          { key: `job:${result.job.id}` },
        );
      } else {
        pushToast("success", launchedMessage || `Action lancée : ${result.job.title}`, {
          action: launchedMessage ? { label: "Voir dans Activité", onClick: () => setActiveTab("logs") } : undefined,
          key: `job:${result.job.id}`,
        });
      }
      void refreshJobs();
      return result.job;
    } catch (err) {
      const message = err instanceof Error ? err.message : "Action impossible.";
      pushToast(
        "error",
        action === "container_command" && message === "Action inconnue."
          ? "Le service local ne connaît pas encore les commandes Odoo. Redémarre le service puis réessaie."
          : message,
      );
      return null;
    } finally {
      if (useGlobalLoading) setLoading(false);
    }
  }

  async function loadSocleCatalog() {
    if (!selectedProject) return;
    setLoadingSocleCatalog(true);
    try {
      const params = new URLSearchParams(canUseDb ? { db: selectedDb } : {});
      setSocleCatalog(
        await api<SocleCatalog>(`/api/projects/${encodeURIComponent(selectedProject.name)}/socle?${params}`),
      );
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de charger le catalogue d’applications.");
    } finally {
      setLoadingSocleCatalog(false);
    }
  }

  function openSocleDialog() {
    setSelectedSoclePresets(new Set());
    setSocleSearch("");
    setSoclePlan(null);
    setSocleDialogOpen(true);
    void loadSocleCatalog();
  }

  function openRepositoryImport(wantedModules: string[] = []) {
    setRepositoryWantedModules(wantedModules);
    setRepositoryOpen(true);
  }

  /** Un import par dépôt trouvé : les actions d'un même projet s'enchaînent, chacune tout ou rien. */
  async function importModuleSources(groups: ModuleSourceGroup[]) {
    if (!selectedProject || importingModuleSources) return;
    setImportingModuleSources(true);
    try {
      let created = 0;
      for (const group of groups) {
        const job = await createJob("repository_modules", {
          project: selectedProject.name,
          url: group.repository.url,
          branch: group.repository.branch,
          modules: group.modules.map((module) => module.name).join(","),
          // Le serveur refuse l'import si la branche a bougé depuis la recherche.
          commit: group.repository.commit,
        });
        if (job) created += 1;
      }
      if (created) {
        setDependenciesOpen(false);
        setActiveTab("logs");
      }
    } finally {
      setImportingModuleSources(false);
    }
  }

  function openZipImport() {
    setZipDialogOpen(true);
  }

  async function convertWslAddonLinks() {
    if (!selectedProject) return;
    const job = await createJob("convert_wsl_addon_links", { project: selectedProject.name });
    if (job) setActiveTab("logs");
  }

  // Le bandeau et la carte Docker passent sur « Docker démarre… » : pas de notification en plus.
  function markDockerStarting() {
    setDockerStartRequestedAt(Date.now());
    schedule(() => setDockerStartRequestedAt(0), DOCKER_START_WAIT_MS);
  }

  async function requestDockerStart() {
    setLoading(true);
    try {
      const result = await api<{ ok: boolean; message: string }>("/api/system/docker/start", { method: "POST" });
      if (result.ok) markDockerStarting();
      else pushToast("error", result.message || "Impossible de démarrer Docker.");
      schedule(refreshSystemStatus, 1500);
      schedule(refreshSystemStatus, 5000);
    } catch (err) {
      if (err instanceof ApiUnavailableError && isDesktopRuntime()) {
        try {
          await openDockerDesktopNative();
          markDockerStarting();
          schedule(refreshSystemStatus, 3000);
          return;
        } catch (nativeError) {
          pushToast(
            "error",
            nativeError instanceof Error ? nativeError.message : "Impossible d'ouvrir Docker Desktop.",
          );
          return;
        }
      }
      pushToast("error", err instanceof Error ? err.message : "Impossible de démarrer Docker.");
    } finally {
      setLoading(false);
    }
  }

  async function openUrl(url?: string) {
    try {
      const opened = await openExternalUrl(url);
      if (!opened) pushToast("error", "Lien impossible à ouvrir depuis l'application.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Lien impossible à ouvrir depuis l'application.");
    }
  }

  async function openFolder(folder: string) {
    try {
      if (!(await openDesktopFolder(folder))) pushToast("error", "Le dossier s'ouvre depuis l'application de bureau.");
    } catch (err) {
      pushToast("error", desktopErrorMessage(err, "Impossible d'ouvrir le dossier."));
    }
  }

  async function openPostgresqlConsole() {
    const db = selectedDatabaseOrNotify("la console PostgreSQL");
    if (!db || !selectedProject || openingPostgresql) return;
    setOpeningPostgresql(true);
    try {
      const result = await api<{ ok: boolean; message: string }>(
        `/api/projects/${encodeURIComponent(selectedProject.name)}/postgresql/open`,
        {
          method: "POST",
          body: JSON.stringify({ db }),
        },
      );
      pushToast("success", result.message || "Console PostgreSQL ouverte.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible d’ouvrir la console PostgreSQL.");
    } finally {
      setOpeningPostgresql(false);
    }
  }

  async function requestTraefikInstall() {
    if (traefikInstallRunning) return;
    if (!systemStatus?.docker.running) {
      pushToast("error", "Installe et démarre Docker avant d'installer Traefik.");
      return;
    }
    const prerequisites = creationPrerequisites || (await loadCreationPrerequisites());
    if (!prerequisites?.git_available) {
      pushToast("error", "Installe Git avant d'installer Traefik.");
      return;
    }
    const job = await createJob("install_traefik");
    if (job) {
      schedule(refreshSystemStatus, 2500);
      schedule(refreshOverview, 4000);
    }
  }

  // Les projets restés sur C:\ démarrent 10 fois plus lentement : la migration les copie
  // dans l'environnement Linux et laisse l'original intact.
  const refreshMigration = useCallback(async () => {
    try {
      setMigration(await api<MigrationSnapshot>("/api/system/migration"));
    } catch {
      setMigration(null);
    }
  }, []);

  useEffect(() => {
    if (!initializing) void refreshMigration();
  }, [initializing, refreshMigration]);

  async function requestProjectMigration(project: string, force = false) {
    const job = await createJob("migrate_project", { project, force });
    if (job) {
      schedule(refreshMigration, 3000);
      schedule(refreshOverview, 4000);
    }
  }

  async function stopProjectFromSidebar(name: string) {
    const job = await createJob("stop_project", { project: name });
    if (job) {
      schedule(refreshOverview, 1200);
      schedule(refreshSystemStatus, 1600);
    }
  }

  async function startProject(project: Project) {
    const job = await createJob("start_project", { project: project.name });
    if (job) {
      schedule(refreshOverview, 1800);
      schedule(refreshSystemStatus, 2200);
    }
  }

  /**
   * Bascule d'un clic vers l'interface affinée et l'en-tête fixe.
   *
   * La proposition est retirée dans la même requête : revenir ensuite à l'interface classique
   * depuis les paramètres est un choix, qu'elle ne doit pas venir contester.
   */
  async function switchToRefinedInterface() {
    try {
      const payload = await api<{ settings: ManagerSettings }>("/api/settings", {
        method: "POST",
        body: JSON.stringify({
          interface_layout: "refined",
          sticky_header: true,
          beta_interface_banner_dismissed: true,
        }),
      });
      applySettings(payload.settings);
      pushToast(
        "success",
        "Nouvelle interface activée. Retour à l’interface classique possible dans Paramètres, section Apparence.",
      );
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de changer d’interface.");
    }
  }

  async function dismissRefinedInterfaceProposal() {
    try {
      const payload = await api<{ settings: ManagerSettings }>("/api/settings", {
        method: "POST",
        body: JSON.stringify({ beta_interface_banner_dismissed: true }),
      });
      applySettings(payload.settings);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de masquer la proposition.");
    }
  }

  /** Masque la proposition pour de bon. Seul ce réglage part : les autres sont verrouillés pendant un job. */
  async function dismissMigrationProposal() {
    try {
      const payload = await api<{ settings: ManagerSettings }>("/api/settings", {
        method: "POST",
        body: JSON.stringify({ migration_banner_dismissed: true }),
      });
      applySettings(payload.settings);
      await refreshMigration();
      pushToast("success", "Proposition masquée. Les projets restent copiables depuis les paramètres.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de masquer la proposition.");
    }
  }

  // Sous WSL, le Traefik de Docker Desktop occupe le port 80 du réseau partagé de la VM.
  async function requestLegacyTraefikStop() {
    setLoading(true);
    try {
      const result = await desktopBridge()?.stopLegacyTraefik?.();
      pushToast("success", result?.message || "Ancien Traefik arrêté.");
      schedule(refreshSystemStatus, 1500);
    } catch (err) {
      pushToast("error", desktopErrorMessage(err, "Impossible d’arrêter l’ancien Traefik."));
    } finally {
      setLoading(false);
    }
  }

  // Une création interrompue laisse son dossier de préparation : 6,8 Go relevés sur un poste.
  async function requestStagingCleanup() {
    const job = await createJob("cleanup_staging");
    if (job) schedule(refreshSystemStatus, 2500);
  }

  async function loadSshKeys() {
    try {
      const payload = await api<{ keys: SshPublicKey[] }>("/api/system/ssh-keys");
      setSshKeys(payload.keys);
      setSelectedSshKeyName((current) => {
        if (payload.keys.some((key) => key.name === current)) return current;
        return payload.keys.find((key) => key.name === "id_ed25519.pub")?.name || payload.keys[0]?.name || "";
      });
      return payload.keys;
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de lire les clés SSH.");
      return [];
    }
  }

  async function loadManagerErrors() {
    setLoadingManagerErrors(true);
    try {
      const payload = await api<{ entries: ManagerErrorEntry[]; path: string }>("/api/errors");
      setManagerErrors(payload.entries);
      setManagerErrorLogPath(payload.path);
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible de charger le journal d’erreurs.");
    } finally {
      setLoadingManagerErrors(false);
    }
  }

  async function openSshAssistant(regenerate = false, provider: "gitlab" | "github" = "gitlab") {
    setSshProvider(provider);
    setSshRegenerateMode(false);
    setSshRegenerateConfirmed(false);
    setSshKeyBackup("");
    setSshDialogOpen(true);
    const keys = await loadSshKeys();
    if (regenerate && keys.length) startSshKeyRegeneration(keys);
  }

  function startSshKeyRegeneration(keys: SshPublicKey[] = sshKeys) {
    // Reprend le commentaire de la clé actuelle (souvent l'e-mail) pour identifier la nouvelle clé de la même façon.
    const current = keys.find((key) => key.name === "id_ed25519.pub") || keys[0];
    const currentComment = current?.public_key.split(/\s+/).slice(2).join(" ") || "";
    if (currentComment && !sshComment.trim()) setSshComment(currentComment);
    setSshRegenerateConfirmed(false);
    setSshRegenerateMode(true);
  }

  async function requestProjectCreation(payload: Record<string, unknown>) {
    const projectName = String(payload.name || "").trim();
    const job = await createJob("create_project", payload);
    if (!job) return false;
    pendingProjectNames.current.add(projectName);
    setPendingCreatedProjectName(projectName);
    setSelectedProjectName(projectName);
    setSelectedDb("");
    setCreateProjectOpen(false);
    setOnboardingOpen(false);
    setActiveTab("logs");
    if (!settings?.onboarding_completed) await completeOnboarding();
    schedule(refreshOverview, 2500);
    return true;
  }

  function selectedDatabaseOrNotify(action: string) {
    if (!selectedProject) {
      pushToast("error", `Sélectionne un projet avant de lancer ${action}.`);
      return "";
    }
    if (!canUseDb) {
      pushToast(
        "error",
        `Sélectionne une base Odoo avant de lancer ${action}. La base technique postgres n'est pas utilisable ici.`,
      );
      return "";
    }
    return selectedDb;
  }

  async function requestUpdateAllOdooModules() {
    const db = selectedDatabaseOrNotify("la MAJ complète Odoo");
    if (!db || !selectedProject) return;
    setAllowMissingFilestore(false);
    setUpdateFilestoreStatus(null);
    setUpdatePendingModules([]);
    setUpdateLocalExcludedModules([]);
    setMissingModulesToIgnore(new Set());
    setUpdateScope(detectedImportedModules.length ? "imported" : "all");
    setCheckingUpdatePrerequisites(true);
    try {
      const diagnostics = await api<ProjectDiagnostics>(
        `/api/projects/${encodeURIComponent(selectedProject.name)}/diagnostics?db=${encodeURIComponent(db)}`,
      );
      const database = diagnostics.databases?.find((item) => item.name === db);
      setUpdateFilestoreStatus(database?.filestore || null);
      setUpdatePendingModules(
        database?.pending_modules ||
          (database?.pending_missing_modules || []).map((name) => ({
            name,
            state: "en attente",
            code_available: false,
          })),
      );
      setUpdateLocalExcludedModules(database?.local_excluded_modules || database?.ignored_missing_modules || []);
    } catch (err) {
      pushToast("info", err instanceof Error ? err.message : "La vérification des fichiers joints a échoué.");
    } finally {
      setCheckingUpdatePrerequisites(false);
      setUpdateAllDialogOpen(true);
    }
  }

  async function switchToProjectFolder(folder: string) {
    try {
      const payload = await api<{ settings: ManagerSettings }>("/api/settings", {
        method: "POST",
        body: JSON.stringify({ workspace: folder }),
      });
      // Sans ça, le prochain enregistrement des paramètres renverrait l'ancien dossier.
      setSettings(payload.settings);
      await refreshAllViews();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Impossible d’utiliser ce dossier.");
    }
  }

  async function refreshAllViews() {
    await Promise.all([refreshOverview(), refreshSystemStatus(), refreshJobs()]);
  }

  const handleLogOutputScroll = useCallback(() => {
    const output = logOutputRef.current;
    if (!output) return;
    const distanceFromBottom = output.scrollHeight - output.scrollTop - output.clientHeight;
    logAutoFollow.current = distanceFromBottom <= 48;
  }, []);

  function showLogs(raw = false) {
    if (!selectedProject) return;
    const projectName = selectedProject.name;
    stopLiveLogStream();
    logStreamLinesRef.current = null;
    setExternalLogView({
      title: `Journal Odoo${raw ? " (traces complètes)" : ""} - ${projectName}`,
      content: "Ouverture du journal Odoo en direct…",
      project: projectName,
      logs: raw ? "full" : "summary",
    });
    enableLogAutoFollow();
    if (typeof EventSource === "undefined") {
      pushToast("error", "Le journal Odoo en direct n’est pas disponible dans cet environnement.");
      return;
    }
    const source = new EventSource(
      withApiToken(`${API_BASE}/api/projects/${encodeURIComponent(projectName)}/logs/stream${raw ? "?raw=1" : ""}`),
    );
    logStreamRef.current = source;
    const renderLines = () => {
      if (logStreamRef.current !== source || !logStreamLinesRef.current) return;
      const content = logStreamLinesRef.current.join("\n");
      setExternalLogView((current) => (current && current.project === projectName ? { ...current, content } : current));
    };
    source.addEventListener("log", (event) => {
      let line = "";
      try {
        line = (JSON.parse((event as MessageEvent<string>).data) as { line?: string }).line || "";
      } catch {
        return;
      }
      const lines = logStreamLinesRef.current ?? [];
      lines.push(line);
      if (lines.length > LIVE_LOG_MAX_LINES) lines.splice(0, lines.length - LIVE_LOG_MAX_LINES);
      logStreamLinesRef.current = lines;
      // Une rafale de lignes ne redessine la sortie qu'une fois par intervalle.
      if (logStreamFrameRef.current !== null) return;
      logStreamFrameRef.current = window.setTimeout(() => {
        logStreamFrameRef.current = null;
        renderLines();
      }, LIVE_LOG_RENDER_MS);
    });
    source.addEventListener("log_end", () => {
      if (logStreamRef.current !== source) return;
      // Les dernières lignes attendaient peut-être l'image suivante : elles s'affichent avant l'arrêt.
      renderLines();
      stopLiveLogStream();
    });
    source.onerror = () => {
      if (logStreamRef.current === source)
        pushToast("error", "Le journal Odoo a été interrompu. Reconnexion en cours…");
    };
  }

  /** Ouvre le suivi d'une action : son projet, puis l'onglet Activité sur cette action. */
  function followJob(job: Job) {
    if (job.project) {
      setSelectedProjectName(job.project);
      setSelectedDb((currentDb) => currentDb || "postgres");
    }
    selectJob(job.id);
    setActiveTab("logs");
  }
  useEffect(() => {
    openJobRef.current = followJob;
  });

  function selectJob(jobId: number) {
    stopLiveLogStream();
    setExternalLogView(null);
    enableLogAutoFollow();
    focusJob(jobId);
  }

  function requestUninstall(moduleNames: string[]) {
    const installed = moduleNames.filter(
      (name) => modules.find((module) => module.name === name)?.state === "installed",
    );
    if (!installed.length) {
      pushToast("error", "Sélectionne au moins un module installé.");
      return;
    }
    setPendingUninstallModules(installed);
    setUninstallDialogOpen(true);
  }

  function requestTranslationReset(moduleNames: string[]) {
    const installed = moduleNames.filter(
      (name) => modules.find((module) => module.name === name)?.state === "installed",
    );
    if (!installed.length) {
      pushToast("error", "Sélectionne au moins un module installé.");
      return;
    }
    setPendingTranslationResetModules(installed);
  }

  async function openAllTranslationsReset() {
    const db = selectedDatabaseOrNotify("la réinitialisation des traductions");
    if (!db || !selectedProject) return;
    setTranslationLanguages(null);
    setSelectedTranslationLanguages(new Set());
    setAllTranslationsOpen(true);
    try {
      const params = new URLSearchParams({ db });
      const result = await api<{ languages: { code: string; name: string }[] }>(
        `/api/projects/${encodeURIComponent(selectedProject.name)}/languages?${params}`,
      );
      setTranslationLanguages(result.languages);
      setSelectedTranslationLanguages(new Set(result.languages.map((language) => language.code)));
    } catch (err) {
      setTranslationLanguages([]);
      pushToast("error", err instanceof Error ? err.message : "Impossible de lire les langues installées.");
    }
  }

  /** Choix explicite d'une base : affiché tout de suite et retenu pour ce projet pendant la session. */
  function chooseDatabase(db: string, projectName = selectedProject?.name) {
    setSelectedDb(db);
    if (!projectName || !db || db === "postgres") return;
    if (projectName === selectedProject?.name) databaseOwner.current = projectName;
    rememberedDatabases.current = { ...rememberedDatabases.current, [projectName]: db };
    writeRememberedDatabases(rememberedDatabases.current);
  }

  // Une liste vide conserve la base de travail pendant une sonde lente. Une suppression réussie l'oublie.
  const droppedDatabases = useRef(new Map<number, { project: string; db: string }>());
  useEffect(() => {
    for (const job of jobs) {
      const dropped = droppedDatabases.current.get(job.id);
      if (!dropped || isJobActive(job)) continue;
      droppedDatabases.current.delete(job.id);
      if (job.status !== "done") continue;
      if (rememberedDatabases.current[dropped.project] === dropped.db) {
        const { [dropped.project]: _forgotten, ...others } = rememberedDatabases.current;
        rememberedDatabases.current = others;
        writeRememberedDatabases(others);
      }
      if (selectedProject?.name === dropped.project)
        setSelectedDb((current) => (current === dropped.db ? "" : current));
    }
  }, [jobs, selectedProject?.name]);

  async function dropDatabase(project: string, db: string) {
    const job = await createJob("drop_database", { project, db });
    if (!job) return false;
    droppedDatabases.current.set(job.id, { project, db });
    return true;
  }

  function executeDatabaseAction(action: DatabaseMenuAction) {
    if (action === "regenerate_assets") void regenerateOdooAssets();
    else if (action === "reset_translations") void openAllTranslationsReset();
    else if (action === "neutralize") setNeutralizeDbOpen(true);
    else if (action === "admin_password") setAdminPasswordOpen(true);
    else if (action === "test_user") setTestUserOpen(true);
    else if (action === "fix_expiration") setFixExpirationOpen(true);
    else if (action === "psql") void openPostgresqlConsole();
    else if (action === "dependencies") setDependenciesOpen(true);
    else if (action === "duplicate") setDuplicateDbOpen(true);
    else if (action === "drop") setDropDbOpen(true);
  }

  async function regenerateOdooAssets() {
    const db = selectedDatabaseOrNotify("la régénération des ressources d’affichage");
    if (!db || !selectedProject) return;
    await createJob(
      "regenerate_assets",
      { project: selectedProject.name, db },
      "Régénération lancée : Odoo s’arrête quelques secondes, recharge sa page une fois terminée. Suivi dans Activité.",
    );
  }

  function requestDeleteCode(moduleNames: string[]) {
    const removable = moduleNames.filter((name) => {
      const moduleInfo = modules.find((candidate) => candidate.name === name);
      return moduleInfo?.removable && moduleInfo.removal_mode !== "link_only";
    });
    if (!removable.length) {
      pushToast("error", "Sélectionne au moins un module supprimable du dossier addons.");
      return;
    }
    if (removable.length < moduleNames.length) {
      pushToast("info", "Certains modules protégés ont été ignorés.");
    }
    setPendingDeleteCodeModules(removable);
    setDeleteCodeUninstallFirst(Boolean(canUseDb));
    setDeleteCodeDialogOpen(true);
  }

  async function restoreDatabaseBackup(payload: RestoreDatabasePayload, onProgress: (progress: number) => void) {
    setLoading(true);
    void requestTaskNotificationPermission().catch(() => {
      // The in-app completion toast remains available if system notifications are refused.
    });
    try {
      const result = await uploadDatabaseBackup(payload, onProgress);
      trackCreatedJob(result.job);
      setExternalLogView(null);
      enableLogAutoFollow();
      setRestoreDbOpen(false);
      setActiveTab("logs");
      pushToast("success", `Restauration lancée : ${payload.db}`);
      await refreshJobs();
      schedule(refreshOverview, 2500);
      return true;
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Restauration impossible.");
      return false;
    } finally {
      setLoading(false);
    }
  }

  async function restoreRemoteBackup(payload: RestoreRemoteBackupPayload) {
    const job = await createJob("restore_remote_backup", payload);
    if (!job) return false;
    setRestoreDbOpen(false);
    setActiveTab("logs");
    schedule(refreshOverview, 2500);
    return true;
  }

  const selectedModuleList = useMemo(() => Array.from(selectedModules), [selectedModules]);
  const selectedInstalledModuleList = useMemo(
    () => selectedModuleList.filter((name) => moduleByName.get(name)?.state === "installed"),
    [moduleByName, selectedModuleList],
  );
  const selectedInstallableModuleList = useMemo(
    () => selectedModuleList.filter((name) => moduleByName.get(name)?.state !== "installed"),
    [moduleByName, selectedModuleList],
  );
  const selectedRemovableModuleList = useMemo(
    () =>
      selectedModuleList.filter((name) => {
        const moduleInfo = moduleByName.get(name);
        return moduleInfo?.removable && moduleInfo.removal_mode !== "link_only";
      }),
    [moduleByName, selectedModuleList],
  );
  const selectedProjectReady = Boolean(selectedProject);
  const projectLifecycleJobs = projectJobs.filter(
    (job) =>
      isJobUnfinished(job) &&
      (job.title === `Démarrer ${selectedProjectName}` || job.title === `Arrêter ${selectedProjectName}`),
  );
  const selectedProjectLifecycleJob = projectLifecycleJobs.find(isJobActive) ?? projectLifecycleJobs[0];
  const selectedProjectStarting = selectedProjectLifecycleJob?.title.startsWith("Démarrer ") ?? false;
  // Projet démarré sans aucune base : seuls les onglets Bases et Réglages ont un sens, et la
  // création de base devient l'étape recommandée. `selectedDb` reste renseigné pendant une sonde
  // Postgres momentanément vide : il évite de masquer les onglets d'un projet qui a des bases.
  const awaitingFirstDatabase = selectedProjectOnline && odooDatabases.length === 0 && !selectedDb;
  // Un projet tout juste créé n'a pas encore de base, mais son journal de création se consulte.
  const selectedProjectHasJobs = projectJobs.length > 0;
  const projectTabVisible: Record<string, boolean> = {
    bases: selectedProjectReady,
    modules: selectedProjectReady && !awaitingFirstDatabase,
    // Projet arrêté : l'activité reste visible, elle explique souvent pourquoi il ne démarre pas.
    tickets: (selectedProjectReady && !awaitingFirstDatabase) || Boolean(selectedProject?.ticket_annexes?.length),
    logs: !awaitingFirstDatabase || selectedProjectHasJobs,
    actions: true,
  };
  // Actions en cours du projet ouvert ; celles des autres projets sont signalées dans la barre latérale.
  const selectedProjectRunningJobs = useMemo(
    () => (projectViewOpen ? runningJobs.filter((job) => job.project === selectedProjectName) : []),
    [projectViewOpen, runningJobs, selectedProjectName],
  );

  // Un onglet masqué ne reste jamais actif.
  useEffect(() => {
    if (pendingSelectedProjectArrival && (activeTab === "bases" || activeTab === "modules")) {
      setActiveTab("logs");
    }
    if (awaitingFirstDatabase && (activeTab === "modules" || (activeTab === "logs" && !selectedProjectHasJobs))) {
      setActiveTab("bases");
    }
  }, [activeTab, awaitingFirstDatabase, pendingSelectedProjectArrival, selectedProjectHasJobs]);
  // Sans projet ouvert, les onglets n'offrent que des panneaux vides : l'accueil prend la place.
  const showWelcome = !projectViewOpen;
  const dockerRunning = Boolean(systemStatus?.docker.running);
  const docker = dockerSummary(systemStatus?.docker, dockerStartRequestedAt > 0);

  useEffect(() => {
    if (showWelcome || !selectedProject) return;
    function backToWelcomeOnEscape(event: KeyboardEvent) {
      // Une fenêtre ou un menu Radix consomme déjà Échap ; un champ de saisie le garde pour lui.
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector("[role=dialog], [role=menu]")) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable=true]")) return;
      // Échap sert d'abord à vider la sélection de modules.
      if (selectedProjectOnline && activeTab === "modules" && selectedModules.size > 0) return;
      setSelectedProjectName("");
      setSelectedDb("");
      // Le bouton du projet garderait sinon son anneau de focus, sans être sélectionné.
      (document.activeElement as HTMLElement | null)?.blur();
    }
    window.addEventListener("keydown", backToWelcomeOnEscape);
    return () => window.removeEventListener("keydown", backToWelcomeOnEscape);
  }, [activeTab, selectedModules, selectedProject, selectedProjectOnline, showWelcome]);
  const canUseDb = Boolean(selectedDb && odooDatabases.includes(selectedDb));
  const moduleSourcesJob = useMemo(
    () => latestModuleSourcesJob(jobs, selectedProject?.name),
    [jobs, selectedProject?.name],
  );
  const lastRepositoryImportId = useMemo(
    () =>
      Math.max(
        0,
        ...jobs
          .filter(
            (job) =>
              job.project === selectedProject?.name &&
              job.status === "done" &&
              job.result?.kind === "repository_modules",
          )
          .map((job) => job.id),
      ),
    [jobs, selectedProject?.name],
  );
  // Les modules importés depuis Git sortent de la liste des manquants sans actualisation manuelle.
  const databaseDependencies = useDatabaseDependencies(
    selectedProject?.name,
    selectedDb,
    canUseDb && selectedProject?.postgres_status === "running",
    lastRepositoryImportId,
  );

  useEffect(() => {
    if (!pendingDatabaseAction || pendingDatabaseAction.db !== selectedDb) return;
    setPendingDatabaseAction(null);
    executeDatabaseAction(pendingDatabaseAction.action);
    // executeDatabaseAction est recréée à chaque rendu et lit la sélection courante.
  }, [pendingDatabaseAction, selectedDb]);
  const repositoryInspectionKey =
    repositoryOpen && repositoryUrl.trim() && !repositoryUrlError && repositoryBranch.trim()
      ? `${selectedProject?.name || ""}|${repositoryUrl.trim()}|${repositoryBranch.trim()}`
      : "";
  const soclePlanKey = socleDialogOpen && canUseDb ? soclePresetsToInstall.join(",") : "";
  const scopedExternalLogView = externalLogView?.project === selectedProject?.name ? externalLogView : null;
  const outputContent =
    scopedExternalLogView?.content || selectedJob?.output || selectedJob?.lines?.join("\n") || "Aucune sortie.";
  const outputSource = scopedExternalLogView
    ? `external:${scopedExternalLogView.title}`
    : `job:${selectedJob?.id || "none"}`;

  useEffect(() => {
    setLogDescriptionExpanded(false);
  }, [outputSource]);

  useEffect(() => {
    if (activeTab !== "logs") return;
    if (lastLogOutputSource.current !== outputSource) {
      lastLogOutputSource.current = outputSource;
      logAutoFollow.current = true;
    }
    if (logAutoFollow.current) scrollLogOutputToBottom();
  }, [activeTab, outputContent, outputSource, scrollLogOutputToBottom]);

  const hasModuleSelection = selectedModules.size > 0;
  useEffect(() => {
    if (!selectedProjectOnline || activeTab !== "modules" || !hasModuleSelection) return;
    function clearSelectionOnEscape(event: KeyboardEvent) {
      // Une fenêtre ou un menu Radix consomme déjà Échap ; un champ de saisie le garde pour lui.
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector("[role=dialog], [role=menu]")) return;
      const target = event.target as HTMLElement | null;
      if (target?.closest("input, textarea, select, [contenteditable=true]")) return;
      setSelectedModules(new Set());
    }
    window.addEventListener("keydown", clearSelectionOnEscape);
    return () => window.removeEventListener("keydown", clearSelectionOnEscape);
  }, [activeTab, hasModuleSelection, selectedProjectOnline, setSelectedModules]);

  if (initializing) {
    return (
      <LoadingScreen
        appIcon={selectedAppIcon}
        roundIcon={settings?.interface_icon === "local"}
        message={initializationMessage}
        error={initializationError}
        diagnostics={backendDiagnostics}
        onRetry={initializeApplication}
      />
    );
  }

  const moduleSelectionBarProps = {
    selectedCount: selectedModuleList.length,
    installableModules: selectedInstallableModuleList,
    installedModules: selectedInstalledModuleList,
    removableModules: selectedRemovableModuleList,
    busy: !canUseDb || loading,
    loading,
    onClearSelection: () => setSelectedModules(new Set()),
    onInstall: (names: string[]) =>
      void createJob("install_module", { project: selectedProject?.name, db: selectedDb, modules: names.join(",") }),
    onUpdate: (names: string[]) =>
      void createJob("update_module", { project: selectedProject?.name, db: selectedDb, modules: names.join(",") }),
    onUninstall: requestUninstall,
    onResetTranslations: requestTranslationReset,
    onDeleteCode: requestDeleteCode,
  } satisfies Omit<ModuleSelectionBarProps, "filteredCount" | "allFilteredSelected" | "onSelectAllFiltered">;

  const showFloatingModuleActions =
    selectedProjectOnline && activeTab === "modules" && selectedModuleList.length > 0 && moduleSelectionBannerHidden;

  function openProject(project: Project) {
    if (project.name === selectedProjectName) return;
    const workspace = overview?.workspace || "";
    if (selectedProjectName) projectTabs.current[JSON.stringify([workspace, selectedProjectName])] = activeTab;
    const remembered = projectTabs.current[JSON.stringify([workspace, project.name])];
    setSelectedProjectName(project.name);
    setActiveTab(remembered || "bases");
  }

  const projectTabsList = (
    <TabsList
      className={cn(
        "grid w-full overflow-hidden transition-[grid-template-columns] duration-200 ease-out motion-reduce:transition-none lg:w-fit",
        refinedInterface && "app-tabs-underline",
      )}
      style={{
        gridTemplateColumns: ["bases", "modules", "tickets", "logs", "actions"]
          .map((tab) => (projectTabVisible[tab] ? "minmax(max-content,1fr)" : "minmax(0,0fr)"))
          .join(" "),
      }}
    >
      <TabsTrigger
        value="bases"
        disabled={!projectTabVisible.bases}
        className={cn(
          "transition-[opacity,transform] duration-200 ease-out motion-reduce:transition-none",
          !projectTabVisible.bases && "pointer-events-none -translate-x-1 opacity-0",
        )}
      >
        <Database className="mr-1.5 h-4 w-4" />
        Bases
      </TabsTrigger>
      <TabsTrigger
        value="modules"
        disabled={!projectTabVisible.modules}
        className={cn(
          "transition-[opacity,transform] duration-200 ease-out motion-reduce:transition-none",
          !projectTabVisible.modules && "pointer-events-none -translate-x-1 opacity-0",
        )}
      >
        <Boxes className="mr-1.5 h-4 w-4" />
        Modules
      </TabsTrigger>
      <TabsTrigger
        value="tickets"
        disabled={!projectTabVisible.tickets}
        className={cn(
          "transition-[opacity,transform] duration-200 ease-out motion-reduce:transition-none",
          !projectTabVisible.tickets && "pointer-events-none -translate-x-1 opacity-0",
        )}
      >
        <Ticket className="mr-1.5 h-4 w-4" />
        Travaux
        {selectedProject?.ticket_annexes?.length ? (
          <span className="ml-1.5 rounded-full bg-primary/15 px-1.5 text-xs">
            {selectedProject.ticket_annexes.length}
          </span>
        ) : null}
      </TabsTrigger>
      <TabsTrigger
        value="logs"
        disabled={!projectTabVisible.logs}
        className={cn(
          "transition-[opacity,transform] duration-200 ease-out motion-reduce:transition-none",
          !projectTabVisible.logs && "pointer-events-none -translate-x-1 opacity-0",
        )}
      >
        <Logs className="mr-1.5 h-4 w-4" />
        Activité
      </TabsTrigger>
      <TabsTrigger value="actions">
        <Settings className="mr-1.5 h-4 w-4" />
        Réglages
      </TabsTrigger>
    </TabsList>
  );

  const advisoryCount = [
    migrationBannerVisible,
    systemStatus?.workspace_icloud_synced && icloudNoticeDismissedFor !== workspacePath,
    diskEncryption?.state === "off" && !noticeSnoozed(encryptionNoticeDismissedAt),
    (systemStatus?.abandoned_staging?.count ?? 0) > 0,
    settings?.interface_layout === "classic" && !settings.beta_interface_banner_dismissed,
  ].filter(Boolean).length;

  return (
    <main
      className={cn("sdk-shell min-h-screen overflow-x-clip", refinedInterface && "lg:h-screen lg:overflow-hidden")}
      data-layout={refinedInterface ? "refined" : "classic"}
      data-season={season ?? undefined}
      data-season-resting={seasonResting || undefined}
    >
      <div className="flex min-h-screen min-w-0 flex-col lg:flex-row">
        <AppSidebar
          openProject={openProject}
          availableUpdate={availableUpdate}
          dismissUpdate={dismissUpdate}
          hasRunningJobs={hasRunningJobs}
          jobs={jobs}
          openCreateProjectDialog={openCreateProjectDialog}
          openSettingsDialog={openSettingsDialog}
          openUrl={openUrl}
          overview={overview}
          pushToast={pushToast}
          startProject={startProject}
          stopProject={stopProjectFromSidebar}
          pendingProjectArrivals={pendingProjectArrivals}
          season={season}
          selectedAppIcon={selectedAppIcon}
          selectedProject={selectedProject}
          selectedProjectName={selectedProjectName}
          selectJob={selectJob}
          setAboutOpen={setAboutOpen}
          setActiveTab={setActiveTab}
          setExternalLogView={setExternalLogView}
          setSelectedDb={setSelectedDb}
          setSelectedProjectName={setSelectedProjectName}
          settings={settings}
          systemStatus={systemStatus}
          updateInstaller={updateInstaller}
        />

        {/* overflow-x-clip borne le bandeau pleine largeur des onglets sans casser les éléments collés. */}
        <section
          ref={setProjectPanel}
          className={cn(
            "min-w-0 flex-1 overflow-x-clip",
            // L'accueil occupe toute la hauteur du panneau : le tapis de neige de Noël repose alors en bas.
            showWelcome && "flex flex-col",
            refinedInterface &&
              "sdk-panel lg:my-2 lg:mr-2 lg:h-[calc(100vh-1rem)] lg:overflow-y-auto lg:rounded-2xl lg:border",
          )}
        >
          {/* Les onglets vivent dans l'en-tête avec l'interface affinée : Tabs englobe donc tout le panneau. */}
          <Tabs
            className={cn(showWelcome && "flex flex-1 flex-col")}
            value={activeTab}
            onValueChange={(value) => {
              if (value === "logs") enableLogAutoFollow();
              setActiveTab(value);
            }}
          >
            {/* Sans projet ouvert, l'en-tête et les onglets laissent la place à l'accueil. */}
            {!showWelcome && (
              <ProjectHeader
                chooseDatabase={chooseDatabase}
                createJob={createJob}
                odooDatabases={odooDatabases}
                loading={loading}
                mailpit={systemStatus?.mailpit}
                iotbox={systemStatus?.iotbox}
                mobile={systemStatus?.mobile}
                offlineTest={systemStatus?.offline_test}
                openingOdoo={openingOdoo}
                pendingSelectedProjectArrival={pendingSelectedProjectArrival}
                projectHeaderCompact={projectHeaderCompact}
                projectHeaderRef={projectHeaderRef}
                pushToast={pushToast}
                refreshAllViews={activeTab === "modules" && selectedProjectOnline ? undefined : refreshAllViews}
                refreshOverview={refreshOverview}
                refreshSystemStatus={refreshSystemStatus}
                schedule={schedule}
                selectedDb={selectedDb}
                selectedProject={selectedProject}
                selectedProjectLifecycleJob={selectedProjectLifecycleJob}
                selectedProjectOnline={selectedProjectOnline}
                selectedProjectReady={selectedProjectReady}
                setOpeningOdoo={setOpeningOdoo}
                startProject={startProject}
                stickyHeader={stickyHeader}
                tabs={refinedInterface ? projectTabsList : undefined}
              />
            )}

            <div
              className={cn(
                "mx-auto max-w-[1500px] px-4 py-4",
                showFloatingModuleActions && "pb-32 xl:pb-24",
                showWelcome && "flex w-full flex-1 flex-col",
              )}
            >
              {apiUnavailable && (
                <ApiUnavailableNotice
                  desktopRuntime={desktopRuntime}
                  loadSettings={loadSettings}
                  openUrl={openUrl}
                  refreshOverview={refreshOverview}
                  refreshSystemStatus={refreshSystemStatus}
                  requestDockerStart={requestDockerStart}
                />
              )}
              {degradedBackendReason && (
                <DegradedBackendNotice degradedBackendReason={degradedBackendReason} openUrl={openUrl} />
              )}
              {/* L'accueil montre déjà Docker et Traefik dans ses cartes, avec leur action : seul le guide
                  d'installation de Docker, trop long pour une carte, y garde son bandeau. */}
              {systemStatus && !dockerRunning && (!showWelcome || docker.state === "missing") && (
                <DockerNotice
                  loading={loading}
                  openSettingsDialog={openSettingsDialog}
                  openUrl={openUrl}
                  requestDockerStart={requestDockerStart}
                  docker={systemStatus.docker}
                  summary={docker}
                />
              )}
              {!showWelcome && systemStatus?.traefik && traefikNeedsAttention(systemStatus.traefik, dockerRunning) && (
                <TraefikNotice
                  loading={loading}
                  openSettingsDialog={openSettingsDialog}
                  requestLegacyTraefikStop={requestLegacyTraefikStop}
                  requestTraefikInstall={requestTraefikInstall}
                  traefik={systemStatus.traefik}
                  dockerRunning={dockerRunning}
                />
              )}
              {retentionDeletions.length > 0 && (
                <RetentionNotice
                  deletions={retentionDeletions}
                  extending={extendingRetention}
                  extendDatabasesRetention={extendDatabasesRetention}
                  deleteDatabases={async (databases) => {
                    const submitted: string[] = [];
                    for (const { project, db } of databases) {
                      const job = await createJob("drop_retention_database", { project, db });
                      if (job) submitted.push(`${project}/${db}`);
                    }
                    return submitted;
                  }}
                />
              )}
              {selectedProject && addonLinks?.supported && (addonLinks.wsl_links > 0 || addonLinks.interrupted) && (
                <AddonLinksNotice
                  addonLinks={addonLinks}
                  convertWslAddonLinks={convertWslAddonLinks}
                  loading={loading}
                  refreshAddonLinks={refreshAddonLinks}
                  selectedProjectOnline={selectedProjectOnline}
                />
              )}
              {error && error !== dismissedError && (
                <Notice
                  tone="danger"
                  icon={AlertTriangle}
                  title="L’action a échoué"
                  onDismiss={() => setDismissedError(error)}
                >
                  {error}
                </Notice>
              )}
              {advisoryCount > 0 && (
                <details className="mb-4 rounded-lg border bg-card">
                  <summary className="cursor-pointer rounded-lg px-4 py-3 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                    {advisoryCount} {advisoryCount === 1 ? "point à vérifier" : "points à vérifier"}
                  </summary>
                  <div className="border-t px-4 pt-4">
                    {migrationBannerVisible && (
                      <MigrationNotice
                        dismissMigrationProposal={dismissMigrationProposal}
                        loading={loading}
                        migration={migration}
                        migrationCandidates={migrationCandidates}
                        requestProjectMigration={requestProjectMigration}
                        setMigrationBannerClosed={setMigrationBannerClosed}
                      />
                    )}
                    {systemStatus?.workspace_icloud_synced && icloudNoticeDismissedFor !== workspacePath && (
                      <ICloudNotice
                        openSettingsDialog={openSettingsDialog}
                        onDismiss={() => dismissICloudNotice(workspacePath)}
                      />
                    )}
                    {diskEncryption?.state === "off" && !noticeSnoozed(encryptionNoticeDismissedAt) && (
                      <DiskEncryptionNotice
                        platform={diskEncryption.platform}
                        onDismiss={() => dismissEncryptionNotice(String(Date.now()))}
                      />
                    )}
                    {(systemStatus?.abandoned_staging?.count ?? 0) > 0 && (
                      <StagingCleanupNotice
                        loading={loading}
                        requestStagingCleanup={requestStagingCleanup}
                        count={systemStatus!.abandoned_staging!.count}
                      />
                    )}
                    {settings?.interface_layout === "classic" && !settings.beta_interface_banner_dismissed && (
                      <RefinedInterfaceNotice
                        dismissRefinedInterfaceProposal={dismissRefinedInterfaceProposal}
                        switchToRefinedInterface={switchToRefinedInterface}
                      />
                    )}
                  </div>
                </details>
              )}
              {/* L'onglet Activité montre déjà l'action suivie : pas de rappel au-dessus. */}
              {activeTab !== "logs" && <ProjectActivity jobs={selectedProjectRunningJobs} onFollowJob={followJob} />}

              {showWelcome ? (
                <WelcomeScreen
                  icon={selectedAppIcon}
                  season={season}
                  hasProjects={Boolean(overview?.projects.length)}
                  otherProjectFolders={overview?.other_project_folders ?? []}
                  onUseFolder={(folder) => void switchToProjectFolder(folder)}
                  docker={{
                    state: docker.state,
                    message: docker.message,
                    detail: docker.detail,
                    action:
                      systemStatus && docker.state === "stopped" ? (
                        <DockerAction
                          docker={systemStatus.docker}
                          loading={loading}
                          openUrl={openUrl}
                          requestDockerStart={requestDockerStart}
                        />
                      ) : undefined,
                  }}
                  traefik={
                    systemStatus?.traefik
                      ? {
                          ready: systemStatus.traefik.running,
                          waiting: !dockerRunning && !systemStatus.traefik.running,
                          message: dockerRunning ? systemStatus.traefik.message : "En attente de Docker.",
                          action: traefikNeedsAttention(systemStatus.traefik, dockerRunning) ? (
                            <TraefikAction
                              dockerRunning={dockerRunning}
                              loading={loading}
                              requestLegacyTraefikStop={requestLegacyTraefikStop}
                              requestTraefikInstall={requestTraefikInstall}
                              traefik={systemStatus.traefik}
                            />
                          ) : undefined,
                        }
                      : null
                  }
                  mailpit={systemStatus?.mailpit}
                  onStartMailpit={() => void createJob("start_mailpit")}
                  onOpenMailpit={() => void openUrl(systemStatus?.mailpit?.url)}
                  onCreateProject={openCreateProjectDialog}
                  onOpenSettings={openSettingsDialog}
                  onRefresh={refreshAllViews}
                />
              ) : (
                <>
                  {!refinedInterface && (
                    <div
                      ref={projectTabsRef}
                      className={cn(
                        // Fond transparent au repos : le bandeau apparaît en fondu, au rythme du défilement, sur toute la largeur de la zone.
                        // Réservé à Modules : les autres onglets ont leur propre défilement et n'ont pas été conçus pour un en-tête collant.
                        stickyHeader &&
                          activeTab === "modules" &&
                          "-my-2 py-2 lg:sticky lg:z-20 lg:before:pointer-events-none lg:before:absolute lg:before:inset-y-0 lg:before:-inset-x-[100vw] lg:before:-z-10 lg:before:border-b lg:before:bg-background/90 lg:before:opacity-[var(--tabs-backdrop,0)] lg:before:backdrop-blur lg:before:transition-opacity lg:before:duration-300 lg:before:ease-out motion-reduce:lg:before:transition-none",
                      )}
                      style={stickyHeader && activeTab === "modules" ? { top: projectHeaderHeight } : undefined}
                    >
                      {projectTabsList}
                    </div>
                  )}

                  {selectedProject &&
                    !selectedProjectOnline &&
                    (["bases", "modules"] as const).map((tab) => {
                      const Icon = tab === "bases" ? Database : Boxes;
                      return (
                        <TabsContent key={tab} value={tab}>
                          <div className="mx-auto mt-8 max-w-xl rounded-2xl border bg-card p-6 text-center sm:mt-16 sm:p-9">
                            <span className="mx-auto flex h-14 w-14 items-center justify-center rounded-xl bg-primary/10 text-primary">
                              <Icon className="h-6 w-6" aria-hidden="true" />
                            </span>
                            <h3 className="mt-4 text-xl font-semibold">
                              {selectedProjectStarting ? "Le projet démarre" : "Le projet est arrêté"}
                            </h3>
                            <p className="mt-2 text-sm text-muted-foreground">
                              {tab === "bases"
                                ? "Démarre le projet pour voir ses bases, en créer une ou restaurer une sauvegarde."
                                : "Démarre le projet pour consulter et gérer ses modules."}
                            </p>
                            <Button
                              className="mt-5"
                              disabled={
                                loading ||
                                Boolean(selectedProjectLifecycleJob) ||
                                selectedProject.odoo_status === "docker off"
                              }
                              onClick={() => void startProject(selectedProject)}
                            >
                              {selectedProjectStarting ? (
                                <Loader2 className="h-4 w-4 animate-spin" />
                              ) : (
                                <Play className="h-4 w-4" />
                              )}
                              {selectedProjectStarting ? "Démarrage…" : "Démarrer"}
                            </Button>
                            <p className="mt-3 text-xs text-muted-foreground">
                              {selectedProject.odoo_status === "docker off"
                                ? "Démarre Docker pour lancer ce projet."
                                : "L’avancement s’affiche dans Activité."}
                            </p>
                          </div>
                        </TabsContent>
                      );
                    })}

                  {selectedProjectOnline && (
                    <DatabasesTab
                      key={JSON.stringify([overview?.workspace, selectedProject?.name])}
                      workspace={overview?.workspace || ""}
                      chooseDatabase={chooseDatabase}
                      createJob={createJob}
                      dependencyReport={databaseDependencies.report}
                      dropDatabase={dropDatabase}
                      executeDatabaseAction={executeDatabaseAction}
                      extendDatabaseRetention={(project, db) => void extendDatabasesRetention([{ project, db }])}
                      loading={loading}
                      mobile={systemStatus?.mobile}
                      odooDatabases={odooDatabases}
                      openingPostgresql={openingPostgresql}
                      openUrl={openUrl}
                      refreshSystemStatus={refreshSystemStatus}
                      selectedDb={selectedDb}
                      selectedProject={selectedProject}
                      selectedProjectReady={selectedProjectReady}
                      setCreateDbOpen={setCreateDbOpen}
                      setDependenciesOpen={setDependenciesOpen}
                      setPendingDatabaseAction={setPendingDatabaseAction}
                      setRestoreDbOpen={setRestoreDbOpen}
                    />
                  )}

                  {selectedProjectOnline && (
                    <ModulesTab
                      canUseDb={canUseDb}
                      checkingUpdatePrerequisites={checkingUpdatePrerequisites}
                      createJob={createJob}
                      loading={loading}
                      loadingModules={loadingModules}
                      modulesReady={
                        !loadingModules && modulesContext === JSON.stringify([selectedProject?.name, selectedDb])
                      }
                      modules={modules}
                      moduleRepositories={moduleRepositories}
                      moduleSelectionBarProps={moduleSelectionBarProps}
                      selectionBannerRef={setModuleSelectionBanner}
                      showFloatingModuleActions={showFloatingModuleActions}
                      openRepositoryImport={() => openRepositoryImport()}
                      openUrl={openUrl}
                      openSocleDialog={openSocleDialog}
                      openZipImport={openZipImport}
                      overview={overview}
                      projectHeaderHeight={projectHeaderHeight}
                      projectTabsHeight={projectTabsHeight}
                      refreshModules={refreshModules}
                      requestDeleteCode={requestDeleteCode}
                      requestTranslationReset={requestTranslationReset}
                      requestUninstall={requestUninstall}
                      requestUpdateAllOdooModules={requestUpdateAllOdooModules}
                      selectedDb={selectedDb}
                      selectedModules={selectedModules}
                      selectedProject={selectedProject}
                      selectedProjectReady={selectedProjectReady}
                      scrollRoot={panelScrollRoot}
                      setSelectedModules={setSelectedModules}
                      stickyHeader={stickyHeader}
                    />
                  )}

                  <TicketAnnexesTab
                    createJob={createJob}
                    openUrl={openUrl}
                    openFolder={openFolder}
                    selectedProject={selectedProject}
                    selectedProjectReady={selectedProjectReady}
                    selectedDb={selectedDb}
                    moduleRepositories={moduleRepositories}
                  />

                  <ActivityTab
                    createJob={createJob}
                    enableLogAutoFollow={enableLogAutoFollow}
                    logDescriptionExpanded={logDescriptionExpanded}
                    logOutputRef={logOutputRef}
                    onLogOutputScroll={handleLogOutputScroll}
                    onShowLogs={showLogs}
                    outputContent={outputContent}
                    projectJobs={projectJobs}
                    pushToast={pushToast}
                    refreshJobs={refreshJobs}
                    scopedExternalLogView={scopedExternalLogView}
                    selectedJob={selectedJob}
                    selectedJobId={selectedJobId}
                    selectedProject={selectedProject}
                    selectedProjectReady={selectedProjectReady}
                    selectJob={selectJob}
                    setExternalLogView={setExternalLogView}
                    setJobToCancelId={setJobToCancelId}
                    setLogDescriptionExpanded={setLogDescriptionExpanded}
                    setSelectedJobId={setSelectedJobId}
                    stopLiveLogStream={stopLiveLogStream}
                  />

                  <ProjectSettingsTab
                    createJob={createJob}
                    openUrl={openUrl}
                    openFolder={openFolder}
                    projectFolder={
                      overview?.workspace && selectedProject ? `${overview.workspace}/${selectedProject.name}` : ""
                    }
                    selectedProject={selectedProject}
                    selectedProjectReady={selectedProjectReady}
                    setDeleteDialogOpen={setDeleteDialogOpen}
                  />
                </>
              )}
            </div>
          </Tabs>
        </section>
      </div>

      <WslSetupDialog
        open={wslSetupOpen}
        onOpenChange={setWslSetupOpen}
        applicationVersion={appVersion}
        onReady={() => {
          setWslSetupOpen(false);
          // Le backend en service est encore celui de Windows : l'application redémarre sur
          // l'environnement Linux, sauf si une action tourne, qu'un redémarrage interromprait.
          if (hasRunningJobs) {
            pushToast(
              "success",
              "Environnement Linux prêt. Redémarre l’application une fois les actions en cours terminées.",
            );
            return;
          }
          pushToast("success", "Environnement Linux prêt. Redémarrage de l’application…");
          window.setTimeout(() => void desktopBridge()?.relaunch?.(), 1500);
        }}
      />

      <OnboardingDialog
        completeOnboarding={completeOnboarding}
        createJob={createJob}
        creationPrerequisites={creationPrerequisites}
        jobs={jobs}
        loadCreationPrerequisites={loadCreationPrerequisites}
        loading={loading}
        loadingCreationPrerequisites={loadingCreationPrerequisites}
        onOpenChange={setOnboardingOpen}
        open={onboardingOpen}
        openCreateProjectDialog={openCreateProjectDialog}
        openSshAssistant={openSshAssistant}
        overview={overview}
        pushToast={pushToast}
        requestDockerStart={requestDockerStart}
        requestTraefikInstall={requestTraefikInstall}
        schedule={schedule}
        systemStatus={systemStatus}
        traefikInstallRunning={traefikInstallRunning}
      />

      <GitLabTokenDialog
        open={gitlabTokenOpen}
        onOpenChange={setGitlabTokenOpen}
        status={gitlabStatus}
        onConnected={setGitlabStatus}
        openUrl={openUrl}
        pushToast={pushToast}
      />

      <SshKeyDialog
        creationPrerequisites={creationPrerequisites}
        provider={sshProvider}
        loadCreationPrerequisites={loadCreationPrerequisites}
        loadSshKeys={loadSshKeys}
        onOpenChange={setSshDialogOpen}
        open={sshDialogOpen}
        openUrl={openUrl}
        pushToast={pushToast}
        selectedSshKey={selectedSshKey}
        selectedSshKeyName={selectedSshKeyName}
        setSelectedSshKeyName={setSelectedSshKeyName}
        setSshComment={setSshComment}
        setSshKeyBackup={setSshKeyBackup}
        setSshRegenerateConfirmed={setSshRegenerateConfirmed}
        setSshRegenerateMode={setSshRegenerateMode}
        sshComment={sshComment}
        sshKeyBackup={sshKeyBackup}
        sshKeys={sshKeys}
        sshRegenerateConfirmed={sshRegenerateConfirmed}
        sshRegenerateMode={sshRegenerateMode}
        startSshKeyRegeneration={startSshKeyRegeneration}
      />

      <CreateProjectDialog
        guided={!settings?.fast_project_creation}
        open={createProjectOpen}
        onOpenChange={setCreateProjectOpen}
        prerequisites={creationPrerequisites}
        projects={overview?.projects ?? []}
        dockerReady={Boolean(systemStatus?.docker.running)}
        loading={loading}
        onRefreshPrerequisites={loadCreationPrerequisites}
        onSubmit={requestProjectCreation}
        gitlabStatus={gitlabStatus}
        setGitlabStatus={setGitlabStatus}
        onManageGitlab={() => setGitlabTokenOpen(true)}
      />

      <SettingsDialog
        createJob={createJob}
        desktopRuntime={desktopRuntime}
        gitlabStatus={gitlabStatus}
        jobs={jobs}
        loadCreationPrerequisites={loadCreationPrerequisites}
        loading={loading}
        loadingManagerErrors={loadingManagerErrors}
        loadManagerErrors={loadManagerErrors}
        managerErrorLogPath={managerErrorLogPath}
        managerErrors={managerErrors}
        migration={migration}
        migrationCandidates={migrationCandidates}
        onOpenChange={setSettingsOpen}
        open={settingsOpen}
        openGitlabTokenAssistant={() => setGitlabTokenOpen(true)}
        openSshAssistant={openSshAssistant}
        pushToast={pushToast}
        refreshMigration={refreshMigration}
        refreshOverview={refreshOverview}
        refreshSystemStatus={refreshSystemStatus}
        requestProjectMigration={requestProjectMigration}
        selectedSshKey={selectedSshKey}
        setGitlabStatus={setGitlabStatus}
        setManagerErrors={setManagerErrors}
        setMigrationBannerClosed={setMigrationBannerClosed}
        setModules={setModules}
        setOnboardingOpen={setOnboardingOpen}
        setSelectedDb={setSelectedDb}
        setSelectedProjectName={setSelectedProjectName}
        setSettings={setSettings}
        setSettingsDraft={setSettingsDraft}
        setSettingsSection={setSettingsSection}
        setStoredRikaCredentials={setStoredRikaCredentials}
        settings={settings}
        settingsDraft={settingsDraft}
        settingsSection={settingsSection}
        storedRikaCredentials={storedRikaCredentials}
        systemStatus={systemStatus}
        wslBackend={wslBackend}
      />

      <ReleaseNotesAfterUpdate />
      <AboutDialog
        appVersion={appVersion}
        hasRunningJobs={hasRunningJobs}
        onCheckUpdate={() => void checkForUpdate()}
        onOpenChange={setAboutOpen}
        open={aboutOpen}
        openUrl={openUrl}
        update={appUpdate}
        updateCheckFailure={updateCheckFailure}
        updateChecking={checkingUpdate}
        updateInstaller={updateInstaller}
        pushToast={pushToast}
        selectedAppIcon={selectedAppIcon}
        settings={settings}
      />

      <SocleDialog
        createJob={createJob}
        loading={loading}
        loadingSocleCatalog={loadingSocleCatalog}
        onOpenChange={setSocleDialogOpen}
        open={socleDialogOpen}
        refreshModules={refreshModules}
        schedule={schedule}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        selectedSoclePresets={selectedSoclePresets}
        setActiveTab={setActiveTab}
        setSelectedSoclePresets={setSelectedSoclePresets}
        setSoclePlan={setSoclePlan}
        setSocleSearch={setSocleSearch}
        socleCatalog={socleCatalog}
        soclePlan={soclePlan}
        soclePlanKey={soclePlanKey}
        soclePresetsToInstall={soclePresetsToInstall}
        socleSearch={socleSearch}
      />

      <RepositoryImportDialog
        canUseDb={canUseDb}
        createJob={createJob}
        gitlabStatus={gitlabStatus}
        onOpenChange={setRepositoryOpen}
        open={repositoryOpen}
        openGitlabTokenAssistant={() => setGitlabTokenOpen(true)}
        openSshAssistant={openSshAssistant}
        repositoryBranch={repositoryBranch}
        repositoryInspectionKey={repositoryInspectionKey}
        repositoryUrl={repositoryUrl}
        repositoryUrlError={repositoryUrlError}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        selectedProjectReady={selectedProjectReady}
        setActiveTab={setActiveTab}
        setGitlabStatus={setGitlabStatus}
        setRepositoryBranch={setRepositoryBranch}
        setRepositoryUrl={setRepositoryUrl}
        wantedModules={repositoryWantedModules}
      />

      <ZipImportDialog
        loading={loading}
        onOpenChange={setZipDialogOpen}
        open={zipDialogOpen}
        pushToast={pushToast}
        refreshJobs={refreshJobs}
        refreshModules={refreshModules}
        schedule={schedule}
        selectedProject={selectedProject}
        setExternalLogView={setExternalLogView}
        setLoading={setLoading}
        setSelectedJobId={setSelectedJobId}
      />

      <CreateDatabaseDialog
        open={createDbOpen}
        onOpenChange={setCreateDbOpen}
        project={selectedProject}
        onSubmit={async (payload) => {
          const job = await createJob("create_database", payload);
          if (job) {
            setPendingCreatedDatabase({
              jobId: job.id,
              project: String(payload.project || ""),
              database: String(payload.db || "").trim(),
            });
            setCreateDbOpen(false);
            setActiveTab("logs");
          }
        }}
      />

      <RestoreDatabaseDialog
        open={restoreDbOpen}
        onOpenChange={setRestoreDbOpen}
        project={selectedProject}
        onSubmit={restoreDatabaseBackup}
        onSubmitRemote={restoreRemoteBackup}
      />

      <NeutralizeDatabaseDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        onOpenChange={setNeutralizeDbOpen}
        open={neutralizeDbOpen}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
      />

      <DependenciesDialog
        open={dependenciesOpen}
        onOpenChange={(open) => {
          setDependenciesOpen(open);
          if (open) void databaseDependencies.refresh();
        }}
        database={selectedDb}
        report={databaseDependencies.report}
        loading={databaseDependencies.loading}
        error={databaseDependencies.error}
        onRefresh={() => void databaseDependencies.refresh()}
        onImportRepository={(missing) => {
          setDependenciesOpen(false);
          openRepositoryImport(missing);
        }}
        onCopy={async (text) => {
          try {
            await navigator.clipboard.writeText(text);
            pushToast("success", "Liste des modules absents copiée.");
          } catch {
            pushToast("error", "Copie impossible dans le presse-papiers.");
          }
        }}
        sourcesJob={moduleSourcesJob}
        importingSources={importingModuleSources}
        onSearchSources={(missing) => {
          if (selectedProject)
            void createJob("module_sources", { project: selectedProject.name, modules: missing.join(",") });
        }}
        onImportSources={(groups) => void importModuleSources(groups)}
        onReviewSource={(group) => {
          setDependenciesOpen(false);
          setRepositoryUrl(group.repository.url);
          setRepositoryBranch(group.repository.branch);
          openRepositoryImport(group.modules.map((module) => module.name));
        }}
      />

      <DuplicateDatabaseDialog
        open={duplicateDbOpen}
        onOpenChange={setDuplicateDbOpen}
        project={selectedProject}
        database={selectedDb}
        existingDatabases={odooDatabases}
        disabled={!canUseDb || !selectedProjectReady || loading}
        onSubmit={async ({ newName, masterPwd, neutralize }) => {
          if (!selectedProject) return;
          const job = await createJob("duplicate_database", {
            project: selectedProject.name,
            db: selectedDb,
            new_name: newName,
            master_pwd: masterPwd,
            neutralize,
          });
          if (job) {
            setPendingCreatedDatabase({ jobId: job.id, project: selectedProject.name, database: newName });
            setDuplicateDbOpen(false);
            setActiveTab("logs");
          }
        }}
      />

      <DropDatabaseDialog
        open={dropDbOpen}
        onOpenChange={setDropDbOpen}
        project={selectedProject}
        databases={selectedDb ? [selectedDb] : []}
        disabled={!canUseDb || loading}
        onSubmit={async () => {
          if (selectedProject && (await dropDatabase(selectedProject.name, selectedDb))) setDropDbOpen(false);
        }}
      />

      <DeleteProjectDialog
        createJob={createJob}
        onOpenChange={setDeleteDialogOpen}
        open={deleteDialogOpen}
        selectedProject={selectedProject}
      />

      <UpdateAllModulesDialog
        allowMissingFilestore={allowMissingFilestore}
        applyJobs={applyJobs}
        canUseDb={canUseDb}
        checkingUpdatePrerequisites={checkingUpdatePrerequisites}
        createJob={createJob}
        detectedImportedModules={detectedImportedModules}
        loading={loading}
        missingModulesToIgnore={missingModulesToIgnore}
        onOpenChange={setUpdateAllDialogOpen}
        open={updateAllDialogOpen}
        pushToast={pushToast}
        refreshModules={refreshModules}
        requestUpdateAllOdooModules={requestUpdateAllOdooModules}
        schedule={schedule}
        selectedDatabaseOrNotify={selectedDatabaseOrNotify}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        selectedProjectReady={selectedProjectReady}
        setActiveTab={setActiveTab}
        setAllowMissingFilestore={setAllowMissingFilestore}
        setMissingModulesToIgnore={setMissingModulesToIgnore}
        setUpdateFilestoreStatus={setUpdateFilestoreStatus}
        setUpdateLocalExcludedModules={setUpdateLocalExcludedModules}
        setUpdatePendingModules={setUpdatePendingModules}
        setUpdateScope={setUpdateScope}
        updateFilestoreStatus={updateFilestoreStatus}
        updateLocalExcludedModules={updateLocalExcludedModules}
        updatePendingModules={updatePendingModules}
        updateScope={updateScope}
      />

      <TranslationResetDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        pendingTranslationResetModules={pendingTranslationResetModules}
        selectedDatabaseOrNotify={selectedDatabaseOrNotify}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        setPendingTranslationResetModules={setPendingTranslationResetModules}
      />

      <AllTranslationsResetDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        onOpenChange={setAllTranslationsOpen}
        open={allTranslationsOpen}
        selectedDatabaseOrNotify={selectedDatabaseOrNotify}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        selectedTranslationLanguages={selectedTranslationLanguages}
        setSelectedTranslationLanguages={setSelectedTranslationLanguages}
        translationLanguages={translationLanguages}
      />

      <AdminPasswordDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        onOpenChange={setAdminPasswordOpen}
        open={adminPasswordOpen}
        selectedDatabaseOrNotify={selectedDatabaseOrNotify}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
      />

      <TestUserDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        onOpenChange={setTestUserOpen}
        open={testUserOpen}
        selectedDatabaseOrNotify={selectedDatabaseOrNotify}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
      />

      <FixExpiredDatabaseDialog
        canUseDb={canUseDb}
        createJob={createJob}
        loading={loading}
        onOpenChange={setFixExpirationOpen}
        open={fixExpirationOpen}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
      />

      <CancelJobDialog
        jobs={jobs}
        jobToCancelId={jobToCancelId}
        pushToast={pushToast}
        refreshJobs={refreshJobs}
        setJobToCancelId={setJobToCancelId}
      />

      <UninstallModulesDialog
        createJob={createJob}
        loading={loading}
        onOpenChange={setUninstallDialogOpen}
        open={uninstallDialogOpen}
        pendingUninstallModules={pendingUninstallModules}
        refreshModules={refreshModules}
        schedule={schedule}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        setPendingUninstallModules={setPendingUninstallModules}
        setSelectedModules={setSelectedModules}
      />

      <DeleteModuleCodeDialog
        canUseDb={canUseDb}
        createJob={createJob}
        deleteCodeUninstallFirst={deleteCodeUninstallFirst}
        loading={loading}
        onOpenChange={setDeleteCodeDialogOpen}
        open={deleteCodeDialogOpen}
        pendingDeleteCodeModules={pendingDeleteCodeModules}
        refreshModules={refreshModules}
        schedule={schedule}
        selectedDb={selectedDb}
        selectedProject={selectedProject}
        setDeleteCodeUninstallFirst={setDeleteCodeUninstallFirst}
        setPendingDeleteCodeModules={setPendingDeleteCodeModules}
        setSelectedModules={setSelectedModules}
      />

      <ToastStack
        toasts={toasts}
        raised={showFloatingModuleActions}
        onDismiss={dismissToast}
        onViewErrors={() => {
          openSettingsDialog();
          setSettingsSection("diagnostic");
        }}
      />
    </main>
  );
}
