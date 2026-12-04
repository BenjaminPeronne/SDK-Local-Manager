"use client";

import dynamic from "next/dynamic";
import { type Dispatch, type ReactNode, type RefObject, type SetStateAction, useState } from "react";
import { DropdownMenu } from "@radix-ui/themes";
import {
  Bug,
  ChevronDown,
  Cpu,
  ExternalLink,
  FileCode,
  Loader2,
  Mail,
  Play,
  Plug,
  RefreshCcw,
  Smartphone,
  Square,
  Wifi,
  WifiOff,
} from "lucide-react";
import { api, waitForJob } from "@/lib/api";
import { isDesktopRuntime, openExternalUrl } from "@/lib/desktop-runtime";
import { MIGRATION_JOB_PREFIX } from "@/lib/jobs";
import { odooAccessUrl, odooServerStopped, type OdooDebugMode } from "@/lib/projects";
import type {
  IotBoxStatus,
  Job,
  MailpitStatus,
  MobileAccessStatus,
  OfflineTestStatus,
  OdooServerState,
  Project,
  Toast,
} from "@/lib/types";
import { cn } from "@/lib/utils";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

// Dialogues rares : leur code arrive après le premier affichage au lieu de l'alourdir.
const MobileAccessDialog = dynamic(() =>
  import("@/components/projects/mobile-access-dialog").then((module) => module.MobileAccessDialog),
);

type ProjectHeaderProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  mailpit: MailpitStatus | undefined;
  iotbox: IotBoxStatus | undefined;
  mobile: MobileAccessStatus | undefined;
  offlineTest: OfflineTestStatus | undefined;
  openingOdoo: boolean;
  pendingSelectedProjectArrival: Job | undefined;
  projectHeaderCompact: boolean;
  projectHeaderRef: RefObject<HTMLElement | null>;
  pushToast: (kind: Toast["kind"], message: string) => void;
  refreshAllViews?: () => Promise<void>;
  chooseDatabase: (db: string) => void;
  odooDatabases: string[];
  refreshOverview: () => Promise<void>;
  refreshSystemStatus: () => Promise<void>;
  schedule: (callback: () => void | Promise<void>, delay: number) => void;
  selectedDb: string;
  selectedProject: Project | undefined;
  selectedProjectLifecycleJob: Job | undefined;
  selectedProjectOnline: boolean;
  selectedProjectReady: boolean;
  setOpeningOdoo: Dispatch<SetStateAction<boolean>>;
  startProject: (project: Project) => Promise<void>;
  stickyHeader: boolean;
  /** Barre d'onglets de l'interface affinée, posée dans l'en-tête à côté des actions. */
  tabs?: ReactNode;
};

export function ProjectHeader({
  createJob,
  loading,
  mailpit,
  iotbox,
  mobile,
  offlineTest,
  openingOdoo,
  pendingSelectedProjectArrival,
  projectHeaderCompact,
  projectHeaderRef,
  pushToast,
  refreshAllViews,
  chooseDatabase,
  odooDatabases,
  refreshOverview,
  refreshSystemStatus,
  schedule,
  selectedDb,
  selectedProject,
  selectedProjectLifecycleJob,
  selectedProjectOnline,
  selectedProjectReady,
  setOpeningOdoo,
  startProject,
  stickyHeader,
  tabs,
}: ProjectHeaderProps) {
  const pendingSelectedArrivalIsMigration = Boolean(
    pendingSelectedProjectArrival?.title.startsWith(MIGRATION_JOB_PREFIX),
  );
  const selectedProjectHasContainers = Boolean(
    selectedProject &&
    [selectedProject.odoo_status, selectedProject.postgres_status].some(
      (status) => status && status !== "absent" && status !== "docker off",
    ),
  );
  const selectedProjectStarting = selectedProjectLifecycleJob?.title.startsWith("Démarrer ") ?? false;
  const selectedProjectStopping = selectedProjectLifecycleJob?.title.startsWith("Arrêter ") ?? false;
  const selectedOdooServerStopped = odooServerStopped(selectedProject);
  async function requestStopProject() {
    if (!selectedProject) return;
    const job = await createJob("stop_project", { project: selectedProject.name });
    if (job) {
      schedule(refreshOverview, 1200);
      schedule(refreshSystemStatus, 1600);
    }
  }
  const [mobileOpen, setMobileOpen] = useState(false);
  const mobileHere = Boolean(mobile?.running && mobile.project === selectedProject?.name);
  const offlineTestHere = Boolean(offlineTest?.open && offlineTest.project === selectedProject?.name);
  async function requestOfflineTest(action: "start_offline_test" | "stop_offline_test" | "set_offline" | "set_online") {
    const job = await createJob(action, { project: selectedProject?.name });
    if (job) schedule(refreshSystemStatus, 2000);
  }
  async function requestOpenOfflineTest() {
    const url = odooAccessUrl(selectedProject && { ...selectedProject, url: offlineTest?.url ?? "" }, selectedDb);
    if (!(await openExternalUrl(url))) pushToast("error", "Impossible d'ouvrir l'adresse de test.");
  }
  // Relit l'état du serveur Odoo juste avant d'ouvrir : l'aperçu peut dater de quelques secondes.
  async function ensureOdooServer(project: Project): Promise<"ready" | "restarted" | "failed"> {
    const state = await api<{ odoo_server: OdooServerState | null }>(
      `/api/projects/${encodeURIComponent(project.name)}/odoo-server`,
    );
    // Docker trop lent pour répondre : l'ouverture est tentée, comme avant la vérification.
    if (state.odoo_server === "running" || state.odoo_server === "unknown") return "ready";
    pushToast("info", "Odoo était en pause : il redémarre avant de s'ouvrir.");
    const job = await createJob("start_project", { project: project.name });
    if (!job) return "failed";
    schedule(refreshOverview, 1800);
    await waitForJob(job.id);
    void refreshOverview();
    return "restarted";
  }
  async function requestOpenOdoo(debug?: OdooDebugMode) {
    if (!selectedProject || openingOdoo) return;
    // Réserver l'onglet pendant le clic : après l'attente d'Odoo, le navigateur peut bloquer window.open.
    const desktop = isDesktopRuntime();
    const popup = desktop ? null : window.open("about:blank", "_blank");
    if (!desktop && !popup) {
      pushToast("error", "Autorise les fenêtres surgissantes pour ouvrir Odoo, puis réessaie.");
      return;
    }
    if (popup) popup.opener = null;
    setOpeningOdoo(true);
    try {
      const server = await ensureOdooServer(selectedProject);
      if (server === "failed") {
        popup?.close();
        return;
      }
      const url = odooAccessUrl(selectedProject, selectedDb, debug);
      if (popup) {
        if (popup.closed) throw new Error("L'onglet d'ouverture d'Odoo a été fermé. Réessaie.");
        popup.location.replace(url);
      } else if (!(await openExternalUrl(url))) {
        throw new Error("Lien impossible à ouvrir depuis l'application.");
      }
      pushToast(
        "success",
        debug
          ? "La base Odoo a été ouverte en mode développeur dans le navigateur."
          : "La base Odoo a été ouverte dans le navigateur.",
      );
    } catch (err) {
      popup?.close();
      pushToast("error", err instanceof Error ? err.message : "Impossible d'ouvrir Odoo.");
    } finally {
      setOpeningOdoo(false);
    }
  }
  async function requestOpenMailpit() {
    if (!mailpit?.url || !(await openExternalUrl(mailpit.url))) {
      pushToast("error", "Impossible d’ouvrir les e-mails de test.");
    }
  }
  async function requestStartMailpit() {
    await createJob("start_mailpit");
  }
  const projectVersion = selectedProject?.odoo_version ?? "";
  const iotboxSupported = Boolean(iotbox?.versions.includes(projectVersion));
  const linkableDb = Boolean(selectedDb && selectedDb !== "postgres");
  const iotboxHere = Boolean(iotbox?.running && iotbox.project === selectedProject?.name);
  async function requestOpenIotbox() {
    if (!iotbox?.url || !(await openExternalUrl(iotbox.url))) {
      pushToast("error", "Impossible d'ouvrir la page de l'IoT Box.");
    }
  }

  // Un bouton grisé n'affiche pas son info-bulle au clavier ni au toucher : la raison reste écrite à l'écran.
  const openingHint =
    !selectedProjectReady || selectedProjectOnline || selectedProjectLifecycleJob
      ? undefined
      : selectedProject?.odoo_status === "docker off"
        ? "Lance Docker Desktop pour démarrer le projet et ouvrir Odoo."
        : "Démarre le projet pour ouvrir Odoo.";
  const actionWidth = tabs ? undefined : "w-full";
  const projectState = selectedProjectStarting
    ? { label: "Démarrage…", tone: "busy" }
    : selectedProjectStopping
      ? { label: "Arrêt…", tone: "busy" }
      : selectedOdooServerStopped
        ? { label: "Odoo arrêté", tone: "warn" }
        : selectedProjectOnline
          ? { label: "Démarré", tone: "on" }
          : { label: "Arrêté", tone: "off" };
  const titleBlock = (
    <div className="min-w-0 flex-1">
      <div className="flex min-w-0 flex-wrap items-start gap-2">
        <h2
          className={cn(
            // Majuscules comme dans la liste des projets ; le nom réel (dossier, adresse) reste en minuscules.
            "min-w-0 max-w-full break-words text-2xl font-semibold uppercase leading-tight sm:text-3xl",
            projectHeaderCompact && "lg:text-xl",
          )}
        >
          {pendingSelectedProjectArrival?.project || selectedProject?.name || "Aucun projet"}
        </h2>
        {pendingSelectedProjectArrival ? (
          <Badge className="mt-0.5 shrink-0" variant="outline">
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            {pendingSelectedArrivalIsMigration ? "Copie en cours" : "Création en cours"}
          </Badge>
        ) : (
          selectedProject?.odoo_version && (
            <Badge className="mt-0.5 shrink-0" variant="outline">
              Odoo {selectedProject.odoo_version}
            </Badge>
          )
        )}
        {mobileHere && (
          <Badge className="mt-0.5 shrink-0" variant="outline" title="Odoo est visible des appareils du même Wi-Fi.">
            <Smartphone className="h-3.5 w-3.5" />
            Ouvert au Wi-Fi
          </Badge>
        )}
        {tabs && selectedProject && !pendingSelectedProjectArrival && (
          <span className="mt-1 inline-flex shrink-0 items-center gap-1.5 text-sm text-muted-foreground">
            <span
              aria-hidden="true"
              className={cn(
                "h-2 w-2 rounded-full",
                projectState.tone === "on" && "bg-emerald-500",
                projectState.tone === "busy" && "animate-pulse bg-amber-500",
                projectState.tone === "warn" && "bg-amber-500",
                projectState.tone === "off" && "bg-muted-foreground/45",
              )}
            />
            {projectState.label}
          </span>
        )}
      </div>
      <p className={cn("mt-1 max-w-full break-all text-sm text-muted-foreground", projectHeaderCompact && "lg:hidden")}>
        {pendingSelectedProjectArrival
          ? pendingSelectedArrivalIsMigration
            ? "Copie du projet vers son nouvel emplacement. Le journal détaille les étapes en cours."
            : "Préparation du projet local en arrière-plan. Le journal détaille les étapes en cours."
          : selectedProject?.url || "Sélectionne un projet."}
      </p>
    </div>
  );
  // Conteneur démarré sans serveur Odoo : « Démarrer » relance le serveur dans le conteneur.
  const showStopButton = selectedProjectOnline && !selectedOdooServerStopped;
  const startStopButton = showStopButton ? (
    <Button
      key="stop-project"
      className={actionWidth}
      variant="outline"
      disabled={
        !selectedProjectReady || !selectedProjectHasContainers || loading || Boolean(selectedProjectLifecycleJob)
      }
      onClick={requestStopProject}
    >
      {selectedProjectStopping ? <Loader2 className="h-4 w-4 animate-spin" /> : <Square className="h-4 w-4" />}
      {selectedProjectStopping ? "Arrêt…" : "Arrêter"}
    </Button>
  ) : (
    <Button
      key="start-project"
      className={actionWidth}
      disabled={
        !selectedProjectReady ||
        loading ||
        Boolean(selectedProjectLifecycleJob) ||
        selectedProject?.odoo_status === "docker off"
      }
      title={selectedOdooServerStopped ? "Odoo est en pause : Démarrer le relance." : undefined}
      onClick={() => selectedProject && void startProject(selectedProject)}
    >
      {selectedProjectStarting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
      {selectedProjectStarting ? "Démarrage…" : "Démarrer"}
    </Button>
  );
  const openOdooGroup = selectedProject && (
    // Le bouton désactivé ne reçoit pas le survol : l'explication est portée par son conteneur.
    <div className="col-span-2 min-w-0 max-w-full sm:col-span-1">
      <div className="flex">
        <span
          className="flex min-w-0 flex-1"
          title={
            !selectedProjectOnline
              ? "Démarre le projet pour ouvrir Odoo."
              : selectedOdooServerStopped
                ? "Odoo est en pause : il sera relancé avant l'ouverture."
                : undefined
          }
        >
          <Button
            className="w-full whitespace-nowrap rounded-r-none px-3"
            // Une seule action pleine dans l'en-tête : « Démarrer » quand il est affiché, sinon « Ouvrir Odoo ».
            variant={showStopButton ? "default" : "outline"}
            disabled={
              !selectedProjectReady || !selectedProjectOnline || openingOdoo || Boolean(selectedProjectLifecycleJob)
            }
            aria-describedby={
              (selectedProjectOnline && odooDatabases.length) || openingHint ? "odoo-opening-target" : undefined
            }
            onClick={() => requestOpenOdoo()}
          >
            {openingOdoo ? <Loader2 className="h-4 w-4 animate-spin" /> : <ExternalLink className="h-4 w-4" />}
            {openingOdoo ? "Ouverture…" : "Ouvrir Odoo"}
          </Button>
        </span>
        <DropdownMenu.Root modal={false}>
          <DropdownMenu.Trigger>
            <Button
              className="-ml-px shrink-0 rounded-l-none px-2"
              variant="outline"
              disabled={!selectedProjectReady || !selectedProjectOnline || Boolean(selectedProjectLifecycleJob)}
              title="Mode développeur, e-mails de test et périphériques"
              aria-label="Ouvrir les outils du projet"
            >
              <span>Outils</span>
              <ChevronDown className="h-4 w-4" />
            </Button>
          </DropdownMenu.Trigger>
          <DropdownMenu.Content align="end" className="w-[min(22rem,calc(100vw-2rem))]">
            <DropdownMenu.Label>Ouvrir Odoo</DropdownMenu.Label>
            <DropdownMenu.Item
              disabled={!selectedProjectOnline || openingOdoo || Boolean(selectedProjectLifecycleJob)}
              onSelect={() => requestOpenOdoo("1")}
            >
              <Bug className="h-4 w-4" />
              En mode développeur
            </DropdownMenu.Item>
            <DropdownMenu.Item
              disabled={!selectedProjectOnline || openingOdoo || Boolean(selectedProjectLifecycleJob)}
              onSelect={() => requestOpenOdoo("assets")}
            >
              <FileCode className="h-4 w-4" />
              En mode développeur avec les fichiers JS et CSS non compressés
            </DropdownMenu.Item>
            <DropdownMenu.Item disabled={!selectedProjectOnline} onSelect={() => setMobileOpen(true)}>
              <Smartphone className="h-4 w-4" />
              Sur mobile (QR code)
            </DropdownMenu.Item>
            <DropdownMenu.Separator />
            <DropdownMenu.Label>E-mails de test</DropdownMenu.Label>
            {mailpit?.running ? (
              <DropdownMenu.Item onSelect={requestOpenMailpit}>
                <Mail className="h-4 w-4" />
                Voir les e-mails envoyés par les bases de test
              </DropdownMenu.Item>
            ) : (
              <DropdownMenu.Item disabled={!mailpit?.can_start || loading} onSelect={requestStartMailpit}>
                <Mail className="h-4 w-4" />
                {mailpit?.installed
                  ? "Démarrer la boîte de réception de test"
                  : "Installer la boîte de réception de test"}
              </DropdownMenu.Item>
            )}
            <DropdownMenu.Separator />
            <DropdownMenu.Label>Mode hors ligne</DropdownMenu.Label>
            {offlineTestHere ? (
              <>
                <DropdownMenu.Label className="font-mono text-xs select-text">{offlineTest?.url}</DropdownMenu.Label>
                {offlineTest?.online ? (
                  <>
                    <DropdownMenu.Item onSelect={() => void requestOpenOfflineTest()}>
                      <ExternalLink className="h-4 w-4" />
                      Ouvrir l&apos;adresse de test
                    </DropdownMenu.Item>
                    <DropdownMenu.Item
                      disabled={loading}
                      title="Coupe le réseau des pages ouvertes sur l'adresse de test et sur mobile, comme une vraie coupure. Odoo reste démarré. Odoo ne s'en rend compte qu'au prochain clic sur un menu ou une fiche."
                      onSelect={() => void requestOfflineTest("set_offline")}
                    >
                      <WifiOff className="h-4 w-4" />
                      Passer hors ligne
                    </DropdownMenu.Item>
                  </>
                ) : (
                  <DropdownMenu.Item disabled={loading} onSelect={() => void requestOfflineTest("set_online")}>
                    <Wifi className="h-4 w-4" />
                    Repasser en ligne
                  </DropdownMenu.Item>
                )}
                <DropdownMenu.Item disabled={loading} onSelect={() => void requestOfflineTest("stop_offline_test")}>
                  <Square className="h-4 w-4" />
                  Fermer l&apos;adresse de test
                </DropdownMenu.Item>
              </>
            ) : (
              <DropdownMenu.Item
                disabled={loading}
                title="Ouvre Odoo sur une adresse à part, réservée à ce poste. Les pages ouvertes dessus perdent vraiment le réseau quand tu passes hors ligne."
                onSelect={() => void requestOfflineTest("start_offline_test")}
              >
                <WifiOff className="h-4 w-4" />
                Préparer une adresse de test
              </DropdownMenu.Item>
            )}
            <DropdownMenu.Separator />
            <DropdownMenu.Label>Périphériques Odoo (IoT Box virtuelle)</DropdownMenu.Label>
            {iotboxHere ? (
              <>
                <DropdownMenu.Item onSelect={requestOpenIotbox}>
                  <ExternalLink className="h-4 w-4" />
                  Voir les périphériques
                </DropdownMenu.Item>
                <DropdownMenu.Item disabled={loading} onSelect={() => void createJob("stop_iotbox")}>
                  <Square className="h-4 w-4" />
                  Arrêter l&apos;IoT Box
                </DropdownMenu.Item>
              </>
            ) : iotboxSupported ? (
              <DropdownMenu.Item
                disabled={!iotbox?.can_start || loading}
                onSelect={() => void createJob("start_iotbox", { project: selectedProject?.name })}
              >
                <Cpu className="h-4 w-4" />
                {iotbox?.running
                  ? `Passer l'IoT Box sur ce projet (utilisée par ${iotbox.project})`
                  : "Démarrer l'IoT Box"}
              </DropdownMenu.Item>
            ) : (
              <DropdownMenu.Item disabled>
                <Cpu className="h-4 w-4" />
                Disponible pour Odoo {iotbox?.versions.join(", ") || "17.0 à 19.0"}
              </DropdownMenu.Item>
            )}
            {iotboxSupported && (
              <DropdownMenu.Item
                disabled={!iotbox?.can_start || loading || !linkableDb}
                onSelect={() => void createJob("link_iotbox", { project: selectedProject?.name, db: selectedDb })}
              >
                <Plug className="h-4 w-4" />
                {linkableDb
                  ? `Associer les périphériques à ${selectedDb}`
                  : "Choisis une base pour y associer les périphériques"}
              </DropdownMenu.Item>
            )}
          </DropdownMenu.Content>
        </DropdownMenu.Root>
      </div>
      <MobileAccessDialog
        createJob={createJob}
        db={selectedDb !== "postgres" ? selectedDb : ""}
        mobile={mobile}
        onOpenChange={setMobileOpen}
        open={mobileOpen}
        project={selectedProject}
        refreshSystemStatus={refreshSystemStatus}
      />
    </div>
  );

  const databaseSelector = openingHint ? (
    <p id="odoo-opening-target" className="text-sm text-muted-foreground">
      {openingHint}
    </p>
  ) : (
    selectedProjectOnline &&
    odooDatabases.length > 0 && (
      <div id="odoo-opening-target" className="flex min-w-0 flex-wrap items-center gap-2">
        <label htmlFor="project-work-database" className="text-sm font-medium text-muted-foreground">
          Base de travail
        </label>
        <Select value={selectedDb} onValueChange={chooseDatabase}>
          <SelectTrigger id="project-work-database" placeholder="Choisir une base" className="w-full min-w-0 sm:w-56">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {odooDatabases.map((db) => (
              <SelectItem key={db} value={db}>
                {db}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    )
  );
  const refreshButton = refreshAllViews && (
    <Button
      className={actionWidth}
      size={tabs ? "icon" : "default"}
      variant="outline"
      title="Actualiser le projet"
      aria-label="Actualiser le projet"
      onClick={refreshAllViews}
    >
      <RefreshCcw className="h-4 w-4" />
      {!tabs && "Actualiser"}
    </Button>
  );

  if (tabs) {
    return (
      <header
        ref={projectHeaderRef}
        className={cn("sdk-project-header border-b", stickyHeader && "lg:sticky lg:top-0 lg:z-30")}
      >
        <div
          className={cn(
            "px-4 pt-4 transition-[padding] duration-200 motion-reduce:transition-none sm:px-6",
            projectHeaderCompact && "lg:pt-2.5",
          )}
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            {titleBlock}
            {databaseSelector}
          </div>
          <div className="mt-3 flex flex-col-reverse gap-3 min-[1360px]:flex-row min-[1360px]:items-end min-[1360px]:justify-between min-[1360px]:gap-6">
            <div className="min-w-0 overflow-x-auto">{tabs}</div>
            <div className="flex min-w-0 max-w-full shrink-0 flex-wrap items-start gap-2 min-[1360px]:pb-2">
              {refreshButton}
              {startStopButton}
              {openOdooGroup}
            </div>
          </div>
        </div>
      </header>
    );
  }

  return (
    <header
      ref={projectHeaderRef}
      className={cn("sdk-project-header border-b bg-card", stickyHeader && "lg:sticky lg:top-0 lg:z-30 lg:shadow-sm")}
    >
      <div
        className={cn(
          "mx-auto flex max-w-[1500px] flex-col gap-4 px-4 py-4 transition-[padding] duration-200 motion-reduce:transition-none xl:flex-row xl:items-start xl:justify-between",
          projectHeaderCompact && "lg:gap-3 lg:py-2 xl:items-center",
        )}
      >
        <div className="min-w-0 space-y-3">
          {titleBlock}
          {databaseSelector}
        </div>
        <div
          className={cn(
            "grid w-full shrink-0 grid-cols-2 items-start gap-2 xl:w-[540px]",
            refreshButton ? "sm:grid-cols-[auto_auto_minmax(0,1fr)]" : "sm:grid-cols-[auto_minmax(0,1fr)]",
          )}
        >
          {refreshButton}
          {startStopButton}
          {openOdooGroup}
        </div>
      </div>
    </header>
  );
}
