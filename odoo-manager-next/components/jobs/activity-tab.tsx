"use client";

import { type Dispatch, type RefObject, type SetStateAction, useEffect, useState } from "react";
import { DropdownMenu } from "@radix-ui/themes";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock3,
  Copy,
  Loader2,
  Logs,
  Square,
  Terminal,
  Trash2,
} from "lucide-react";
import { api } from "@/lib/api";
import { statusLabel } from "@/lib/format";
import { isJobActive, isJobUnfinished } from "@/lib/jobs";
import { formatDiagnostics } from "@/lib/projects";
import type { ExternalLogView, Job, Project, ProjectDiagnostics, Toast } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { TabsContent } from "@/components/ui/tabs";
import { REFINED_FOCUS_RING, RefinedPanel, RefinedSectionHeader } from "@/components/common/refined-layout";
import { JobCancelState, JobProgressPanel, JobStopButton } from "@/components/jobs/job-controls";
import { JobOutputPre, OdooLogsModeBar } from "@/components/jobs/job-output";

const LOG_DESCRIPTION_MAX_LENGTH = 240;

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
  const [expandedOutputId, setExpandedOutputId] = useState<number | null>(null);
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
      const next = available >= 320 ? available : null;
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
  async function copyOutput() {
    try {
      await navigator.clipboard.writeText(outputContent);
      pushToast("success", "Sortie copiée.");
    } catch {
      pushToast("error", "Impossible de copier la sortie.");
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
  const rawOutputVisible = finishedJobSummary !== null && finishedJobSummary.id === expandedOutputId;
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

  return (
    <TabsContent value="logs" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div role="group" aria-label="Filtrer l’activité" className="flex flex-wrap gap-2">
          <Button
            size="sm"
            variant={showErrorsOnly ? "outline" : "default"}
            aria-pressed={!showErrorsOnly}
            onClick={() => setErrorsOnly(false)}
          >
            Toutes {projectJobs.length}
          </Button>
          <Button
            size="sm"
            variant={showErrorsOnly ? "default" : "outline"}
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
        </div>
      </div>
      <div
        ref={setActivityElement}
        className={cn(
          "grid min-w-0 gap-4 xl:grid-cols-[minmax(240px,300px)_minmax(0,1fr)]",
          availableHeight !== null && "grid-rows-[minmax(0,9rem)_minmax(0,1fr)] xl:grid-rows-1",
        )}
        style={availableHeight === null ? undefined : { height: availableHeight }}
      >
        <div className={cn("min-w-0 space-y-3", availableHeight !== null && "flex min-h-0 flex-col")}>
          <RefinedSectionHeader
            title="Activité du projet"
            count={projectJobs.length}
            actions={
              finishedJobIds.length && selectedProject ? (
                <DropdownMenu.Root modal={false}>
                  <DropdownMenu.Trigger>
                    <Button variant="outline" size="sm">
                      <Trash2 className="h-4 w-4" />
                      Effacer…
                    </Button>
                  </DropdownMenu.Trigger>
                  <DropdownMenu.Content align="end">
                    <DropdownMenu.Item
                      disabled={!finishedJobSummary}
                      onSelect={() => finishedJobSummary && confirmHistoryDeletion([finishedJobSummary.id])}
                    >
                      Effacer l’action sélectionnée
                    </DropdownMenu.Item>
                    <DropdownMenu.Item onSelect={() => confirmHistoryDeletion(finishedJobIds)}>
                      Effacer toutes les actions terminées
                    </DropdownMenu.Item>
                  </DropdownMenu.Content>
                </DropdownMenu.Root>
              ) : undefined
            }
          />
          {projectJobs.length ? (
            <ol
              aria-label="Actions du projet"
              className={cn(
                "max-h-[min(62vh,680px)] min-w-0 divide-y overflow-y-auto rounded-md border bg-card",
                availableHeight !== null && "min-h-0 max-h-none flex-1",
              )}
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
                        "flex min-h-10 w-full min-w-0 items-center gap-2 px-3 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring",
                        jobSelected ? "bg-selected" : "hover:bg-hover",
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
                        className="shrink-0"
                      >
                        <Icon
                          aria-hidden="true"
                          className={cn(
                            "h-4 w-4 text-muted-foreground",
                            job.status === "done" && "text-emerald-600 dark:text-emerald-400",
                            job.status === "error" && "text-destructive",
                            job.status === "running" && "motion-safe:animate-spin text-primary",
                          )}
                        />
                      </span>
                      <span className="min-w-0 flex-1 truncate text-sm font-medium">{job.title}</span>
                      <span className="max-w-[40%] truncate text-xs tabular-nums text-muted-foreground">
                        {job.started_at}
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

        <RefinedPanel className={cn(availableHeight !== null && "flex min-h-0 flex-col")}>
          <div
            className={cn(
              "flex flex-wrap items-start justify-between gap-3 border-b p-4",
              availableHeight !== null && "max-h-[35%] shrink-0 overflow-y-auto",
            )}
          >
            <div className="min-w-[min(100%,18rem)] flex-1">
              <h3 className="break-words text-sm font-semibold">{displayedOutputTitle}</h3>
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
            <div className="flex flex-wrap gap-2">
              <Button
                variant="outline"
                size="sm"
                aria-expanded={terminalOpen}
                onClick={() => setTerminalOpen((value) => !value)}
              >
                <Terminal className="h-4 w-4" /> Commande Odoo
              </Button>
              <Button variant="outline" size="sm" onClick={copyOutput}>
                <Copy className="h-4 w-4" />
                Copier
              </Button>
            </div>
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
                  placeholder="Ex. : pwd"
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
          <div className={cn("min-w-0 p-4", availableHeight !== null && "flex min-h-0 flex-1 flex-col")}>
            <div className={cn(availableHeight !== null && "min-h-0 max-h-[50%] shrink-0 overflow-y-auto")}>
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
                <div
                  className={cn(
                    "mb-3 rounded-md border p-4",
                    finishedJobSummary.status === "error"
                      ? "border-destructive/30 bg-destructive/[0.08]"
                      : finishedJobSummary.status === "cancelled"
                        ? "border-amber-500/30 bg-amber-500/[0.08]"
                        : "border-emerald-500/25 bg-emerald-500/[0.08]",
                  )}
                >
                  <div className="flex items-center gap-2 text-sm font-semibold">
                    {finishedJobSummary.status === "error" ? (
                      <AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />
                    ) : finishedJobSummary.status === "cancelled" ? (
                      <Square className="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
                    ) : (
                      <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-500" />
                    )}
                    {finishedJobSummary.status === "error"
                      ? "Opération en erreur"
                      : finishedJobSummary.status === "cancelled"
                        ? "Opération arrêtée"
                        : "Opération réussie"}
                  </div>
                  <p className="mt-1 break-words text-sm text-muted-foreground">
                    {finishedJobSummary.error_message || (
                      <>
                        Terminée le{" "}
                        <span className="tabular-nums">
                          {finishedJobSummary.finished_at || finishedJobSummary.started_at}
                        </span>
                        .
                      </>
                    )}
                  </p>
                  {finishedJobSummary.result?.kind === "database_restore" && (
                    <div className="mt-2 space-y-1 text-sm">
                      <p>
                        {finishedJobSummary.result.neutralization === "verified" &&
                          "Neutralisation exécutée et contrôlée. Vérifie les connexions propres à tes modules avant les essais."}
                        {finishedJobSummary.result.neutralization === "partial" &&
                          "Neutralisation partielle : les autres connexions externes peuvent rester actives. Vérifie-les avant les essais."}
                        {finishedJobSummary.result.neutralization === "unknown" &&
                          "Neutralisation exécutée et contrôlée, mais son mode n’a pas pu être identifié : vérifie les connexions externes avant les essais."}
                        {finishedJobSummary.result.neutralization === "disabled" &&
                          "Neutralisation désactivée : vérifie les connexions et automatisations avant d’utiliser la base."}
                        {finishedJobSummary.result.neutralization === "failed" &&
                          "La base est restaurée, mais la neutralisation a échoué. Corrige la cause et relance Neutraliser depuis les actions de la base."}
                      </p>
                      {finishedJobSummary.result.restart === "failed" && (
                        <p>
                          Le redémarrage ou l’accès à Odoo a échoué. Consulte le journal, puis redémarre le projet après
                          avoir corrigé la cause.
                        </p>
                      )}
                    </div>
                  )}
                  <Button
                    className="mt-3"
                    variant="outline"
                    size="sm"
                    aria-expanded={rawOutputVisible}
                    onClick={() => {
                      setExpandedOutputId(rawOutputVisible ? null : finishedJobSummary.id);
                      if (!rawOutputVisible) enableLogAutoFollow();
                    }}
                  >
                    {rawOutputVisible ? "Masquer la sortie technique" : "Afficher la sortie technique"}
                  </Button>
                </div>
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
              fillAvailable={availableHeight !== null}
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
          <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <Button variant="outline" disabled={clearingHistory} onClick={() => setHistoryToClear(null)}>
              Annuler
            </Button>
            <Button variant="destructive" disabled={clearingHistory} onClick={() => void clearJobs()}>
              Effacer
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </TabsContent>
  );
}
