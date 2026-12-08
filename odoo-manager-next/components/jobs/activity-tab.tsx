"use client";

import { type Dispatch, type RefObject, type SetStateAction, useEffect, useMemo, useRef, useState } from "react";
import { DropdownMenu } from "@radix-ui/themes";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock3,
  ChevronRight,
  Copy,
  Loader2,
  Logs,
  MoreHorizontal,
  Square,
  Terminal,
  Trash2,
} from "lucide-react";
import { api } from "@/lib/api";
import { statusLabel } from "@/lib/format";
import { splitJobError } from "@/lib/job-error";
import { isJobActive, isJobUnfinished } from "@/lib/jobs";
import { formatDiagnostics } from "@/lib/projects";
import type { ExternalLogView, Job, Project, ProjectDiagnostics, Toast } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { TabsContent } from "@/components/ui/tabs";
import { REFINED_FOCUS_RING, RefinedPanel } from "@/components/common/refined-layout";
import { JobCancelState, JobProgressPanel, JobStopButton } from "@/components/jobs/job-controls";
import { JobOutputPre, OdooLogsModeBar } from "@/components/jobs/job-output";

const LOG_DESCRIPTION_MAX_LENGTH = 240;

function actionDate(value: string) {
  return new Date(value.replace(" ", "T"));
}

function actionTime(value: string) {
  const date = actionDate(value);
  if (!Number.isFinite(date.getTime())) return value;
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);
  const day = date.toDateString();
  const label =
    day === today.toDateString()
      ? "Aujourd’hui"
      : day === yesterday.toDateString()
        ? "Hier"
        : date.toLocaleDateString("fr-FR", {
            day: "numeric",
            month: "short",
            year: date.getFullYear() === today.getFullYear() ? undefined : "numeric",
          });
  return `${label} · ${date.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
}

function elapsedTime(seconds: number) {
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return minutes ? `${minutes} min ${String(remainder).padStart(2, "0")} s` : `${remainder} s`;
}

function restoreTimings(output: string) {
  const timings = new Map(
    Array.from(
      output.matchAll(/Mesure - ([^:\n]+) : (\d+(?:\.\d+)?) s\b/g),
      ([, label, seconds]) => [label, Number(seconds)] as const,
    ),
  );
  const data = timings.get("chargement SQL avant index");
  const indexes = timings.get("index et contraintes");
  const sql =
    timings.get("chargement SQL et index") ??
    (data !== undefined && indexes !== undefined ? data + indexes : undefined);
  return [
    {
      label: "Vérification de la sauvegarde",
      seconds: timings.get("validation de l’archive") ?? timings.get("validation de l'archive"),
    },
    { label: "Chargement de la base et des index", seconds: sql },
    { label: "Copie des fichiers joints", seconds: timings.get("copie du filestore") },
    { label: "Neutralisation et contrôles", seconds: timings.get("neutralisation et contrôles") },
  ].filter((step): step is { label: string; seconds: number } => step.seconds !== undefined);
}

type ActivityTabProps = {
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  enableLogAutoFollow: () => void;
  logDescriptionExpanded: boolean;
  logOutputRef: RefObject<HTMLPreElement | null>;
  onLogOutputScroll: () => void;
  onShowLogs: (raw?: boolean) => void;
  outputContent: string;
  projectJobs: Job[];
  pushToast: (kind: Toast["kind"], message: string) => void;
  refreshJobs: (detailJobId?: number | null) => Promise<void>;
  scopedExternalLogView: ExternalLogView | null;
  selectedJob: Job;
  selectedJobId: number | null;
  selectedProject: Project | undefined;
  selectedProjectReady: boolean;
  selectJob: (jobId: number) => void;
  setExternalLogView: Dispatch<SetStateAction<ExternalLogView | null>>;
  setJobToCancelId: Dispatch<SetStateAction<number | null>>;
  setLogDescriptionExpanded: Dispatch<SetStateAction<boolean>>;
  setSelectedJobId: Dispatch<SetStateAction<number | null>>;
  stopLiveLogStream: () => void;
};

export function ActivityTab({
  createJob,
  enableLogAutoFollow,
  logDescriptionExpanded,
  logOutputRef,
  onLogOutputScroll,
  onShowLogs,
  outputContent,
  projectJobs,
  pushToast,
  refreshJobs,
  scopedExternalLogView,
  selectJob,
  selectedJob,
  selectedJobId,
  selectedProject,
  selectedProjectReady,
  setExternalLogView,
  setJobToCancelId,
  setLogDescriptionExpanded,
  setSelectedJobId,
  stopLiveLogStream,
}: ActivityTabProps) {
  const reportRef = useRef<HTMLDivElement>(null);
  const [expandedOutputId, setExpandedOutputId] = useState<number | null>(null);
  // Une action en erreur montre sa sortie d'office : c'est là qu'on trouve la cause.
  const [collapsedErrorId, setCollapsedErrorId] = useState<number | null>(null);
  const [errorDetailId, setErrorDetailId] = useState<number | null>(null);
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [terminalOpen, setTerminalOpen] = useState(false);
  const [command, setCommand] = useState("");
  const [launchingCommand, setLaunchingCommand] = useState(false);
  const [historyToClear, setHistoryToClear] = useState<{ project: string; ids: number[] } | null>(null);
  const [clearingHistory, setClearingHistory] = useState(false);
  const [activityElement, setActivityElement] = useState<HTMLDivElement | null>(null);
  const [availableHeight, setAvailableHeight] = useState<number | null>(null);
  async function runCommand(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selectedProject || selectedProject.odoo_status !== "running" || !command.trim() || launchingCommand) return;
    setLaunchingCommand(true);
    try {
      const job = await createJob("container_command", { project: selectedProject.name, command });
      if (job) {
        setCommand("");
        setExpandedOutputId(job.id);
      }
    } finally {
      setLaunchingCommand(false);
    }
  }
  useEffect(() => {
    const grid = activityElement;
    if (!grid) return;
    const update = () => {
      const top = grid.getBoundingClientRect().top;
      const available = Math.floor(window.innerHeight - top - 32);
      // Si l'espace manque totalement (clavier, zoom ou nombreux bandeaux), laisser la page défiler.
      const next = window.innerWidth >= 1024 && available >= 320 ? available : null;
      setAvailableHeight((current) => (current === next ? current : next));
    };
    const observer = new ResizeObserver(update);
    if (grid.parentElement) observer.observe(grid.parentElement);
    window.addEventListener("resize", update);
    window.addEventListener("scroll", update, true);
    update();
    return () => {
      observer.disconnect();
      window.removeEventListener("resize", update);
      window.removeEventListener("scroll", update, true);
    };
  }, [activityElement]);
  async function copyOutput(report = false) {
    try {
      await navigator.clipboard.writeText(
        report && reportRef.current
          ? // Le message complet replié n'est pas à l'écran : le rapport l'emporte quand même.
            `${outputTitle}\n\n${reportRef.current.innerText}${jobError?.detail && !errorDetailVisible ? `\n\nMessage complet : ${jobError.detail}` : ""}`
          : outputContent,
      );
      pushToast("success", report ? "Rapport copié." : "Journal copié.");
    } catch {
      pushToast("error", report ? "Impossible de copier le rapport." : "Impossible de copier le journal.");
    }
  }
  async function showDiagnostics() {
    if (!selectedProject) return;
    stopLiveLogStream();
    try {
      const payload = await api<ProjectDiagnostics>(
        `/api/projects/${encodeURIComponent(selectedProject.name)}/diagnostics`,
      );
      setExternalLogView({
        title: `Diagnostic - ${selectedProject.name}`,
        content: formatDiagnostics(payload),
        project: selectedProject.name,
      });
      enableLogAutoFollow();
      pushToast("info", "Diagnostic projet chargé.");
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Diagnostic indisponible.");
    }
  }
  async function clearJobs() {
    if (!historyToClear || clearingHistory) return;
    setClearingHistory(true);
    try {
      await api<{ ok: boolean }>(`/api/projects/${encodeURIComponent(historyToClear.project)}/jobs`, {
        method: "DELETE",
        body: JSON.stringify({ ids: historyToClear.ids }),
      });
      if (selectedJobId !== null && historyToClear.ids.includes(selectedJobId)) {
        stopLiveLogStream();
        setSelectedJobId(null);
      }
      setHistoryToClear(null);
      await refreshJobs();
    } catch (err) {
      pushToast("error", err instanceof Error ? err.message : "Suppression de l'historique impossible.");
    } finally {
      setClearingHistory(false);
    }
  }
  const finishedJobIds = projectJobs.filter((job) => !isJobUnfinished(job)).map((job) => job.id);
  function confirmHistoryDeletion(ids: number[]) {
    if (selectedProject && ids.length) setHistoryToClear({ project: selectedProject.name, ids });
  }
  const outputTitle = scopedExternalLogView?.title || selectedJob?.title || "Aucune action sélectionnée";
  const outputProgress =
    !scopedExternalLogView && selectedJob && isJobActive(selectedJob) ? selectedJob.progress : null;
  const outputTitleIsLong = outputTitle.length > LOG_DESCRIPTION_MAX_LENGTH;
  const displayedOutputTitle =
    outputTitleIsLong && !logDescriptionExpanded
      ? `${outputTitle.slice(0, LOG_DESCRIPTION_MAX_LENGTH).trimEnd()}…`
      : outputTitle;
  // Une action terminée affiche son résultat avant les détails techniques.
  const finishedJobSummary =
    !scopedExternalLogView && selectedJob && !isJobUnfinished(selectedJob) ? selectedJob : null;
  const selectedJobStop =
    !scopedExternalLogView && selectedJob && isJobUnfinished(selectedJob) ? (
      <JobStopButton job={selectedJob} onRequest={setJobToCancelId} />
    ) : null;
  const failedJobSelected = finishedJobSummary?.status === "error";
  const jobError =
    failedJobSelected && finishedJobSummary.error_message ? splitJobError(finishedJobSummary.error_message) : null;
  const errorDetailVisible = Boolean(jobError?.detail) && errorDetailId === finishedJobSummary?.id;
  const rawOutputVisible =
    finishedJobSummary !== null &&
    (finishedJobSummary.id === expandedOutputId || (failedJobSelected && finishedJobSummary.id !== collapsedErrorId));
  const rawOutputHidden = Boolean(finishedJobSummary) && !rawOutputVisible;
  // Rien à montrer : un terminal vide occuperait la moitié de l'onglet pour dire « Aucune sortie ».
  const outputEmpty = !scopedExternalLogView && !selectedJob;
  const emptyOutputHint = outputEmpty ? (
    <p className="rounded-md border border-dashed px-4 py-6 text-center text-sm text-muted-foreground">
      Sélectionne une action pour lire son journal, ou ouvre le journal Odoo.
    </p>
  ) : null;

  const errorJobs = projectJobs.filter((job) => job.status === "error");
  const showErrorsOnly = errorsOnly && errorJobs.length > 0;
  const displayedJobs = showErrorsOnly ? errorJobs : projectJobs;
  const restoreResult = finishedJobSummary?.result?.kind === "database_restore" ? finishedJobSummary.result : null;
  const installWithout = finishedJobSummary?.result?.kind === "install_without" ? finishedJobSummary.result : null;
  const [relaunchingInstall, setRelaunchingInstall] = useState(false);
  async function installWithoutSkipped() {
    if (!installWithout?.modules?.length || !selectedProject) return;
    setRelaunchingInstall(true);
    try {
      await createJob("install_module", {
        project: selectedProject.name,
        db: installWithout.database,
        modules: installWithout.modules.join(","),
      });
    } finally {
      setRelaunchingInstall(false);
    }
  }
  const completedRestore = restoreResult !== null && finishedJobSummary?.status === "done";
  const timings = useMemo(
    () => (completedRestore ? restoreTimings(outputContent) : []),
    [completedRestore, outputContent],
  );
  const duration = finishedJobSummary?.finished_at
    ? Math.round(
        (actionDate(finishedJobSummary.finished_at).getTime() - actionDate(finishedJobSummary.started_at).getTime()) /
          1000,
      )
    : NaN;
  const stretchOutput = availableHeight !== null && !rawOutputHidden && !outputEmpty;

  return (
    <TabsContent value="logs" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="group" aria-label="Filtrer l’activité" className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant="outline"
            className={cn("min-h-8 rounded-full px-3 py-1", !showErrorsOnly && "!bg-foreground !text-background")}
            aria-pressed={!showErrorsOnly}
            onClick={() => setErrorsOnly(false)}
          >
            Toutes {projectJobs.length}
          </Button>
          <Button
            size="sm"
            variant="outline"
            className={cn("min-h-8 rounded-full px-3 py-1", showErrorsOnly && "!bg-foreground !text-background")}
            aria-pressed={showErrorsOnly}
            disabled={errorJobs.length === 0}
            onClick={() => {
              setErrorsOnly(true);
              if (!finishedJobSummary || finishedJobSummary.status !== "error") {
                setExpandedOutputId(null);
                selectJob(errorJobs[0].id);
              }
            }}
          >
            Erreurs {errorJobs.length}
          </Button>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="sm" onClick={() => onShowLogs()} disabled={!selectedProjectReady}>
            <Logs className="h-4 w-4" />
            Journal Odoo en direct
          </Button>
          <Button variant="outline" size="sm" onClick={showDiagnostics} disabled={!selectedProjectReady}>
            <Activity className="h-4 w-4" />
            Diagnostic du projet
          </Button>
          <DropdownMenu.Root modal={false}>
            <DropdownMenu.Trigger>
              <Button variant="outline" size="icon" className="h-9 w-9" aria-label="Autres actions de l’activité">
                <MoreHorizontal className="h-4 w-4" />
              </Button>
            </DropdownMenu.Trigger>
            <DropdownMenu.Content align="end">
              <DropdownMenu.Item onSelect={() => setTerminalOpen((value) => !value)}>
                <Terminal className="h-4 w-4" />
                {terminalOpen ? "Masquer la commande Odoo" : "Commande Odoo"}
              </DropdownMenu.Item>
              {finishedJobIds.length > 0 && selectedProject && (
                <>
                  <DropdownMenu.Separator />
                  <DropdownMenu.Item
                    disabled={!finishedJobSummary}
                    onSelect={() => finishedJobSummary && confirmHistoryDeletion([finishedJobSummary.id])}
                  >
                    <Trash2 className="h-4 w-4" /> Effacer l’action sélectionnée
                  </DropdownMenu.Item>
                  <DropdownMenu.Item onSelect={() => confirmHistoryDeletion(finishedJobIds)}>
                    <Trash2 className="h-4 w-4" /> Effacer toutes les actions terminées
                  </DropdownMenu.Item>
                </>
              )}
            </DropdownMenu.Content>
          </DropdownMenu.Root>
        </div>
      </div>
      <div
        ref={setActivityElement}
        className="grid min-w-0 items-start gap-4 lg:grid-cols-[minmax(240px,1fr)_minmax(0,2fr)] xl:grid-cols-[minmax(260px,360px)_minmax(0,1.9fr)]"
      >
        <div className="min-w-0">
          {projectJobs.length ? (
            <ol
              aria-label="Actions du projet"
              style={availableHeight === null ? undefined : { maxHeight: availableHeight }}
              className={cn("max-h-[min(56vh,680px)] min-w-0 divide-y overflow-y-auto rounded-[14px] border bg-card")}
            >
              {displayedJobs.map((job) => {
                const jobSelected = !scopedExternalLogView && selectedJob?.id === job.id;
                const Icon =
                  job.status === "done"
                    ? CheckCircle2
                    : job.status === "error"
                      ? AlertTriangle
                      : job.status === "running"
                        ? Loader2
                        : job.status === "cancelled" || job.status === "cancelling"
                          ? Square
                          : Clock3;
                return (
                  <li key={job.id}>
                    <button
                      type="button"
                      className={cn(
                        "flex min-h-12 w-full min-w-0 items-start gap-2.5 px-3.5 py-2.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                        jobSelected ? "bg-selected shadow-[inset_3px_0_0_hsl(var(--primary))]" : "hover:bg-hover",
                      )}
                      aria-pressed={jobSelected}
                      title={job.title}
                      onClick={() => {
                        setExpandedOutputId(null);
                        selectJob(job.id);
                      }}
                    >
                      <span
                        role="img"
                        aria-label={statusLabel(job.status)}
                        title={statusLabel(job.status)}
                        className={cn(
                          "mt-0.5 flex h-[18px] w-[18px] shrink-0 items-center justify-center rounded-full",
                          job.status === "done"
                            ? "bg-emerald-700 text-white"
                            : job.status === "error"
                              ? "bg-destructive text-destructive-foreground"
                              : "bg-muted text-muted-foreground",
                        )}
                      >
                        <Icon
                          aria-hidden="true"
                          className={cn("h-3 w-3", job.status === "running" && "motion-safe:animate-spin text-primary")}
                        />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-bold">{job.title}</span>
                        <span className="block text-xs tabular-nums text-muted-foreground">
                          {actionTime(job.started_at)}
                        </span>
                      </span>
                    </button>
                  </li>
                );
              })}
            </ol>
          ) : (
            <RefinedPanel className="border-dashed p-6 text-center">
              <Logs className="mx-auto h-6 w-6 text-muted-foreground" />
              <p className="mt-3 font-medium">Aucune action enregistrée</p>
              <p className="mt-1 text-sm text-muted-foreground">
                Les prochaines opérations apparaîtront ici avec leur statut.
              </p>
            </RefinedPanel>
          )}
        </div>

        <RefinedPanel
          data-hover-scale="off"
          className={cn("rounded-[14px]", stretchOutput && "flex min-h-0 flex-col")}
          style={stretchOutput ? { height: availableHeight ?? undefined } : undefined}
        >
          <div
            className={cn(
              "flex flex-wrap items-start justify-between gap-3 px-5 pt-5 sm:px-6 sm:pt-6",
              stretchOutput && "max-h-[35%] shrink-0 overflow-y-auto",
            )}
          >
            <div className="min-w-[min(100%,18rem)] flex-1">
              <h3 className="break-words text-xl font-extrabold leading-tight">{displayedOutputTitle}</h3>
              {outputTitleIsLong && (
                <button
                  type="button"
                  className={cn(
                    "mt-1 rounded-sm text-sm font-medium text-primary underline-offset-4 hover:underline",
                    REFINED_FOCUS_RING,
                  )}
                  aria-expanded={logDescriptionExpanded}
                  onClick={() => setLogDescriptionExpanded((expanded) => !expanded)}
                >
                  {logDescriptionExpanded ? "Voir moins" : "Voir plus"}
                </button>
              )}
            </div>
            {!outputEmpty && (
              <Button
                variant={failedJobSelected ? "default" : "outline"}
                size="sm"
                onClick={() => void copyOutput(Boolean(finishedJobSummary))}
              >
                <Copy className="h-4 w-4" />
                {finishedJobSummary ? "Copier le rapport" : "Copier le journal"}
              </Button>
            )}
          </div>
          {terminalOpen && (
            <form
              onSubmit={(event) => void runCommand(event)}
              className={cn(
                "shrink-0 space-y-2 border-b bg-muted/30 px-4 py-3",
                availableHeight !== null && "max-h-[40%] overflow-y-auto",
              )}
            >
              <label htmlFor="project-container-command" className="block text-sm font-semibold">
                Commande dans l’environnement Odoo de {selectedProject?.name}
              </label>
              <p className="text-xs text-muted-foreground">
                Exécute une commande à la fois. Son résultat apparaît dans l’activité. Les commandes peuvent modifier le
                projet.
              </p>
              <div className="flex flex-wrap gap-2 sm:flex-nowrap">
                <Input
                  id="project-container-command"
                  className="min-w-0 flex-1 font-mono"
                  value={command}
                  onChange={(event) => setCommand(event.target.value)}
                  disabled={launchingCommand || selectedProject?.odoo_status !== "running"}
                />
                <Button
                  type="submit"
                  disabled={launchingCommand || selectedProject?.odoo_status !== "running" || !command.trim()}
                >
                  Exécuter
                </Button>
              </div>
              {selectedProject?.odoo_status !== "running" && (
                <p className="text-xs text-muted-foreground">Démarre le projet pour utiliser les commandes.</p>
              )}
            </form>
          )}
          <div className={cn("min-w-0 space-y-3 p-5 sm:px-6 sm:pb-6", stretchOutput && "flex min-h-0 flex-1 flex-col")}>
            <div className={cn(stretchOutput && "min-h-0 max-h-[55%] shrink-0 overflow-y-auto")}>
              {!scopedExternalLogView && selectedJob && <JobCancelState job={selectedJob} action={selectedJobStop} />}
              {!scopedExternalLogView && selectedJob && isJobActive(selectedJob) && (
                <>
                  <JobProgressPanel
                    label={outputProgress?.label || "Traitement en cours"}
                    percent={outputProgress?.percent ?? 0}
                    action={selectedJobStop}
                  />
                  <p className="mb-3 text-xs text-muted-foreground">
                    L’avancement est en partie estimé. Chaque étape peut prendre plus ou moins de temps.
                  </p>
                </>
              )}
              {finishedJobSummary && (
                <>
                  <div ref={reportRef} className="space-y-4">
                    <div
                      className={cn(
                        finishedJobSummary.status === "error"
                          ? "border-l-2 border-destructive py-1 pl-3"
                          : "rounded-xl border p-4",
                        finishedJobSummary.status === "error"
                          ? ""
                          : finishedJobSummary.status === "cancelled"
                            ? "border-amber-500/30 bg-amber-500/[0.08]"
                            : "border-emerald-500/25 bg-emerald-500/[0.08]",
                      )}
                    >
                      <div
                        className={cn(
                          "flex items-center gap-2 text-sm font-semibold",
                          finishedJobSummary.status === "error" && "text-destructive",
                        )}
                      >
                        {finishedJobSummary.status === "error" ? (
                          <AlertTriangle className="h-4 w-4 shrink-0" />
                        ) : finishedJobSummary.status === "cancelled" ? (
                          <Square className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-400" />
                        ) : (
                          <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
                        )}
                        {finishedJobSummary.status === "error"
                          ? "Opération en erreur"
                          : finishedJobSummary.status === "cancelled"
                            ? "Opération arrêtée"
                            : `${restoreResult ? "Restauration réussie" : "Opération réussie"}${Number.isFinite(duration) && duration >= 0 ? ` en ${elapsedTime(duration)}` : ""}`}
                        {jobError?.source && (
                          <span
                            className="rounded-full border border-border px-2 py-0.5 text-xs font-normal text-muted-foreground"
                            title={
                              jobError.source === "odoo"
                                ? "Vient du code des modules ou des données de la base, pas du gestionnaire."
                                : "Vient du gestionnaire, pas d’Odoo."
                            }
                          >
                            {jobError.source === "odoo" ? "Côté Odoo" : "Côté gestionnaire"}
                          </span>
                        )}
                      </div>
                      {jobError ? (
                        <div className="mt-1 space-y-1 break-words text-sm">
                          <p>{jobError.summary}</p>
                          {jobError.cause && <p className="text-muted-foreground">{jobError.cause}</p>}
                          {jobError.detail && (
                            <>
                              <button
                                type="button"
                                className={cn(
                                  "inline-flex items-center gap-1 rounded text-xs text-muted-foreground hover:text-foreground",
                                  REFINED_FOCUS_RING,
                                )}
                                aria-expanded={errorDetailVisible}
                                onClick={() => setErrorDetailId(errorDetailVisible ? null : finishedJobSummary.id)}
                              >
                                <ChevronRight
                                  className={cn("h-3.5 w-3.5", errorDetailVisible && "rotate-90")}
                                  aria-hidden="true"
                                />
                                Message complet
                              </button>
                              {errorDetailVisible && (
                                <p className="font-mono text-xs text-muted-foreground">{jobError.detail}</p>
                              )}
                            </>
                          )}
                        </div>
                      ) : (
                        <p className="mt-1 break-words text-sm text-muted-foreground">
                          {finishedJobSummary.error_message || (
                            <>
                              Terminée :{" "}
                              <span className="tabular-nums">
                                {actionTime(finishedJobSummary.finished_at || finishedJobSummary.started_at)}
                              </span>
                              .
                            </>
                          )}
                        </p>
                      )}
                      {installWithout?.modules?.length ? (
                        <Button
                          className="mt-3"
                          size="sm"
                          disabled={relaunchingInstall}
                          onClick={() => void installWithoutSkipped()}
                        >
                          Installer les {installWithout.modules.length} autres modules sans{" "}
                          {installWithout.skipped?.join(", ")}
                        </Button>
                      ) : null}
                      {restoreResult && (
                        <div className="mt-2 space-y-1 text-sm">
                          <p>
                            {restoreResult.neutralization === "verified" &&
                              `La base ${restoreResult.database || "restaurée"} est prête et neutralisée. Vérifie les connexions propres à tes modules avant les essais.`}
                            {restoreResult.neutralization === "partial" &&
                              "Neutralisation partielle : les autres connexions externes peuvent rester actives. Vérifie-les avant les essais."}
                            {restoreResult.neutralization === "unknown" &&
                              "Neutralisation exécutée et contrôlée, mais son mode n’a pas pu être identifié : vérifie les connexions externes avant les essais."}
                            {restoreResult.neutralization === "disabled" &&
                              "Neutralisation désactivée : vérifie les connexions et automatisations avant d’utiliser la base."}
                            {restoreResult.neutralization === "failed" &&
                              "La base est restaurée, mais la neutralisation a échoué. Corrige la cause et relance Neutraliser depuis les actions de la base."}
                          </p>
                          {restoreResult.restart === "failed" && (
                            <p>
                              Le redémarrage ou l’accès à Odoo a échoué. Consulte le journal, puis redémarre le projet
                              après avoir corrigé la cause.
                            </p>
                          )}
                        </div>
                      )}
                    </div>
                    {timings.length > 0 && (
                      <ol aria-label="Étapes mesurées de la restauration" className="space-y-2 text-sm">
                        {timings.map(({ label, seconds }) => (
                          <li key={label} className="flex items-center gap-2.5">
                            <CheckCircle2
                              className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400"
                              aria-hidden="true"
                            />
                            <span className="flex-1">{label}</span>
                            <span className="shrink-0 font-mono text-xs tabular-nums text-muted-foreground">
                              {elapsedTime(Math.round(seconds))}
                            </span>
                          </li>
                        ))}
                      </ol>
                    )}
                  </div>
                  <div className="mt-4 flex flex-wrap items-center gap-2">
                    <Button
                      variant="secondary"
                      size="sm"
                      aria-expanded={rawOutputVisible}
                      onClick={() => {
                        setExpandedOutputId(rawOutputVisible ? null : finishedJobSummary.id);
                        setCollapsedErrorId(rawOutputVisible ? finishedJobSummary.id : null);
                        if (!rawOutputVisible) enableLogAutoFollow();
                      }}
                    >
                      <ChevronRight className={cn("h-4 w-4", rawOutputVisible && "rotate-90")} aria-hidden="true" />
                      {rawOutputVisible ? "Masquer la sortie technique" : "Afficher la sortie technique"}
                    </Button>
                    {rawOutputVisible && (
                      <Button variant="ghost" size="sm" onClick={() => void copyOutput()}>
                        Copier le journal
                      </Button>
                    )}
                  </div>
                </>
              )}
              <OdooLogsModeBar
                view={scopedExternalLogView}
                onShowFull={() => onShowLogs(true)}
                onShowSummary={() => onShowLogs()}
              />
              {emptyOutputHint}
            </div>
            <JobOutputPre
              outputRef={logOutputRef}
              content={outputContent}
              hidden={rawOutputHidden || outputEmpty}
              onScroll={onLogOutputScroll}
              fillAvailable={stretchOutput}
            />
          </div>
        </RefinedPanel>
      </div>
      <Dialog
        open={Boolean(historyToClear)}
        onOpenChange={(open) => {
          if (!open && !clearingHistory) setHistoryToClear(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Confirmer l’effacement</DialogTitle>
            <DialogDescription>
              {historyToClear &&
                (historyToClear.ids.length === 1
                  ? `Effacer une action de l’historique de ${historyToClear.project} ?`
                  : `Effacer ${historyToClear.ids.length} actions de l’historique de ${historyToClear.project} ?`)}{" "}
              Les actions en cours sont conservées.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" disabled={clearingHistory} onClick={() => setHistoryToClear(null)}>
              Annuler
            </Button>
            <Button variant="destructive" disabled={clearingHistory} onClick={() => void clearJobs()}>
              {clearingHistory ? "Effacement…" : "Effacer"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </TabsContent>
  );
}
