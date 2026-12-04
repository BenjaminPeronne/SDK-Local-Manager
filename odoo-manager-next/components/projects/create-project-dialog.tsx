"use client";

import { useEffect, useId, useRef, useState } from "react";
import { AlertTriangle, CheckCircle2, FolderPlus, GitFork, Layers, Loader2, RefreshCcw, Server } from "lucide-react";
import type { GitLabStatus, StoredRikaCredentials } from "@/lib/desktop";
import { existingProjectNamed, normalizeProjectName, PROJECT_NAME_MAX_LENGTH } from "@/lib/project-name";
import type { ProjectCreationPrerequisites } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  defaultRepositorySource,
  GitLabRepositoryPicker,
  type RepositorySource,
  RepositorySourceToggle,
} from "@/components/gitlab-repository-picker";

const RIKA_AUTO_VERSION = "auto";
const PROJECT_STEPS = ["Nom et version", "Source", "Récapitulatif"] as const;
const PROJECT_SOURCES = [
  { id: "standard", title: "Odoo standard", description: "Odoo Enterprise seul, sans module client.", icon: Layers },
  {
    id: "gitlab",
    title: "Dépôt d’un client sur GitLab",
    description: "Ajoute le dépôt de modules du client à Odoo Enterprise.",
    icon: GitFork,
  },
  {
    id: "rika",
    title: "Copie d’une instance RIKA",
    description: "Récupère une instance existante et détecte sa version d’Odoo.",
    icon: Server,
  },
] as const;

export function PrerequisiteRow({
  ready,
  icon: Icon,
  title,
  detail,
  action,
  optional = false,
}: {
  ready: boolean;
  /** Peut attendre : pas d'alerte orange tant qu'il manque. */
  optional?: boolean;
  icon: React.ComponentType<{ className?: string }>;
  title: string;
  detail: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-4 p-4 sm:flex-row sm:items-center">
      <div className="flex min-w-0 flex-1 items-start gap-4">
        <div
          className={cn(
            "mt-0.5 rounded-md p-2",
            ready
              ? "bg-emerald-50 text-emerald-700 dark:bg-emerald-950 dark:text-emerald-300"
              : optional
                ? "bg-muted text-muted-foreground"
                : "bg-amber-50 text-amber-700 dark:bg-amber-950 dark:text-amber-300",
          )}
        >
          <Icon className="h-4 w-4" />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-2 font-medium">
            {title}
            {ready ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-600" />
            ) : optional ? null : (
              <AlertTriangle className="h-4 w-4 text-amber-600" />
            )}
          </div>
          <div className="mt-0.5 break-words text-xs leading-5 text-muted-foreground">{detail}</div>
        </div>
      </div>
      {action && <div className="shrink-0 pl-12 sm:pl-0">{action}</div>}
    </div>
  );
}

export function CreateProjectDialog({
  guided,
  open,
  onOpenChange,
  prerequisites,
  projects,
  dockerReady,
  loading,
  onRefreshPrerequisites,
  onSubmit,
  gitlabStatus,
  setGitlabStatus,
  onManageGitlab,
}: {
  guided: boolean;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  prerequisites: ProjectCreationPrerequisites | null;
  /** Projets existants : un nom déjà pris, casse ignorée, est signalé avant la création. */
  projects: { name: string }[];
  dockerReady: boolean;
  loading: boolean;
  onRefreshPrerequisites: () => Promise<ProjectCreationPrerequisites | null>;
  onSubmit: (payload: Record<string, unknown>) => Promise<boolean>;
  /** État du compte GitLab, partagé avec la page : l'assistant de jeton le met à jour par-dessus la fenêtre. */
  gitlabStatus: GitLabStatus | null;
  setGitlabStatus: (status: GitLabStatus | null) => void;
  onManageGitlab: () => void;
}) {
  const [step, setStep] = useState(0);
  const contentRef = useRef<HTMLDivElement>(null);
  const sourceGroup = useId();
  // Étape Source : le choix coché prend le focus, les flèches passent d'une source à l'autre sans clic préalable.
  useEffect(() => {
    if (!open || !guided || step !== 1) return;
    contentRef.current
      ?.querySelector<HTMLInputElement>(`input[name="${CSS.escape(sourceGroup)}"]:checked`)
      ?.focus({ preventScroll: true });
  }, [open, guided, step, sourceGroup]);
  const [name, setName] = useState("");
  const [versionChoice, setVersion] = useState("19.0");
  // RIKA : la version vient de la copie ; le choix manuel ne sert que si la copie ne la donne pas.
  const [rikaVersion, setRikaVersion] = useState(RIKA_AUTO_VERSION);
  const [sourceType, setSourceType] = useState<"standard" | "gitlab" | "rika">("standard");
  const [repositoryUrl, setRepositoryUrl] = useState("");
  const [repositoryBranch, setRepositoryBranch] = useState("master");
  const [repositorySource, setRepositorySource] = useState<RepositorySource>("ssh");
  const [rikaInstance, setRikaInstance] = useState("");
  const [rikaLogin, setRikaLogin] = useState("");
  const [rikaPassword, setRikaPassword] = useState("");
  const [startAfterCreationChoice, setStartAfterCreation] = useState(true);
  const [credentialStore, setCredentialStore] = useState<StoredRikaCredentials | null>(null);
  const [rememberRikaLogin, setRememberRikaLogin] = useState(false);
  const [rememberRikaPassword, setRememberRikaPassword] = useState(false);

  useEffect(() => {
    if (!open) {
      setStep(0);
      setStartAfterCreation(true);
      setRikaPassword("");
      setCredentialStore(null);
      return;
    }
    const bridge = window.sdkDesktop;
    if (!bridge) return;
    let cancelled = false;
    bridge
      .rikaCredentials()
      .then((stored) => {
        if (cancelled) return;
        setCredentialStore(stored);
        setRememberRikaLogin(Boolean(stored.login));
        setRememberRikaPassword(Boolean(stored.password));
        if (stored.login) setRikaLogin((current) => current || stored.login);
        if (stored.password) setRikaPassword((current) => current || stored.password);
      })
      .catch(() => {
        if (!cancelled) setCredentialStore(null);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  // Compte GitLab connecté : le dépôt d'addons se choisit dans la liste plutôt que par son URL.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    window.sdkDesktop
      ?.gitlabStatus()
      .then((status) => {
        if (cancelled) return;
        setGitlabStatus(status);
        setRepositorySource(defaultRepositorySource(status));
      })
      .catch(() => {
        if (!cancelled) setGitlabStatus(null);
      });
    return () => {
      cancelled = true;
    };
  }, [open, setGitlabStatus]);

  const hasStoredRikaCredentials = Boolean(credentialStore?.login);

  async function forgetRikaCredentials() {
    await window.sdkDesktop?.clearRikaCredentials();
    setCredentialStore((current) => current && { ...current, login: "", password: "", reason: "" });
    setRememberRikaLogin(false);
    setRememberRikaPassword(false);
  }

  // Le nom envoyé : sans séparateur final, que la saisie garde pour pouvoir continuer le nom.
  const projectName = normalizeProjectName(name, { final: true });
  const nameTaken = existingProjectNamed(projectName, projects);
  const supportedVersions = prerequisites?.supported_versions || ["15.0", "16.0", "17.0", "18.0", "19.0", "20.0"];
  const version = supportedVersions.includes(versionChoice) ? versionChoice : (supportedVersions.at(-1) ?? "19.0");
  const startAfterCreation = dockerReady && startAfterCreationChoice;
  const projectVersion = sourceType === "rika" ? (rikaVersion === RIKA_AUTO_VERSION ? "" : rikaVersion) : version;

  async function submitProject() {
    const created = await onSubmit({
      name: projectName,
      version: projectVersion,
      source_type: sourceType,
      repository_url: sourceType === "gitlab" ? repositoryUrl.trim() : "",
      repository_branch: sourceType === "gitlab" ? repositoryBranch.trim() : "",
      rika_instance: sourceType === "rika" ? rikaInstance.trim() : "",
      rika_login: sourceType === "rika" ? rikaLogin.trim() : "",
      rika_password: sourceType === "rika" ? rikaPassword : "",
      start_after_creation: startAfterCreation,
    });
    const bridge = window.sdkDesktop;
    if (!created || sourceType !== "rika" || !bridge || !credentialStore?.available) return;
    try {
      if (rememberRikaLogin) {
        await bridge.saveRikaCredentials(rikaLogin.trim(), rememberRikaPassword ? rikaPassword : null);
      } else if (hasStoredRikaCredentials) {
        await bridge.clearRikaCredentials();
      }
    } catch {
      // La création est lancée : un échec du trousseau ne doit pas la bloquer.
    }
  }

  const prerequisitesReady = Boolean(
    prerequisites?.workspace_ready && prerequisites.git_available && prerequisites.ssh_key_present,
  );
  const sourceFieldsReady =
    sourceType === "standard" ||
    (sourceType === "gitlab" && Boolean(repositoryUrl.trim() && repositoryBranch.trim())) ||
    (sourceType === "rika" && Boolean(rikaInstance.trim() && rikaLogin.trim() && rikaPassword));
  const nameReady = Boolean(projectName && !nameTaken);
  const finalStep = !guided || step === PROJECT_STEPS.length - 1;

  function goToStep(next: number) {
    setStep(next);
    if (contentRef.current) contentRef.current.scrollTop = 0;
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          "gap-0 overflow-hidden !p-0",
          guided ? "h-[min(780px,calc(100dvh-5rem))] max-w-[680px] !rounded-[18px]" : "max-w-3xl",
        )}
      >
        <DialogHeader className="shrink-0 border-b py-5 pl-5 pr-12 sm:pl-7">
          <DialogTitle className="text-[22px] font-extrabold">Nouveau projet Odoo</DialogTitle>
          <DialogDescription className={guided ? "sr-only" : undefined}>
            Le gestionnaire prépare Odoo Enterprise, Docker et les modules sans ouvrir de terminal.
          </DialogDescription>
          {guided && (
            <ol className="grid grid-cols-3 gap-2 pt-3 text-xs sm:text-sm" aria-label="Étapes de création">
              {PROJECT_STEPS.map((label, index) => (
                <li
                  key={label}
                  aria-current={index === step ? "step" : undefined}
                  className={cn(
                    "flex flex-col gap-1.5 font-semibold",
                    index === step ? "text-foreground" : "text-muted-foreground",
                  )}
                >
                  <span
                    className={cn("h-1 rounded-full", index <= step ? "bg-primary" : "bg-border")}
                    aria-hidden="true"
                  />
                  {index + 1}. {label}
                </li>
              ))}
            </ol>
          )}
        </DialogHeader>

        <div ref={contentRef} className="min-h-0 flex-1 space-y-5 overflow-y-auto px-5 py-6 sm:px-7">
          <div hidden={guided && step !== 0}>
            <div className="grid items-start gap-3 sm:grid-cols-2">
              <div className="grid content-start gap-1.5 text-sm font-medium">
                <label htmlFor="new-project-name">Nom du projet</label>
                <Input
                  id="new-project-name"
                  value={name}
                  maxLength={PROJECT_NAME_MAX_LENGTH}
                  onChange={(event) => setName(normalizeProjectName(event.target.value))}
                  placeholder="client_v19"
                  autoCapitalize="none"
                  autoCorrect="off"
                  spellCheck={false}
                  autoFocus
                  aria-invalid={Boolean(nameTaken)}
                  aria-describedby="new-project-name-hint"
                />
                <span
                  id="new-project-name-hint"
                  className={cn(
                    "min-h-4 break-words text-xs font-normal",
                    nameTaken ? "text-red-700 dark:text-red-300" : "text-muted-foreground",
                  )}
                >
                  {nameTaken
                    ? `Le projet ${nameTaken.name.toUpperCase()} existe déjà : choisis un autre nom.`
                    : projectName
                      ? `Adresse du projet : dev.${projectName}.localhost`
                      : "Mis en forme automatiquement : minuscules, sans espace ni accent."}
                </span>
              </div>
              {(guided || sourceType !== "rika") && (
                <div className="grid content-start gap-1.5 text-sm font-medium">
                  <label htmlFor="new-project-version">Version Odoo</label>
                  <Select value={version} onValueChange={setVersion}>
                    <SelectTrigger id="new-project-version">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      {supportedVersions.map((item) => (
                        <SelectItem key={item} value={item}>
                          Odoo {item}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {guided && (
                    <span className="text-xs font-normal text-muted-foreground">
                      Pour une copie RIKA, la version se règle à l’étape Source.
                    </span>
                  )}
                </div>
              )}
            </div>
          </div>

          <div className="space-y-5" hidden={guided && step !== 1}>
            <fieldset>
              <legend className="mb-3 text-[15px] font-bold">
                {guided ? "D’où vient le code du projet ?" : "Source du projet"}
              </legend>
              <div className={cn("grid gap-2.5", !guided && "sm:grid-cols-3")}>
                {PROJECT_SOURCES.map(({ id, title, description, icon: Icon }) => (
                  <label key={id} className="relative min-w-0 cursor-pointer">
                    <input
                      type="radio"
                      name={sourceGroup}
                      value={id}
                      checked={sourceType === id}
                      onChange={() => setSourceType(id)}
                      className="peer sr-only"
                    />
                    <span
                      className={cn(
                        "flex h-full items-center gap-3 rounded-xl border bg-card p-4 transition-colors hover:border-primary/50 hover:bg-hover peer-checked:border-primary peer-checked:bg-selected peer-focus-visible:ring-2 peer-focus-visible:ring-ring",
                        !guided && "gap-2 rounded-lg px-2.5 py-2",
                      )}
                    >
                      <span
                        className={cn(
                          "flex shrink-0 items-center justify-center bg-primary/10 text-primary",
                          guided ? "h-10 w-10 rounded-[10px]" : "h-6 w-6 rounded-md",
                        )}
                      >
                        <Icon className={guided ? "h-5 w-5" : "h-4 w-4"} aria-hidden="true" />
                      </span>
                      <span className="min-w-0 flex-1">
                        <span className={cn("block font-bold", guided ? "text-[15px]" : "text-sm")}>{title}</span>
                        <span className={cn("mt-0.5 block text-muted-foreground", guided ? "text-[13px]" : "text-xs")}>
                          {description}
                        </span>
                      </span>
                      {guided && (
                        <span
                          aria-hidden="true"
                          className={cn(
                            "h-5 w-5 shrink-0 rounded-full border-2 border-muted-foreground/50",
                            sourceType === id && "border-[6px] border-primary",
                          )}
                        />
                      )}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>

            {sourceType === "gitlab" && (
              <div className="grid gap-3 rounded-xl bg-muted/50 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-medium">Dépôt du client</span>
                  <RepositorySourceToggle
                    value={repositorySource}
                    onChange={setRepositorySource}
                    status={gitlabStatus}
                  />
                </div>
                {repositorySource === "gitlab" && (gitlabStatus?.available || gitlabStatus?.unreadable) ? (
                  <GitLabRepositoryPicker
                    status={gitlabStatus}
                    url={repositoryUrl}
                    branch={repositoryBranch}
                    // La branche au nom de la version Odoo, sinon la branche par défaut du dépôt.
                    preferredBranches={[version]}
                    preferDefaultBranch
                    onChange={({ url, branch }) => {
                      setRepositoryUrl(url);
                      setRepositoryBranch(branch);
                    }}
                    onManageAccount={onManageGitlab}
                    onStatusChange={setGitlabStatus}
                  />
                ) : (
                  <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_10rem]">
                    <label className="grid min-w-0 gap-1.5 text-sm font-medium">
                      URL SSH du dépôt de modules
                      <Input
                        value={repositoryUrl}
                        onChange={(event) => setRepositoryUrl(event.target.value)}
                        placeholder="ssh://git@gitlab.sudokeys.com:10022/sudokeys/client-addons.git"
                      />
                    </label>
                    <label className="grid gap-1.5 text-sm font-medium">
                      Branche
                      <Input
                        value={repositoryBranch}
                        onChange={(event) => setRepositoryBranch(event.target.value)}
                        placeholder="master"
                      />
                    </label>
                  </div>
                )}
                <p className="text-xs text-muted-foreground">Recherche dans GitLab Sudokeys ou colle un lien SSH.</p>
              </div>
            )}

            {sourceType === "rika" && (
              <div className="grid gap-3 border-l-2 border-primary pl-4 sm:grid-cols-2">
                <div className="grid gap-1.5 text-sm font-medium sm:col-span-2">
                  <label htmlFor="rika-project-version">Version Odoo de la copie</label>
                  <Select value={rikaVersion} onValueChange={setRikaVersion}>
                    <SelectTrigger id="rika-project-version">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value={RIKA_AUTO_VERSION}>Détecter automatiquement</SelectItem>
                      {supportedVersions.map((item) => (
                        <SelectItem key={item} value={item}>
                          Odoo {item}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <p className="text-xs font-normal text-muted-foreground">
                    Indique la version si elle manque dans la copie RIKA.
                  </p>
                </div>
                <label className="grid min-w-0 gap-1.5 text-sm font-medium sm:col-span-2">
                  Instance RIKA
                  <Input
                    value={rikaInstance}
                    onChange={(event) => setRikaInstance(event.target.value)}
                    placeholder="prod01"
                  />
                </label>
                <label className="grid min-w-0 gap-1.5 text-sm font-medium">
                  Identifiant Sudokeys
                  <Input
                    value={rikaLogin}
                    onChange={(event) => setRikaLogin(event.target.value)}
                    autoComplete="username"
                  />
                </label>
                <label className="grid min-w-0 gap-1.5 text-sm font-medium">
                  Mot de passe
                  <Input
                    type="password"
                    value={rikaPassword}
                    onChange={(event) => setRikaPassword(event.target.value)}
                    autoComplete="current-password"
                  />
                </label>
                {credentialStore?.available ? (
                  <div className="grid gap-2 rounded-md border bg-muted/35 p-3 text-sm sm:col-span-2">
                    <label className="flex items-start gap-2">
                      <Checkbox
                        className="mt-0.5"
                        checked={rememberRikaLogin}
                        onCheckedChange={(checked) => {
                          setRememberRikaLogin(checked === true);
                          if (checked !== true) setRememberRikaPassword(false);
                        }}
                      />
                      <span>Mémoriser mon identifiant sur cet ordinateur</span>
                    </label>
                    <label className={cn("flex items-start gap-2 pl-6", !rememberRikaLogin && "opacity-50")}>
                      <Checkbox
                        className="mt-0.5"
                        checked={rememberRikaPassword}
                        disabled={!rememberRikaLogin}
                        onCheckedChange={(checked) => setRememberRikaPassword(checked === true)}
                      />
                      <span>Mémoriser aussi le mot de passe</span>
                    </label>
                    <p className="text-xs leading-5 text-muted-foreground">
                      Chiffrés par le coffre-fort du système (Trousseau macOS, DPAPI Windows, trousseau Linux) et
                      enregistrés uniquement si la création démarre. Décocher puis créer efface les identifiants
                      mémorisés.
                    </p>
                    {credentialStore.reason && (
                      <p className="text-xs text-amber-700 dark:text-amber-300">{credentialStore.reason}</p>
                    )}
                    {hasStoredRikaCredentials && (
                      <button
                        type="button"
                        className="justify-self-start text-xs font-medium text-primary underline-offset-2 hover:underline"
                        onClick={() => void forgetRikaCredentials()}
                      >
                        Oublier les identifiants enregistrés
                      </button>
                    )}
                  </div>
                ) : (
                  <p className="text-xs leading-5 text-muted-foreground sm:col-span-2">
                    {credentialStore?.reason
                      ? `${credentialStore.reason} Les identifiants sont transmis uniquement à RIKA pendant cette création.`
                      : "Ces identifiants sont transmis uniquement à RIKA pendant cette création et ne sont pas enregistrés par le gestionnaire."}
                  </p>
                )}
              </div>
            )}
          </div>

          {finalStep && (
            <div className="space-y-4">
              {guided && (
                <dl className="grid gap-x-4 gap-y-2 rounded-md border p-4 text-sm sm:grid-cols-[10rem_minmax(0,1fr)]">
                  <dt className="text-muted-foreground">Nom du projet</dt>
                  <dd className="break-all font-medium">{projectName}</dd>
                  <dt className="text-muted-foreground">Version Odoo</dt>
                  <dd className="font-medium">{projectVersion || "Détectée dans la copie RIKA"}</dd>
                  <dt className="text-muted-foreground">Source</dt>
                  <dd className="break-words font-medium">
                    {PROJECT_SOURCES.find((source) => source.id === sourceType)?.title}
                    {sourceType === "gitlab" && ` · branche ${repositoryBranch.trim()}`}
                    {sourceType === "rika" && ` · ${rikaInstance.trim()}`}
                  </dd>
                </dl>
              )}
              <label
                className={cn("flex items-start gap-3 rounded-md border p-3 text-sm", !dockerReady && "bg-muted/40")}
              >
                <Checkbox
                  className="mt-0.5"
                  checked={startAfterCreation}
                  disabled={!dockerReady}
                  onCheckedChange={(checked) => setStartAfterCreation(checked === true)}
                />
                <span>
                  <span className="block font-medium">Démarrer le projet après la création</span>
                  <span className="block text-xs leading-5 text-muted-foreground">
                    {dockerReady
                      ? "L’accès au projet dans le navigateur sera configuré si nécessaire."
                      : "Docker n’est pas démarré. Le projet pourra être créé puis démarré plus tard."}
                  </span>
                </span>
              </label>

              {!prerequisitesReady && (
                <div className="flex flex-col gap-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950/45 dark:text-amber-100 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex min-w-0 items-start gap-2">
                    <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
                    <span>
                      Pour récupérer les dépôts privés, configure le dossier des projets, Git et ta clé SSH GitLab.
                    </span>
                  </div>
                  <Button size="sm" variant="outline" onClick={() => void onRefreshPrerequisites()}>
                    <RefreshCcw className="h-4 w-4" />
                    Revérifier
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-3 border-t px-5 py-4 sm:px-7">
          <Button
            variant="outline"
            disabled={loading}
            onClick={() => (!guided || step === 0 ? onOpenChange(false) : goToStep(step - 1))}
          >
            {!guided || step === 0 ? "Annuler" : "Retour"}
          </Button>
          {guided && (
            <span className="text-xs text-muted-foreground">
              Étape {step + 1} sur {PROJECT_STEPS.length}
            </span>
          )}
          <Button
            className="ml-auto"
            data-dialog-submit
            disabled={
              loading ||
              (finalStep
                ? !nameReady || !sourceFieldsReady || !prerequisitesReady
                : step === 0
                  ? !nameReady
                  : !sourceFieldsReady)
            }
            onClick={() => (finalStep ? void submitProject() : goToStep(step + 1))}
          >
            {finalStep && (loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <FolderPlus className="h-4 w-4" />)}
            {finalStep ? "Créer le projet" : "Continuer"}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
