"use client";

import { useEffect, useState } from "react";
import { ExternalLink, FolderOpen, GitBranch, Play, Plus, RefreshCw, Square, Trash2 } from "lucide-react";
import type { Job, ModuleRepository, Project, TicketAnnex } from "@/lib/types";
import { Badge } from "@/components/ui/badge";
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
import { TabsContent } from "@/components/ui/tabs";
import { RefinedPanel, RefinedRow, RefinedSectionHeader } from "@/components/common/refined-layout";
import { DefaultPasswordInput } from "@/components/common/default-password-input";
import { DEFAULT_MASTER_PASSWORD } from "@/lib/odoo-defaults";
import { api } from "@/lib/api";
import { gitlabSearchTerm, refMatches } from "@/lib/ticket-branches";

/** Seuls les clones Git propres au projet peuvent porter la branche d'un ticket. */
function gitRepositories(repositories: ModuleRepository[]) {
  return repositories.filter((item) => item.source === "git" && !item.standard);
}

/** `url` et `base` : branche trouvée sur GitLab dans un dépôt que le projet n'a pas (cloné pour le travail). */
type TicketBranchMatch = {
  repository: string;
  name: string;
  branch: string;
  remote: boolean;
  url?: string;
  base?: string;
};
type TicketBranchSearch = { ref: string; matches: TicketBranchMatch[]; unreachable: string[] };
const NEW_BRANCH = "__new__";
const matchKey = (match: TicketBranchMatch) => `${match.url || match.repository}\n${match.branch}`;

// shortcut: seuls les dépôts dont le nom contient le premier mot du projet sont fouillés ; à élargir si un
// client range son code sous un autre nom.
async function gitlabTicketBranches(projectName: string, ref: string): Promise<TicketBranchMatch[]> {
  const bridge = typeof window === "undefined" ? undefined : window.sdkDesktop;
  const term = gitlabSearchTerm(projectName);
  if (!bridge || !term || !(await bridge.gitlabStatus()).connected) return [];
  const projects = await bridge.gitlabProjects(term);
  const found = await Promise.all(
    projects.map((item) =>
      bridge
        .gitlabRefs(item.id, ref)
        .then((refs) =>
          refs.branches
            .filter((branch) => refMatches(branch.name, ref))
            .map((branch) => ({
              repository: "",
              name: item.path,
              branch: branch.name,
              remote: true,
              url: item.sshUrl,
              base: item.defaultBranch,
            })),
        )
        .catch(() => []),
    ),
  );
  return found.flat();
}

type CreateJob = (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;

// Même règle que le serveur (ticket_annexes.normalize_ref) : ti<n> ticket, T<n> tâche.
const REF_RE = /^(ti|t)\d{1,12}$/i;
const SUBJECT_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

function AnnexRow({
  project,
  annex,
  createJob,
  openUrl,
  openFolder,
  disabled,
}: {
  project: Project;
  annex: TicketAnnex;
  createJob: CreateJob;
  openUrl: (url?: string) => Promise<void>;
  openFolder: (folder: string) => Promise<void>;
  disabled: boolean;
}) {
  // Préremplis avec les modules que la branche modifiait à la création de l'annexe.
  const [modules, setModules] = useState((annex.modules ?? []).join(","));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const running = annex.state === "running";
  const run = (operation: string, extra: Record<string, unknown> = {}) =>
    createJob("ticket_annex", { project: project.name, container: annex.container, operation, ...extra });

  return (
    <RefinedPanel>
      <RefinedRow
        title={annex.ref}
        description={
          <>
            <span className="flex flex-wrap items-center gap-2">
              <Badge variant={running ? "default" : "secondary"}>{running ? "En marche" : "Arrêté"}</Badge>
              {annex.branch && (
                <span className="inline-flex items-center gap-1 font-mono text-xs">
                  <GitBranch className="h-3.5 w-3.5" />
                  {annex.branch}
                </span>
              )}
              {annex.database && <span className="text-xs">Base : {annex.database}</span>}
              {!annex.managed && <Badge variant="outline">Lancé hors du gestionnaire</Badge>}
            </span>
            <span className="mt-1 block font-mono text-xs">{annex.host}</span>
          </>
        }
      >
        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" disabled={!running} onClick={() => openUrl(annex.url)}>
            <ExternalLink className="h-4 w-4" />
            Ouvrir
          </Button>
          {annex.source && (
            <Button
              variant="outline"
              title="Ouvre le dossier de la branche, à glisser dans VS Code"
              onClick={() => openFolder(annex.source)}
            >
              <FolderOpen className="h-4 w-4" />
              Dossier
            </Button>
          )}
          {running ? (
            <Button variant="outline" disabled={disabled} onClick={() => run("stop")}>
              <Square className="h-4 w-4" />
              Arrêter
            </Button>
          ) : (
            <Button variant="outline" disabled={disabled} onClick={() => run("start")}>
              <Play className="h-4 w-4" />
              Démarrer
            </Button>
          )}
          <Button
            variant="outline"
            className="border-destructive/60 text-destructive hover:bg-destructive/10"
            disabled={disabled}
            onClick={() => (confirmDelete ? run("delete") : setConfirmDelete(true))}
            onBlur={() => setConfirmDelete(false)}
          >
            <Trash2 className="h-4 w-4" />
            {confirmDelete ? "Confirmer" : "Supprimer"}
          </Button>
        </div>
      </RefinedRow>
      {annex.managed && running && (
        <div className="flex flex-wrap items-center gap-2 px-4 pb-4">
          <Input
            aria-label={`Modules à mettre à jour dans ${annex.ref}`}
            className="max-w-md font-mono text-sm"
            placeholder="module_a,module_b"
            value={modules}
            onChange={(event) => setModules(event.target.value)}
          />
          <Button
            variant="outline"
            disabled={disabled || !/^[a-z0-9_]+( *, *[a-z0-9_]+)*$/.test(modules.trim())}
            onClick={() => run("update", { modules: modules.trim() })}
          >
            <RefreshCw className="h-4 w-4" />
            Mettre à jour ces modules
          </Button>
        </div>
      )}
    </RefinedPanel>
  );
}

function NewAnnexForm({
  project,
  repositories,
  defaultDatabase,
  createJob,
  onDone,
}: {
  project: Project;
  repositories: ModuleRepository[];
  defaultDatabase: string;
  createJob: CreateJob;
  onDone: () => void;
}) {
  const [ref, setRef] = useState("");
  const [subject, setSubject] = useState("");
  // Onglet Modules jamais ouvert : les dépôts du projet sont lus ici, sans base.
  const [fetched, setFetched] = useState<ModuleRepository[] | null>(null);
  useEffect(() => {
    if (repositories.length) return;
    let active = true;
    api<{ repositories?: ModuleRepository[] }>(`/api/projects/${encodeURIComponent(project.name)}/modules`)
      .then((payload) => {
        if (active) setFetched(gitRepositories(payload.repositories ?? []));
      })
      .catch(() => {
        if (active) setFetched([]);
      });
    return () => {
      active = false;
    };
  }, [project.name, repositories.length]);
  const choices = repositories.length ? repositories : (fetched ?? []);
  const [picked, setRepository] = useState("");
  const repository = picked || choices[0]?.id || "";
  const [database, setDatabase] = useState(defaultDatabase || project.databases[0] || "");
  const [copy, setCopy] = useState(true);
  const [masterPwd, setMasterPwd] = useState(DEFAULT_MASTER_PASSWORD);
  const [submitting, setSubmitting] = useState(false);
  const cleanRef = ref.trim();
  const refOk = REF_RE.test(cleanRef);
  // Branches du ticket cherchées dans tous les dépôts du projet, dès que la référence est complète.
  const [search, setSearch] = useState<TicketBranchSearch | null>(null);
  useEffect(() => {
    if (!REF_RE.test(cleanRef)) return;
    let active = true;
    const timer = window.setTimeout(() => {
      api<Omit<TicketBranchSearch, "ref">>(`/api/projects/${encodeURIComponent(project.name)}/ticket-branches`, {
        method: "POST",
        body: JSON.stringify({ ref: cleanRef }),
      })
        .then(async (result) => {
          // Rien dans les dépôts du projet : la branche a pu être poussée dans un autre dépôt du client.
          const outside = result.matches.length
            ? []
            : await gitlabTicketBranches(project.name, cleanRef).catch(() => []);
          if (active) setSearch({ ref: cleanRef.toLowerCase(), ...result, matches: [...result.matches, ...outside] });
        })
        .catch(() => {
          if (active) setSearch({ ref: cleanRef.toLowerCase(), matches: [], unreachable: ["GitLab"] });
        });
    }, 400);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [project.name, cleanRef]);
  const searched = refOk && search?.ref === cleanRef.toLowerCase() ? search : null;
  const matches = searched?.matches ?? [];
  const [pickedBranch, setPickedBranch] = useState("");
  const found =
    pickedBranch === NEW_BRANCH ? null : (matches.find((m) => matchKey(m) === pickedBranch) ?? matches[0] ?? null);
  const creating = Boolean(searched) && !found;
  const subjectOk = !creating || !subject.trim() || SUBJECT_RE.test(subject.trim());
  const branch = refOk
    ? `${ref.trim().toLowerCase().startsWith("ti") ? "ti" : "T"}${ref.trim().replace(/^(ti|t)/i, "")}`
    : "";

  return (
    <>
      <div className="grid items-start gap-3 md:grid-cols-2">
        <label className="grid gap-1.5 text-sm font-medium">
          Référence
          <Input value={ref} onChange={(event) => setRef(event.target.value)} placeholder="ti1234 ou T5678" />
          <span className="text-xs font-normal text-muted-foreground">
            ti + numéro du ticket, ou T + numéro de la tâche Odoo.
          </span>
        </label>
        <div className="grid gap-1.5 text-sm font-medium">
          Branche du travail
          {!refOk ? (
            <span className="text-xs font-normal text-muted-foreground">Saisis la référence pour la chercher.</span>
          ) : !searched ? (
            <span className="text-xs font-normal text-muted-foreground">Recherche dans les dépôts du projet…</span>
          ) : matches.length ? (
            <Select value={found ? matchKey(found) : NEW_BRANCH} onValueChange={setPickedBranch}>
              <SelectTrigger aria-label="Branche du travail">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {matches.map((match) => (
                  <SelectItem key={matchKey(match)} value={matchKey(match)}>
                    {match.branch} · {match.name}
                    {match.url ? " (dépôt hors du projet)" : match.remote ? "" : " (sur ce poste seulement)"}
                  </SelectItem>
                ))}
                <SelectItem value={NEW_BRANCH}>Créer une nouvelle branche</SelectItem>
              </SelectContent>
            </Select>
          ) : (
            <span className="text-xs font-normal text-muted-foreground">
              Aucune branche {cleanRef} trouvée : une nouvelle branche sera créée.
            </span>
          )}
          {searched?.unreachable.length ? (
            <span className="text-xs font-normal text-muted-foreground">
              Serveur injoignable pour : {searched.unreachable.join(", ")}.
            </span>
          ) : null}
          {found?.url && (
            <span className="text-xs font-normal text-muted-foreground">
              Ce dépôt n&apos;est pas dans le projet : il sera téléchargé dans le dossier du travail, et ses modules
              remplacent ceux du projet qui portent le même nom.
            </span>
          )}
          {found && (
            <span className="text-xs font-normal text-muted-foreground">
              Les modules que cette branche modifie seront mis à jour dans la base.
            </span>
          )}
        </div>
        {creating && (
          <label className="grid gap-1.5 text-sm font-medium">
            Sujet (facultatif)
            <Input value={subject} onChange={(event) => setSubject(event.target.value)} placeholder="remise-client" />
            <span
              className={
                subjectOk ? "text-xs font-normal text-muted-foreground" : "text-xs font-normal text-destructive"
              }
            >
              {subjectOk
                ? `Branche : ${branch ? branch + (subject.trim() ? `-${subject.trim()}` : "") : "…"}`
                : "Mots en minuscules séparés par des tirets."}
            </span>
          </label>
        )}
        {creating && (
          <label className="grid gap-1.5 text-sm font-medium">
            Dépôt de modules
            <Select value={repository} onValueChange={setRepository}>
              <SelectTrigger aria-label="Dépôt de modules">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {choices.map((item) => (
                  <SelectItem key={item.id} value={item.id}>
                    {item.name} ({item.branch || "?"})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {!choices.length && (
              <span className="text-xs font-normal text-muted-foreground">
                {fetched === null ? "Lecture des dépôts du projet…" : "Aucun dépôt Git de modules dans ce projet."}
              </span>
            )}
          </label>
        )}
        <label className="grid gap-1.5 text-sm font-medium">
          Base de départ
          <Select value={database} onValueChange={setDatabase}>
            <SelectTrigger aria-label="Base de départ">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {project.databases.map((name) => (
                <SelectItem key={name} value={name}>
                  {name}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </label>
      </div>
      <label className="flex items-start gap-3 rounded-md border bg-muted/35 p-3 text-sm">
        <Checkbox className="mt-0.5" checked={copy} onCheckedChange={(checked) => setCopy(checked === true)} />
        <span>
          <span className="block font-medium">Travailler sur une copie de la base</span>
          <span className="mt-0.5 block text-xs text-muted-foreground">
            Recommandé : la copie ({database ? `${database}_${ref.trim().toLowerCase() || "…"}` : "…"}) est neutralisée,
            et les essais ne touchent pas la base de dev.
          </span>
        </span>
      </label>
      {copy && (
        <label className="grid gap-1.5 text-sm font-medium">
          Mot de passe maître du projet
          <DefaultPasswordInput value={masterPwd} onChange={setMasterPwd} defaultValue={DEFAULT_MASTER_PASSWORD} />
        </label>
      )}
      <DialogFooter>
        <Button variant="outline" disabled={submitting} onClick={onDone}>
          Annuler
        </Button>
        <Button
          data-dialog-submit
          disabled={
            submitting ||
            !searched ||
            !subjectOk ||
            !(found ? found.url || found.repository : repository) ||
            !database ||
            (copy && !masterPwd)
          }
          onClick={async () => {
            setSubmitting(true);
            try {
              const job = await createJob("create_ticket_annex", {
                project: project.name,
                ref: cleanRef,
                subject: found ? "" : subject.trim(),
                repository: found ? found.repository : repository,
                branch: found ? found.branch : "",
                repository_url: found?.url ?? "",
                base: found?.base ?? "",
                db: database,
                copy,
                master_pwd: copy ? masterPwd : "",
              });
              if (job) onDone();
            } finally {
              setSubmitting(false);
            }
          }}
        >
          <Plus className="h-4 w-4" />
          {submitting ? "Lancement…" : "Préparer l'espace"}
        </Button>
      </DialogFooter>
    </>
  );
}

export function TicketAnnexesTab({
  createJob,
  openUrl,
  openFolder,
  selectedProject,
  selectedProjectReady,
  selectedDb,
  moduleRepositories,
}: {
  createJob: CreateJob;
  openUrl: (url?: string) => Promise<void>;
  openFolder: (folder: string) => Promise<void>;
  selectedProject: Project | undefined;
  selectedProjectReady: boolean;
  selectedDb: string;
  moduleRepositories: ModuleRepository[];
}) {
  const [dialogOpen, setDialogOpen] = useState(false);
  const annexes = selectedProject?.ticket_annexes ?? [];
  const repositories = gitRepositories(moduleRepositories);

  return (
    <TabsContent value="tickets">
      <div className="space-y-4">
        <RefinedSectionHeader
          title="Travaux en cours"
          count={annexes.length}
          description={`Un serveur Odoo par ticket ou tâche, sur sa propre branche, à côté de dev.${selectedProject?.name ?? "projet"}, qui garde la sienne.`}
          actions={
            <Button disabled={!selectedProjectReady} onClick={() => setDialogOpen(true)}>
              <Plus className="h-4 w-4" />
              Travailler sur un ticket ou une tâche
            </Button>
          }
        />
        {selectedProject && annexes.length === 0 && (
          <p className="text-sm text-muted-foreground">
            Aucun travail en cours. Chaque ticket ou tâche préparé ici a sa propre adresse pour la recette, tant que son
            serveur tourne.
          </p>
        )}
        {selectedProject &&
          annexes.map((annex) => (
            <AnnexRow
              key={annex.container}
              project={selectedProject}
              annex={annex}
              createJob={createJob}
              openUrl={openUrl}
              openFolder={openFolder}
              disabled={!selectedProjectReady}
            />
          ))}
      </div>
      <Dialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <DialogContent className="max-w-2xl">
          <DialogHeader>
            <DialogTitle>Préparer l&apos;espace d&apos;un ticket ou d&apos;une tâche</DialogTitle>
            <DialogDescription>
              Le ticket ou la tâche doit déjà exister dans Odoo : seul son numéro est utilisé, rien n&apos;y est créé.
              Sa branche est préparée dans un dossier à part, avec un serveur Odoo pour la recette ; le serveur dev ne
              change pas.
            </DialogDescription>
          </DialogHeader>
          {selectedProject && (
            <NewAnnexForm
              project={selectedProject}
              repositories={repositories}
              defaultDatabase={selectedDb}
              createJob={createJob}
              onDone={() => setDialogOpen(false)}
            />
          )}
        </DialogContent>
      </Dialog>
    </TabsContent>
  );
}
