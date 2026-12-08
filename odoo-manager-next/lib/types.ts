type InterfaceIcon = "manager" | "local";

export type OdooServerState = "running" | "stopped" | "unknown";

export type Project = {
  name: string;
  odoo_status: string;
  /** Serveur Odoo lancé dans le conteneur ; nul quand le conteneur Odoo ne tourne pas. */
  odoo_server?: OdooServerState | null;
  postgres_status: string;
  odoo_version?: string;
  /** Version de Python choisie dans les réglages ; vide : celle de l'image. */
  python_version?: string;
  /** Contenu de init/requirements_pip.txt ; vide sans fichier. */
  pip_requirements?: string;
  url: string;
  database_manager_url: string;
  databases: string[];
  database_versions?: Record<string, string>;
  /** Échéance de chaque base connue ; `expires_at` nul pour une base vide créée ici, conservée. */
  database_retention?: Record<string, DatabaseRetention>;
  /** Serveurs Odoo de tickets, à côté de dev, chacun sur sa branche. */
  ticket_annexes?: TicketAnnex[];
};

export type TicketAnnex = {
  container: string;
  ref: string;
  host: string;
  url: string;
  state: string;
  database: string;
  branch: string;
  source: string;
  /** Modules modifiés par la branche, relevés à la création. */
  modules?: string[];
  /** Lancée par le gestionnaire ; sinon lancée à la main (une skill, un terminal). */
  managed: boolean;
};

export type DatabaseRetention = {
  /** Heure de la suppression automatique, en secondes depuis 1970. */
  expires_at: number | null;
  origin: "created" | "restored" | "duplicated" | "detected" | string;
};

export type Overview = {
  workspace: string;
  docker_ok: boolean;
  docker_message: string;
  projects: Project[];
  /** Dossiers où Docker a déjà lancé des projets Odoo, rempli seulement quand le workspace est vide. */
  other_project_folders?: string[];
};

/** Ce que prend un projet allumé, en part de l'ordinateur entier. */
export type ProjectResources = {
  name: string;
  cpu_percent: number;
  memory: number;
  memory_percent: number;
  /** Dernier démarrage, en secondes depuis 1970 ; nul si Docker ne l'a pas donné. */
  started_at?: number | null;
};

export type ResourcesReport = {
  host: { memory: number; cpus: number };
  /** Docker entier (projets et autres conteneurs), en part de l'ordinateur. */
  docker: { memory: number; cpus: number; memory_used: number; cpu_percent: number; memory_percent: number };
  /** Délai de l'arrêt automatique en secondes ; nul quand il est désactivé. */
  auto_stop_after: number | null;
  projects: ProjectResources[];
};

export type DockerStatus = {
  state: "missing" | "starting" | "stopped" | "ready" | string;
  installed: boolean;
  running: boolean;
  message: string;
  platform: string;
  execution_mode: string;
  can_start: boolean;
  version?: string;
  install_guide?: InstallGuide;
};

export type InstallGuide = {
  title: string;
  download_url: string;
  install_url: string;
  steps: string[];
};

export type TraefikStatus = {
  state: "missing" | "invalid" | "stopped" | "running" | "conflict" | string;
  path: string;
  installed: boolean;
  running: boolean;
  message: string;
  // Port HTTP réellement publié par Traefik (80 par défaut, personnalisable dans son compose).
  http_port?: number;
  container?: string;
  external?: boolean;
  repo?: string;
  requires_docker: boolean;
  can_install: boolean;
  can_start: boolean;
};

// Liens de odoo/addons créés par WSL dans les anciennes versions Windows.
export type AddonLinksStatus = {
  supported: boolean;
  wsl_links: number;
  interrupted: boolean;
  native_symlinks: boolean;
};

// Capture locale des e-mails : les bases neutralisées envoient vers mailpit:1025.
export type MailpitStatus = {
  state: string;
  running: boolean;
  installed: boolean;
  message: string;
  url: string;
  can_start: boolean;
};

// IoT Box virtuelle partagée : elle tourne avec le code Odoo d'un projet (`project`, `version`) à la fois.
export type IotBoxStatus = {
  state: string;
  running: boolean;
  installed: boolean;
  project: string;
  version: string;
  /** Versions d'Odoo avec lesquelles la box sait tourner. */
  versions: string[];
  url: string;
  can_start: boolean;
};

// Dernière version publiée sur GitLab. `checked` est faux quand GitLab n'a pas pu être lu.
/** Changements d'une version, en phrases simples. */
export type ReleaseNotesEntry = { version: string; date: string; items: string[] };

export type ReleaseNotes = {
  current: string;
  /** Version installée et précédentes, la plus récente en tête. */
  installed: ReleaseNotesEntry[];
  /** Versions qu'apporte la mise à jour proposée ; vide sans mise à jour. */
  upcoming: ReleaseNotesEntry[];
  /** Pourquoi les nouveautés de la mise à jour manquent, en clair ; vide sinon. */
  upcoming_error: string;
};

export type AppUpdate = {
  current: string;
  latest: string;
  /** Tag GitLab de la version (app-v0.14.0-build1) : l'application de bureau y télécharge l'installateur. */
  tag: string;
  update_available: boolean;
  url: string;
  checked: boolean;
  /** Raison, en clair, d'une vérification impossible (GitLab injoignable, clé SSH refusée…). */
  error?: string;
  /** Heure de la vérification, en secondes depuis 1970. */
  checked_at?: number;
};

export type MobileAccessStatus = {
  running: boolean;
  project: string;
  url: string;
  can_start: boolean;
};

export type OfflineTestStatus = {
  open: boolean;
  online: boolean;
  project: string;
  url: string;
};

export type SystemStatus = {
  docker: DockerStatus;
  traefik?: TraefikStatus;
  mailpit?: MailpitStatus;
  iotbox?: IotBoxStatus;
  mobile?: MobileAccessStatus;
  offline_test?: OfflineTestStatus;
  workspace: string;
  workspace_exists: boolean;
  /** Dossier des projets synchronisé par iCloud (macOS) : les bases des clients partent en ligne. */
  workspace_icloud_synced?: boolean;
  abandoned_staging?: { count: number; names: string[]; oldest_modified_at: number };
};

export type MigrationCandidate = {
  name: string;
  source: string;
  already_migrated: boolean;
  stopped: boolean;
  // Faux quand le verrou PostgreSQL est le seul indice : aucun moteur Docker joignable ne
  // connaît les conteneurs du projet, et un verrou survit à un conteneur tué.
  engine_confirmed: boolean;
};

export type MigrationSnapshot = {
  available: boolean;
  source: string;
  projects: MigrationCandidate[];
  dismissed: boolean;
};

export type BootstrapSnapshot = {
  overview: Overview;
  system_status: SystemStatus;
  settings: ManagerSettings;
  jobs: Job[];
};

// Dépendances d'une base : modules installés sans code, et modules qu'Odoo n'en chargera pas.
export type MissingModule = {
  name: string;
  state: string;
  reason: "code absent" | "non installable" | string;
  required_by: string[];
  excluded: boolean;
};

export type NotLoadedModule = { name: string; blocked_by: string[]; root_causes: string[] };

export type DependencyReport = {
  project: string;
  db: string;
  ok: boolean;
  missing: MissingModule[];
  not_loaded: NotLoadedModule[];
};

/** Action de menu d'une base, en attente de confirmation. */
export type PendingDatabaseAction = { db: string; action: DatabaseMenuAction };

export type DatabaseMenuAction =
  | "regenerate_assets"
  | "reset_translations"
  | "neutralize"
  | "admin_password"
  | "test_user"
  | "fix_expiration"
  | "psql"
  | "dependencies"
  | "duplicate"
  | "drop";

export type ManagerSettings = {
  version: number;
  workspace: string;
  execution_mode: "native" | "wsl" | string;
  wsl_distribution: string;
  docker_executable: string;
  traefik_directory: string;
  /** Autres adresses d'où l'interface ouverte dans un navigateur peut lancer des actions (ex. http://rika.localhost). */
  allowed_origins: string[];
  /** Lecture seule : adresses que le service accepte en ce moment. */
  active_browser_origins?: string[];
  docker_poll_interval: number;
  api_port: number;
  api_port_actual?: number;
  sticky_header: boolean;
  interface_icon: InterfaceIcon;
  interface_layout: "classic" | "refined";
  fast_project_creation?: boolean;
  /** Petites décorations pendant les fêtes (Pâques, Halloween, Noël, Nouvel An). */
  seasonal_decorations: boolean;
  /** Réglages PostgreSQL de chaque projet calculés d'après la mémoire et les processeurs de Docker. */
  tune_postgres?: boolean;
  /** Projets allumés depuis plus de auto_stop_hours heures arrêtés d'eux-mêmes. */
  auto_stop_projects?: boolean;
  auto_stop_hours?: 4 | 8 | 12;
  onboarding_completed: boolean;
  /** Ancien dossier de projets Windows choisi à la main ; vide : détection automatique. */
  legacy_workspace: string;
  migration_banner_dismissed: boolean;
  beta_interface_banner_dismissed: boolean;
  config_file?: string;
  platform?: string;
  workspace_exists?: boolean;
};

export type ProjectCreationPrerequisites = {
  workspace: string;
  workspace_exists: boolean;
  workspace_ready: boolean;
  git_available: boolean;
  git_version: string;
  git_install_supported: boolean;
  git_install_message: string;
  ssh_key_present: boolean;
  ssh_keys: string[];
  ssh_keygen_available: boolean;
  tool_environment?: string;
  gitlab_ssh_keys_url: string;
  github_ssh_keys_url: string;
  supported_versions: string[];
};

export type SshPublicKey = {
  name: string;
  public_key: string;
};

// Dernière analyse de l'espace disque : projets, corbeille, dossiers du gestionnaire et Docker.
export type DiskUsageReport = {
  scanned_at: number;
  workspace: string;
  icloud_synced?: boolean;
  projects: { name: string; bytes: number; databases_bytes: number; filestore_bytes: number; code_bytes: number }[];
  // `apparent_bytes` compte aussi les fichiers qu'iCloud ne garde plus sur ce disque.
  trash: { name: string; project: string; deleted_at: string; bytes: number; apparent_bytes?: number }[];
  folders: { key: string; name: string; label: string; bytes: number }[];
  docker: {
    available: boolean;
    images_bytes: number;
    unused_images: { id: string; reference: string; bytes: number; created: string }[];
    build_cache_bytes: number;
  };
};

export type Job = {
  id: number;
  title: string;
  project?: string | null;
  status: "queued" | "running" | "cancelling" | "cancelled" | "done" | "error" | string;
  // Arrêt : possible maintenant, ce qu'il fera, étape irréversible qui le bloque, étape qu'il attend.
  cancellable?: boolean;
  cancel_hint?: string;
  cancel_blocked_step?: string;
  cancel_pending_step?: string;
  waiting_for?: string;
  started_at: string;
  finished_at?: string | null;
  error_message?: string;
  lines: string[];
  output?: string;
  // Présents sur le job détaillé : output_from > 0 signifie que `output` n'est que la suite.
  output_from?: number;
  output_total?: number;
  last_line?: string;
  // Avancement global de l'action en cours : une seule barre, de 0 à 100, qui ne recule pas.
  progress?: {
    label: string;
    percent: number;
  } | null;
  result?: {
    kind?: string;
    scope?: string;
    mode?: string;
    database?: string;
    neutralization?: "disabled" | "partial" | "verified" | "failed" | "unknown";
    restart?: "failed";
    modules?: string[];
    // kind « install_without » : modules retirés de l'installation relançable.
    skipped?: string[];
  };
};

export type RestoreDatabasePayload = {
  project: string;
  db: string;
  copy: boolean;
  neutralize: boolean;
  file: File;
};

/** Sauvegarde d'un client Sudokeys, désignée par un identifiant : le stockage reste côté backend. */
export type RemoteBackup = {
  id: string;
  project: string;
  branch: string;
  database: string;
  filename: string;
  size: number;
  last_modified: string;
};

export type RemoteBackupsState = {
  connected: boolean;
  login: string;
  backups: RemoteBackup[];
  /** Fichiers du stockage dont le nom ne suit pas le nommage des sauvegardes. */
  ignored: number;
  listed_at: string | null;
};

export type RestoreRemoteBackupPayload = {
  project: string;
  db: string;
  neutralize: boolean;
  backup: string;
};

/** odoo : code standard d'Odoo (Community), dans odoo/odoo du projet. */
export type ModuleOrigin = "odoo" | "enterprise" | "other";

export type ModuleInfo = {
  name: string;
  title: string;
  author?: string;
  /** Application d'Odoo (Inventaire, Ventes), par opposition à ses modules complémentaires. */
  application?: boolean;
  state: string;
  origin?: string;
  version?: string;
  installed_version?: string;
  path: string;
  source_path?: string;
  link_path?: string;
  path_kind?: string;
  removable?: boolean;
  removal_mode?: string;
  removal_note?: string;
  /** Identifiant du dépôt d'origine (voir ModuleRepository), vide hors de tout dépôt connu. */
  repository?: string;
  /** Copie importée qui remplace la version de ce dépôt, rétablissable. */
  replaced_repository?: string;
};

/** Dépôt d'où viennent des modules du projet. */
export type ModuleRepository = {
  id: string;
  name: string;
  path: string;
  /** Odoo et Odoo Enterprise, affichés après les dépôts propres au projet. */
  standard: boolean;
  /** git : clone ; sdk : téléchargé depuis la plateforme SDK (info.sdk) ; import : copie importée ; odoo : code d'Odoo sans dépôt. */
  source: "git" | "sdk" | "import" | "odoo";
  branch: string;
  tag: string;
  commit: string;
  remote: string;
  remote_label: string;
  imported_at?: string;
};

/** Bases du projet qui utilisent des modules d'un dépôt : un changement de branche les concerne. */
export type RepositoryDatabases = {
  /** PostgreSQL démarré : sans lui, les bases ne se lisent pas. */
  running: boolean;
  databases: { name: string; modules: string[] }[];
};

export type SocleApp = {
  id: string;
  label: string;
  section: string;
  modules: string[];
  missing: string[];
  installed_modules: string[];
  extra_count: number;
};

export type SocleCatalog = {
  sections: { id: string; label: string }[];
  apps: SocleApp[];
  states_available: boolean;
};

export type PlanModule = { name: string; title: string };

type PlanBlocker = { name: string; required_by: string };

export type SocleInstallPlan = {
  requested: string[];
  already_installed: string[];
  dependencies: PlanModule[];
  auto_installed: PlanModule[];
  applications: PlanModule[];
  missing: PlanBlocker[];
  uninstallable: PlanBlocker[];
  total: number;
};

export type RepositoryModule = {
  name: string;
  path: string;
  title: string;
  version: string;
  current_version: string;
  installed_version: string;
  state: string;
  /** replace : le module vient aujourd'hui d'un autre dépôt du projet, rétabli ensuite à la demande. */
  action: "add" | "update" | "replace" | "blocked";
  reason: string;
  warning: string;
  /** Dépôt dont la version est remplacée, par exemple « gazdom-addons (master) ». */
  replaces?: string;
};

/** Module retrouvé par la recherche dans les dépôts des projets, avec l'action prévue à l'import. */
export type ModuleSourcePlan = Pick<
  RepositoryModule,
  "name" | "path" | "title" | "version" | "action" | "reason" | "warning" | "replaces"
>;

export type ModuleSourceRepository = {
  url: string;
  /** Adresse courte : gitlab.sudokeys.com/OCA/edi. */
  label: string;
  branch: string;
  /** Dépôt déjà utilisé par le projet. */
  in_project: boolean;
  commit: string;
  modules: ModuleSourcePlan[];
};

/** Résultat de l'action module_sources ; seuls kind, searched et odoo_version existent pendant la recherche. */
export type ModuleSourcesResult = {
  kind: "module_sources";
  searched: string[];
  odoo_version: string;
  repositories?: ModuleSourceRepository[];
  failures?: { label: string; branch: string; error: string }[];
  missing_branch?: string[];
  scanned?: number;
};

export type RepositoryInspection =
  | { status: "idle" }
  | { status: "loading"; key: string }
  | {
      status: "ready";
      key: string;
      modules: RepositoryModule[];
      commit: string;
      odooVersion: string;
      manifestsRead: boolean;
    }
  | { status: "error"; key: string; error: string };

/** Journal affiché hors d'une action : sortie d'un import ZIP, logs bruts d'un projet. */
export type ExternalLogView = {
  title: string;
  content: string;
  project: string;
  logs?: "summary" | "full";
};

export type Toast = {
  id: number;
  kind: "success" | "error" | "info";
  message: string;
  /** Même message reçu plusieurs fois pendant qu'il est affiché : un seul toast, avec le compte. */
  count?: number;
  /** Relancé à chaque répétition : le délai d'affichage repart de zéro. */
  shownAt?: number;
  action?: ToastAction;
  /** Même clé : le nouveau toast remplace l'ancien (le lancement d'une action devient sa fin). */
  key?: string;
};

export type ToastAction = { label: string; onClick: () => void };

type DiagnosticIssue = {
  severity: "success" | "warning" | "error" | string;
  title: string;
  details?: string;
  items?: string[];
};

export type FilestoreStatus = {
  path: string;
  referenced: number;
  referenced_unique: number;
  actual: number;
  physical_total?: number;
  missing: number;
  module_update_supported?: boolean;
};

export type PendingModuleOperation = {
  name: string;
  state: string;
  code_available: boolean;
};

export type ZipInspection = {
  modules: string[];
  ignored_symlinks: number;
  odoo_version: string;
  // Modules prévus pour une autre version d'Odoo que le projet : nom -> version visée.
  incompatible: Record<string, string>;
};

export type BackendDiagnostics = {
  log_path: string;
  details: string;
};

export type ManagerErrorEntry = {
  id: number;
  timestamp: string;
  source: string;
  project?: string;
  message: string;
  details?: string;
};

export type ProjectDiagnostics = {
  project: string;
  docker_ok: boolean;
  odoo_status?: string;
  postgres_status?: string;
  issues: DiagnosticIssue[];
  databases?: Array<{
    name: string;
    filestore?: FilestoreStatus;
    pending_modules?: PendingModuleOperation[];
    pending_missing_modules?: string[];
    ignored_missing_modules?: string[];
    local_excluded_modules?: string[];
  }>;
};

/** Mémoire et processeurs de l'ordinateur et de Docker, et ce que le gestionnaire recommande. */
export type PerformanceReport = {
  environment: "macos" | "windows" | "wsl" | "linux" | "linux-desktop";
  host: { memory: number; cpus: number };
  docker: { available: boolean; memory: number; cpus: number };
  recommended: { memory: number; cpus: number; swap: number } | null;
  status: "ok" | "low" | "critical" | "unknown";
  /** macOS : le backend règle Docker Desktop. Sous Windows, c'est l'application (wslApplyResources). */
  can_apply: boolean;
  postgres: Record<string, string> | null;
  tune_postgres: boolean;
};
