"use client";

import {
  type Dispatch,
  type MouseEvent as ReactMouseEvent,
  type SetStateAction,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { DropdownMenu, SegmentedControl } from "@radix-ui/themes";
import {
  Boxes,
  ArrowUp,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronsDownUp,
  ChevronsUpDown,
  CloudDownload,
  FileArchive,
  Loader2,
  MoreHorizontal,
  PlusCircle,
  RefreshCcw,
  RotateCcw,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import { useModuleFilters, type ModuleView, MODULES_PER_PAGE } from "@/hooks/use-module-filters";
import { useRepositoryUpdateChecks } from "@/hooks/use-repository-updates";
import { groupModulesByRepository } from "@/lib/module-repositories";
import { normalizeSearchText } from "@/lib/format";
import type { Job, ModuleInfo, ModuleRepository, Overview, Project } from "@/lib/types";
import { cn } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { TabsContent } from "@/components/ui/tabs";
import { MODULE_STATUS_FILTERS, moduleMatchesStatus } from "@/lib/modules";
import {
  REFINED_FOCUS_RING,
  REFINED_LABEL,
  REFINED_MODULE_COLUMNS,
  RefinedPanel,
} from "@/components/common/refined-layout";
import {
  groupExpanded,
  ModuleRepositoryGroups,
  type RepositoryFolding,
} from "@/components/modules/module-repository-groups";
import { ModuleRow, type ModuleRowActions } from "@/components/modules/module-row";
import { ModuleSelectionBar, type ModuleSelectionBarProps } from "@/components/modules/module-selection-bar";
import { RestoreRepositoryVersionsDialog } from "@/components/modules/restore-repository-versions-dialog";

type ModulesTabProps = {
  canUseDb: boolean;
  checkingUpdatePrerequisites: boolean;
  createJob: (action: string, payload?: Record<string, unknown>) => Promise<Job | null>;
  loading: boolean;
  loadingModules: boolean;
  modulesReady: boolean;
  modules: ModuleInfo[];
  moduleRepositories: ModuleRepository[];
  moduleSelectionBarProps: Omit<
    ModuleSelectionBarProps,
    "filteredCount" | "allFilteredSelected" | "onSelectAllFiltered"
  >;
  selectionBannerRef: (element: HTMLDivElement | null) => void;
  showFloatingModuleActions: boolean;
  openRepositoryImport: () => void;
  openUrl: (url?: string) => Promise<void>;
  openSocleDialog: () => void;
  openZipImport: () => void;
  overview: Overview | null;
  projectHeaderHeight: number;
  projectTabsHeight: number;
  refreshModules: () => Promise<void>;
  requestDeleteCode: (moduleNames: string[]) => void;
  requestTranslationReset: (moduleNames: string[]) => void;
  requestUninstall: (moduleNames: string[]) => void;
  requestUpdateAllOdooModules: () => Promise<void>;
  selectedDb: string;
  selectedModules: Set<string>;
  selectedProject: Project | undefined;
  selectedProjectReady: boolean;
  scrollRoot: HTMLElement | null;
  setSelectedModules: Dispatch<SetStateAction<Set<string>>>;
  stickyHeader: boolean;
};

export function ModulesTab({
  canUseDb,
  checkingUpdatePrerequisites,
  createJob,
  loading,
  loadingModules,
  modulesReady,
  modules,
  moduleRepositories,
  moduleSelectionBarProps,
  selectionBannerRef,
  showFloatingModuleActions,
  openRepositoryImport,
  openUrl,
  openSocleDialog,
  openZipImport,
  overview,
  projectHeaderHeight,
  projectTabsHeight,
  refreshModules,
  requestDeleteCode,
  requestTranslationReset,
  requestUninstall,
  requestUpdateAllOdooModules,
  selectedDb,
  selectedModules,
  selectedProject,
  selectedProjectReady,
  scrollRoot,
  setSelectedModules,
  stickyHeader,
}: ModulesTabProps) {
  const [showScrollTop, setShowScrollTop] = useState(false);
  // Texte d'aide raccourci quand la recherche se rétrécit pour garder les boutons sur la ligne.
  const [narrowSearch, setNarrowSearch] = useState(false);
  const searchBoxRef = useCallback((element: HTMLDivElement | null) => {
    if (!element) return;
    const observer = new ResizeObserver(() => setNarrowSearch(element.offsetWidth < 210));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  function scrollToTop() {
    const behavior = window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth";
    (scrollRoot || window).scrollTo({ top: 0, behavior });
  }
  useEffect(() => {
    const target = scrollRoot || window;
    const update = () => setShowScrollTop((scrollRoot ? scrollRoot.scrollTop : window.scrollY) > 480);
    update();
    target.addEventListener("scroll", update, { passive: true });
    return () => target.removeEventListener("scroll", update);
  }, [scrollRoot]);
  const moduleFilters = useModuleFilters(
    modules,
    selectedProject?.name,
    selectedDb,
    overview?.workspace || "",
    modulesReady,
  );
  const [authorDialogOpen, setAuthorDialogOpen] = useState(false);
  const [authorSearch, setAuthorSearch] = useState("");
  const selectedAuthor = moduleFilters.authors.find((author) => author.value === moduleFilters.author);
  const authorQuery = normalizeSearchText(authorSearch.trim());
  // La page redessine cet onglet même fermé : ces parcours de toute la liste ne suivent que leurs données.
  const matchingAuthors = useMemo(
    () => moduleFilters.authors.filter((author) => normalizeSearchText(author.label).includes(authorQuery)),
    [moduleFilters.authors, authorQuery],
  );
  const filteredNames = useMemo(() => moduleFilters.filtered.map((module) => module.name), [moduleFilters.filtered]);
  const allFilteredSelected = useMemo(
    () => filteredNames.length > 0 && filteredNames.every((name) => selectedModules.has(name)),
    [filteredNames, selectedModules],
  );
  const selectionBarProps: ModuleSelectionBarProps = {
    ...moduleSelectionBarProps,
    filteredCount: filteredNames.length,
    allFilteredSelected,
    onSelectAllFiltered: () => setSelectedModules((current) => new Set([...current, ...filteredNames])),
  };
  const toggleModuleSelection = useCallback(
    (name: string, checked: boolean) => {
      setSelectedModules((current) => {
        const next = new Set(current);
        if (checked) next.add(name);
        else next.delete(name);
        return next;
      });
    },
    [setSelectedModules],
  );
  const toggleModuleFromRow = useCallback(
    (event: ReactMouseEvent<HTMLElement>, name: string) => {
      const target = event.target as HTMLElement;
      // Les contrôles gardent leur action, y compris les menus rendus en portail dont les clics remontent jusqu'ici.
      if (target.closest("button, a, input, select, textarea, label, [role=menu], [role=menuitem], [role=dialog]"))
        return;
      // Sélectionner un nom ou un chemin pour le copier ne coche pas la ligne.
      if (window.getSelection()?.toString()) return;
      setSelectedModules((current) => {
        const next = new Set(current);
        if (!next.delete(name)) next.add(name);
        return next;
      });
    },
    [setSelectedModules],
  );
  const projectName = selectedProject?.name;
  // Modules dont le retour à la version du dépôt attend une confirmation.
  const [pendingRestore, setPendingRestore] = useState<string[]>([]);
  const setModuleStatus = moduleFilters.setStatus;
  // La page recrée ces fonctions à chaque rendu : lues par une ref, elles ne redessinent pas toutes les lignes.
  const latestHandlers = useRef({ createJob, requestDeleteCode, requestTranslationReset, requestUninstall });
  useLayoutEffect(() => {
    latestHandlers.current = { createJob, requestDeleteCode, requestTranslationReset, requestUninstall };
  });
  const rowActions = useMemo<ModuleRowActions>(
    () => ({
      canUseDb,
      installModule: (name) =>
        void latestHandlers.current.createJob("install_module", {
          project: projectName,
          db: selectedDb,
          modules: name,
        }),
      updateModule: (name) =>
        void latestHandlers.current.createJob("update_module", { project: projectName, db: selectedDb, modules: name }),
      showUpdates: () => setModuleStatus("to upgrade"),
      requestDeleteCode: (...args) => latestHandlers.current.requestDeleteCode(...args),
      requestTranslationReset: (...args) => latestHandlers.current.requestTranslationReset(...args),
      requestUninstall: (...args) => latestHandlers.current.requestUninstall(...args),
      restoreRepositoryVersions: setPendingRestore,
      toggleFromRow: toggleModuleFromRow,
      toggleSelection: toggleModuleSelection,
    }),
    [canUseDb, projectName, selectedDb, setModuleStatus, setPendingRestore, toggleModuleFromRow, toggleModuleSelection],
  );
  const repositoryView = moduleFilters.view === "repository";
  // Sur tous les modules du projet, filtres compris ou non : l'action ne dépend pas de ce qui est affiché.
  const modulesToUpgrade = useMemo(
    () => modules.filter((module) => moduleMatchesStatus(module.state, "to upgrade")).map((module) => module.name),
    [modules],
  );
  // Commits plus récents sur le serveur, cherchés à l'ouverture de la vue « Par dépôt » pour tous les
  // dépôts du projet (pas seulement ceux de la recherche) : chaque en-tête le signale.
  useRepositoryUpdateChecks(projectName, moduleRepositories, repositoryView && !loadingModules);
  const stickyTop = stickyHeader ? projectHeaderHeight + projectTabsHeight : 0;
  const repositoryGroups = useMemo(
    () => (repositoryView ? groupModulesByRepository(moduleFilters.filtered, moduleRepositories) : []),
    [moduleFilters.filtered, moduleRepositories, repositoryView],
  );
  // Dépôts repliés ou dépliés à la main, valables pour la recherche en cours : une nouvelle
  // recherche rouvre les dépôts qui ont des résultats.
  const searchKey = moduleFilters.search.trim();
  const [repositoryFolding, setRepositoryFolding] = useState<{ search: string; folding: RepositoryFolding }>({
    search: "",
    folding: {},
  });
  const folding = repositoryFolding.search === searchKey ? repositoryFolding.folding : {};
  const repositoryCount = repositoryGroups.filter((group) => group.repository).length;
  const expandedGroups = repositoryGroups.filter((group) => groupExpanded(group, folding, searchKey !== "")).length;
  function foldGroup(groupId: string, expanded: boolean) {
    setRepositoryFolding((current) => ({
      search: searchKey,
      folding: { ...(current.search === searchKey ? current.folding : {}), [groupId]: expanded },
    }));
  }
  function foldAllGroups(expanded: boolean) {
    setRepositoryFolding({
      search: searchKey,
      folding: Object.fromEntries(repositoryGroups.map((group) => [group.id, expanded])),
    });
  }
  const moduleActions = (
    <div className="flex flex-wrap items-center gap-2">
      <Button
        type="button"
        size="icon"
        variant="ghost"
        onClick={() => void refreshModules()}
        disabled={loadingModules}
        aria-label="Actualiser la liste des modules"
        title="Actualiser la liste des modules"
      >
        <RefreshCcw className={cn("h-4 w-4", loadingModules && "animate-spin")} />
      </Button>
      {/* Les imports de code sont regroupés : ils mènent tous à « ajouter des modules au projet ».
                    Menus non modaux : le verrou de défilement de Radix détache l'en-tête et la barre latérale collés. */}
      <DropdownMenu.Root modal={false}>
        <DropdownMenu.Trigger>
          {/* Action principale de l'onglet, teintée : la mise à jour passe devant quand des modules l'attendent. */}
          <Button disabled={!selectedProjectReady} variant={modulesToUpgrade.length > 0 ? "outline" : "accent"}>
            <PlusCircle className="h-4 w-4" />
            Ajouter des modules
            <ChevronDown className="h-4 w-4" />
          </Button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Content align="end" className="min-w-64">
          <DropdownMenu.Item disabled={loading} onSelect={openRepositoryImport}>
            <CloudDownload className="h-4 w-4" />
            Depuis un dépôt de code
          </DropdownMenu.Item>
          <DropdownMenu.Item onSelect={openZipImport}>
            <FileArchive className="h-4 w-4" />
            {/* Nom choisi par l'équipe : ne pas le renommer. */}
            Ajouter un pauvre zip
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Root>
      {/* Actions plus rares rangées dans « ⋯ » : « Ajouter des modules » reste la seule action principale. */}
      <DropdownMenu.Root modal={false}>
        <DropdownMenu.Trigger>
          <Button
            size="icon"
            variant="outline"
            aria-label="Autres actions sur les modules"
            title="Autres actions sur les modules"
          >
            {checkingUpdatePrerequisites ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <MoreHorizontal className="h-4 w-4" />
            )}
          </Button>
        </DropdownMenu.Trigger>
        <DropdownMenu.Content align="end" className="min-w-64">
          <DropdownMenu.Item disabled={!selectedProjectReady || loading} onSelect={openSocleDialog}>
            <Boxes className="h-4 w-4" />
            Installer des applications Odoo
          </DropdownMenu.Item>
          <DropdownMenu.Item
            disabled={!selectedProjectReady || loading || checkingUpdatePrerequisites}
            onSelect={() => void requestUpdateAllOdooModules()}
          >
            <RefreshCcw className="h-4 w-4" />
            Mise à jour complète Odoo
          </DropdownMenu.Item>
        </DropdownMenu.Content>
      </DropdownMenu.Root>
    </div>
  );
  // Filtres et sélection des modules : identiques en affichage classique et affiné.
  const moduleFiltersBlock = (
    <section aria-label="Recherche et filtres des modules" className="space-y-2">
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        <div ref={searchBoxRef} className="relative min-w-[150px] flex-1">
          <Search
            className="pointer-events-none absolute left-3 top-1/2 z-10 h-4 w-4 -translate-y-1/2 text-muted-foreground"
            aria-hidden="true"
          />
          <Input
            className="pl-9"
            aria-label="Rechercher un module par nom, titre ou auteur"
            placeholder={narrowSearch ? "Rechercher…" : "Rechercher un module"}
            value={moduleFilters.search}
            onChange={(event) => moduleFilters.setSearch(event.target.value)}
          />
        </div>
        <Select value={moduleFilters.origin} onValueChange={moduleFilters.setOrigin}>
          {/* Le déclencheur maison ignore ses enfants : le libellé vient de l'option choisie. */}
          <SelectTrigger className="w-auto shrink-0" aria-label="Filtrer par origine">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">Toutes les origines</SelectItem>
            <SelectItem value="odoo">Odoo Community</SelectItem>
            <SelectItem value="enterprise">Odoo Enterprise</SelectItem>
            <SelectItem value="other">Autre</SelectItem>
          </SelectContent>
        </Select>
        <Dialog
          open={authorDialogOpen}
          onOpenChange={(open) => {
            setAuthorDialogOpen(open);
            if (!open) setAuthorSearch("");
          }}
        >
          <DialogTrigger>
            <Button
              variant="outline"
              className="shrink-0 font-normal shadow-[inset_0_0_0_1px_hsl(var(--input))]"
              aria-label="Filtrer par auteur"
              title={selectedAuthor?.label}
            >
              <SlidersHorizontal className="h-4 w-4" />
              {selectedAuthor ? <span className="max-w-28 truncate">{selectedAuthor.label}</span> : "Auteur"}
            </Button>
          </DialogTrigger>
          <DialogContent className="max-w-lg gap-4 overflow-hidden">
            <DialogHeader>
              <DialogTitle>Filtrer par auteur</DialogTitle>
              <DialogDescription>Choisis un auteur pour limiter les résultats.</DialogDescription>
            </DialogHeader>
            <span className="-mb-2 text-sm font-semibold">Auteur</span>
            <Input
              aria-label="Rechercher un auteur"
              placeholder="Rechercher un auteur"
              value={authorSearch}
              onChange={(event) => setAuthorSearch(event.target.value)}
            />
            <Button
              variant="outline"
              className="w-full justify-start border border-primary/40 bg-primary/[0.06] text-left hover:bg-primary/[0.12]"
              onClick={() => {
                moduleFilters.setAuthor("all");
                setAuthorDialogOpen(false);
              }}
            >
              <RotateCcw className="h-4 w-4 text-primary" />
              <span className="flex-1">Afficher tous les auteurs</span>
              {moduleFilters.author === "all" && <Check className="h-4 w-4 shrink-0 text-primary" />}
            </Button>
            <div className="max-h-[min(50vh,24rem)] overflow-y-auto rounded-md border" aria-label="Auteurs disponibles">
              {matchingAuthors.map((author) => (
                <button
                  key={author.value}
                  type="button"
                  className="flex w-full items-center justify-between gap-3 border-t px-4 py-3 text-left text-sm first:border-t-0 hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                  onClick={() => {
                    moduleFilters.setAuthor(author.value);
                    setAuthorDialogOpen(false);
                  }}
                >
                  <span className="min-w-0 break-words">{author.label}</span>
                  {moduleFilters.author === author.value && <Check className="h-4 w-4 shrink-0 text-primary" />}
                </button>
              ))}
              {matchingAuthors.length === 0 && (
                <p className="px-4 py-4 text-sm text-muted-foreground">Aucun auteur trouvé.</p>
              )}
            </div>
          </DialogContent>
        </Dialog>
        <SegmentedControl.Root
          className="modules-view-control"
          size="3"
          value={moduleFilters.view}
          onValueChange={(value) => moduleFilters.setView(value as ModuleView)}
          aria-label="Affichage des modules"
        >
          <SegmentedControl.Item value="repository">Par dépôt</SegmentedControl.Item>
          <SegmentedControl.Item value="list">Liste</SegmentedControl.Item>
        </SegmentedControl.Root>
        {moduleActions}
      </div>
      {!canUseDb && (
        <p className="text-xs font-medium text-primary">
          Choisis la base de travail dans l’en-tête du projet pour installer ou mettre à jour des modules.
        </p>
      )}
    </section>
  );
  // Pastilles d'état avec leur nombre de modules : l'état du projet se lit d'un coup d'œil.
  const moduleViewBlock = (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div role="radiogroup" aria-label="Filtrer par état" className="flex flex-wrap items-center gap-2">
        {MODULE_STATUS_FILTERS.map(({ value, label }) => {
          const checked = moduleFilters.status === value;
          return (
            <button
              key={value}
              type="button"
              role="radio"
              aria-checked={checked}
              onClick={() => moduleFilters.setStatus(value)}
              className={cn(
                "inline-flex h-8 items-center gap-2 rounded-full border px-3 text-sm font-medium transition-colors",
                REFINED_FOCUS_RING,
                checked
                  ? "border-foreground bg-foreground text-background"
                  : moduleFilters.statusCounts[value] === 0
                    ? "text-muted-foreground hover:bg-hover"
                    : "hover:bg-hover",
              )}
            >
              {label}
              <span className="font-mono text-xs tabular-nums opacity-80">{moduleFilters.statusCounts[value]}</span>
            </button>
          );
        })}
        {moduleFilters.active && (
          <button
            type="button"
            className="ml-1 text-xs font-medium text-primary underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={moduleFilters.reset}
          >
            Effacer les filtres
          </button>
        )}
      </div>
      {canUseDb && (
        <p className="text-sm text-muted-foreground">
          Installation dans{" "}
          <strong className="break-all font-mono text-xs font-medium text-foreground">{selectedDb}</strong>
        </p>
      )}
      {modulesToUpgrade.length > 0 && (
        <Button
          variant="accent"
          disabled={!selectedProjectReady || !canUseDb || loading}
          title={canUseDb ? undefined : "Choisis une base pour mettre à jour les modules"}
          onClick={() => moduleSelectionBarProps.onUpdate(modulesToUpgrade)}
        >
          <RefreshCcw className="h-4 w-4" />
          Mettre à jour {modulesToUpgrade.length} module{modulesToUpgrade.length > 1 ? "s" : ""}
        </Button>
      )}
      {repositoryView && repositoryGroups.length > 0 && (
        // Compteur court et boutons en icônes : la ligne reste à côté des pastilles sur un petit écran.
        <div className="ml-auto flex shrink-0 items-center gap-1">
          <span className="mr-1 text-xs text-muted-foreground">
            {repositoryCount} dépôt{repositoryCount > 1 ? "s" : ""}
          </span>
          <Button
            type="button"
            size="icon"
            variant="ghost"
            className="h-8 w-8"
            disabled={expandedGroups === repositoryGroups.length}
            onClick={() => foldAllGroups(true)}
            aria-label="Tout déplier"
            title="Tout déplier"
          >
            <ChevronsUpDown className="h-4 w-4" />
          </Button>
          <Button
            type="button"
            size="icon"
            variant="ghost"
            className="h-8 w-8"
            disabled={expandedGroups === 0}
            onClick={() => foldAllGroups(false)}
            aria-label="Tout replier"
            title="Tout replier"
          >
            <ChevronsDownUp className="h-4 w-4" />
          </Button>
        </div>
      )}
    </div>
  );
  const modulePaginationBlock = !repositoryView && moduleFilters.filtered.length > 0 && (
    <div className="flex flex-col gap-3 border-t bg-muted/30 px-3 py-2 text-sm sm:flex-row sm:items-center sm:justify-between">
      <span className="text-muted-foreground">
        {Math.min((moduleFilters.page - 1) * MODULES_PER_PAGE + 1, moduleFilters.filtered.length)}–
        {Math.min(moduleFilters.page * MODULES_PER_PAGE, moduleFilters.filtered.length)} sur{" "}
        {moduleFilters.filtered.length} module{moduleFilters.filtered.length > 1 ? "s" : ""}
      </span>
      <div className="flex items-center gap-2">
        <Button
          size="icon"
          variant="outline"
          disabled={moduleFilters.page <= 1}
          onClick={() => moduleFilters.setPage((page) => Math.max(1, page - 1))}
          aria-label="Page précédente"
          title="Page précédente"
        >
          <ChevronLeft className="h-4 w-4" />
        </Button>
        <span className="min-w-20 text-center tabular-nums">
          Page {moduleFilters.page}/{moduleFilters.pageCount}
        </span>
        <Button
          size="icon"
          variant="outline"
          disabled={moduleFilters.page >= moduleFilters.pageCount}
          onClick={() => moduleFilters.setPage((page) => Math.min(moduleFilters.pageCount, page + 1))}
          aria-label="Page suivante"
          title="Page suivante"
        >
          <ChevronRight className="h-4 w-4" />
        </Button>
      </div>
    </div>
  );
  const moduleEmptyState = (
    <div className="grid justify-items-center gap-3 p-6 text-center text-sm text-muted-foreground">
      <span>
        {loadingModules
          ? "Lecture des modules du projet…"
          : modules.length
            ? "Aucun module ne correspond aux filtres actuels."
            : "Aucun module Odoo trouvé dans le dossier du projet."}
      </span>
      {!loadingModules && moduleFilters.active && (
        <Button type="button" size="sm" variant="outline" onClick={moduleFilters.reset}>
          Effacer les filtres
        </Button>
      )}
    </div>
  );

  return (
    <TabsContent value="modules" aria-label="Modules">
      <div className="space-y-4">
        {moduleFiltersBlock}
        <section aria-labelledby="modules-results-title" className="space-y-3">
          <h4 id="modules-results-title" className="sr-only">
            {repositoryView ? "Dépôts et modules" : "Liste des modules"}
          </h4>
          {moduleViewBlock}
          <div ref={selectionBannerRef}>
            <ModuleSelectionBar {...selectionBarProps} />
          </div>
          {/* overflow-clip arrondit les coins sans créer de conteneur de défilement, contrairement à
              overflow-hidden qui empêcherait l'en-tête de rester collé. L'en-tête reste donc un bandeau droit :
              des coins arrondis collés en haut laisseraient voir les lignes qui défilent derrière. */}
          <RefinedPanel className="overflow-clip">
            {!repositoryView && (
              <div className="z-10 hidden border-b bg-card xl:sticky xl:block" style={{ top: stickyTop }}>
                <div
                  className={cn("grid items-center gap-3 bg-muted/60 px-3 py-2", REFINED_LABEL, REFINED_MODULE_COLUMNS)}
                >
                  <div>Module</div>
                  <div>État</div>
                  <div>Version / origine</div>
                  <div className="text-right">Actions</div>
                </div>
              </div>
            )}
            {repositoryView ? (
              repositoryGroups.length ? (
                <ModuleRepositoryGroups
                  createJob={createJob}
                  folding={folding}
                  groups={repositoryGroups}
                  onFold={foldGroup}
                  openUrl={openUrl}
                  projectName={projectName}
                  rowActions={rowActions}
                  searchActive={searchKey !== ""}
                  selectedModules={selectedModules}
                  setSelectedModules={setSelectedModules}
                  stickyTop={stickyTop}
                  workspace={overview?.workspace}
                />
              ) : (
                moduleEmptyState
              )
            ) : (
              <div className="min-w-0">
                {moduleFilters.visible.length
                  ? moduleFilters.visible.map((module) => (
                      <ModuleRow
                        key={module.name}
                        actions={rowActions}
                        module={module}
                        selected={selectedModules.has(module.name)}
                        workspace={overview?.workspace}
                      />
                    ))
                  : moduleEmptyState}
              </div>
            )}
            {modulePaginationBlock}
          </RefinedPanel>
        </section>
      </div>
      {showFloatingModuleActions && (
        <div
          className="pointer-events-none fixed inset-x-0 bottom-0 z-40 flex justify-center bg-gradient-to-t from-background via-background/85 to-transparent px-4 pb-4 pt-12 lg:left-80"
          role="region"
          aria-label="Actions sur les modules sélectionnés"
        >
          <ModuleSelectionBar {...selectionBarProps} floating />
        </div>
      )}
      {showScrollTop && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          className={cn(
            "fixed left-1/2 z-30 -translate-x-1/2 rounded-full border border-primary/50 bg-card px-4 text-primary shadow-lg hover:bg-selected lg:left-[calc(50%+10rem)]",
            showFloatingModuleActions ? "bottom-28" : "bottom-6",
          )}
          onClick={scrollToTop}
          title="Revenir en haut des modules"
        >
          <ArrowUp className="h-4 w-4" />
          Haut de page
        </Button>
      )}
      <RestoreRepositoryVersionsDialog
        modules={pendingRestore}
        onCancel={() => setPendingRestore([])}
        onSubmit={async () => {
          const job = await createJob("restore_module_source", {
            project: projectName,
            modules: pendingRestore.join(","),
          });
          if (job) setPendingRestore([]);
        }}
      />
    </TabsContent>
  );
}
