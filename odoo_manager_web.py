#!/usr/bin/env python3
import collections
import errno
import hmac
import http.client
import json
import ntpath
import os
import posixpath
import queue
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath

# Le python3 d'Xcode (3.9) échouerait plus loin sur une erreur d'import peu parlante.
if sys.version_info < (3, 12):  # noqa: UP036
    raise SystemExit(f"Python 3.12 ou plus récent requis, trouvé {sys.version.split()[0]} ({sys.executable}).")

from odoo_manager_runtime import initialize_runtime_streams

RUNTIME_LOG_PATH, _RUNTIME_STREAMS = initialize_runtime_streams()

from odoo_manager_core import (
    ProjectCreator,
    ProjectService,
    SettingsStore,
    data_conflicts,
    database_restore,
    docker_status,
    git_checkouts,
    iot_box,
    job_progress,
    job_queue,
    mailpit,
    mobile_access,
    performance,
    remote_backups,
    start_docker,
    ticket_annexes,
)
from odoo_manager_core import jobs as job_control
from odoo_manager_core.archives import (
    SAFE_IMPORT_NAME_RE,
    safe_extract_zip,
    safe_import_name,
    save_multipart_upload,
    save_request_body_to_file,
    validate_odoo_backup_archive,
)
from odoo_manager_core.command_output import (
    MISSING_CODE_ERROR_RE,
    external_dependency_failure_hint,
    extract_odoo_page_error,
    missing_postgres_extension,
    missing_python_import,
    python_version_requirement,
    python_package_for_import,
    report_expression_duplicate_module,
)
from odoo_manager_core.config import normalize_browser_origin
from odoo_manager_core.database_retention import (
    RetentionStore,
    expired_databases,
    expired_trash_entries,
    needs_inventory,
    retention_summary,
)
from odoo_manager_core.disk_usage import (
    compose_image_references,
    parse_docker_size,
    parse_du_output,
    trash_entry,
    unused_images,
)
from odoo_manager_core.docker_api import EngineUnavailable, uses_docker_desktop_on_linux
from odoo_manager_core.docker_events import DockerEventWatcher, docker_events_arguments
from odoo_manager_core.events import EVENT_SUBSCRIBERS, EVENT_SUBSCRIBERS_LOCK, publish_event
from odoo_manager_core.http_routes import Route, Router, RouteRequest
from odoo_manager_core.job_queue import (
    JOB_UNFINISHED_STATUSES,
    JOBS,
    JOBS_LOCK,
    Job,
    cancel_job,
    clear_jobs_history,
    delete_job_history,
    job_creation_payload,
    jobs_event_loop,
    jobs_snapshot,
    load_job_history,
    unfinished_job,
)
from odoo_manager_core.manifests import (
    MANIFEST_FILENAMES,
    MANIFEST_RECORD_MARKER,
    manifest_series_mismatch,
    manifest_version_key,
    module_graph_from_paths,
    module_graph_from_records,
    module_install_plan,
    read_manifest_dict,
    read_repository_manifest,
)
from odoo_manager_core.migration import (
    CONTAINER_ABSENT,
    compare_projects,
    container_state_of,
    copy_project,
    copy_project_privileged,
    is_project_directory,
    legacy_engine_states,
    list_tree,
    measure_project,
    migration_candidates,
    privileged_prefix,
    project_status,
)
from odoo_manager_core.module_dependencies import dependency_report
from odoo_manager_core.odoo_log_display import OdooLogDisplay, compact_odoo_log_text
from odoo_manager_core.parent_watch import watch_parent
from odoo_manager_core.platform import (
    command_uses_wsl,
    executable_available,
    executable_search_path,
    find_wsl_executable_distribution,
    hidden_process_kwargs,
    host_executable_available,
    open_terminal_command,
    platform_id,
    reset_wsl_executable_cache,
    resolve_executable,
    resolve_host_executable,
    workspace_command_prefix,
    workspace_execution_path,
    workspace_wsl_context,
    wsl_command_prefix,
    wsl_command_with_cwd,
    wsl_executable_available,
    wsl_execution_path,
    wsl_unc_path,
    wsl_windows_path,
)
from odoo_manager_core.project_creator import (
    SUPPORTED_ODOO_VERSIONS,
    abandoned_staging_entries,
    normalize_project_name,
    repository_slug,
    validate_git_ref,
    validate_gitlab_repository,
    validate_module_repository_url,
    validate_new_project_name,
    validate_odoo_version,
)
from odoo_manager_core.project_service import (
    CONTAINER_FOLDER_FORMAT,
    ODOO_CLI_FUNCTION,
    ODOO_DATA_DIR,
    POSTGRES_DATA_DIR,
    NeutralizationRestartError,
    OdooError,
    host_port_in_use,
    project_folders_from_containers,
    psql_arguments,
)
from odoo_manager_core.project_service import terminate_active_processes as terminate_project_processes
from odoo_manager_core.release_notes import RELEASE_NOTES, parse_release_notes, release_notes_payload
from odoo_manager_core.releases import (
    RELEASES_PAGE,
    RELEASES_REPOSITORY,
    release_check_error,
    release_update,
    version_key,
)
from odoo_manager_core.repositories import (
    REPOSITORY_COMMIT_RE,
    REPOSITORY_GIT_OPTIONS,
    RepositoryBranchMissing,
    remote_branch_commit,
    remote_branches,
    repository_clone_error,
    repository_search_sources,
    repository_tree_modules,
    sparse_checkout_pattern,
)
from odoo_manager_core.ssh_hosts import ensure_pinned_host_keys
from odoo_manager_core.system import (
    active_engine_client,
    docker_command,
    reset_docker_backend_cache,
)
from odoo_manager_core.traefik import TRAEFIK_NETWORK, url_with_port
from odoo_manager_core.version import APP_VERSION
from odoo_manager_core.windows_links import (
    MIGRATION_JOURNAL_NAME,
    contains_wsl_symlink,
    convert_wsl_symlinks,
    is_wsl_symlink,
    native_symlinks_supported,
    wsl_symlinks,
)

# Contrat public de l'API locale, publié par /api/version et /api/capabilities.
#
# Un intégrateur lit ces listes au lieu de deviner ce que le Manager sait faire. API_VERSION
# change dès qu'une route ou une action disparaît ou change de forme ; un ajout ne la change
# pas. `{project}` est un nom de projet, `{job}` un identifiant de tâche.
API_VERSION = 1

API_ENDPOINTS = {
    "GET": (
        "/api/version",
        "/api/capabilities",
        "/api/health",
        "/api/bootstrap",
        "/api/overview",
        "/api/app-update",
        "/api/app-update/notes",
        "/api/disk-usage",
        "/api/performance",
        "/api/settings",
        "/api/remote-backups",
        "/api/errors",
        "/api/jobs",
        "/api/stream",
        "/api/system/status",
        "/api/system/project-creation-prerequisites",
        "/api/system/migration",
        "/api/system/resources",
        "/api/system/ssh-keys",
        "/api/projects/{project}/modules",
        "/api/projects/{project}/addon-links",
        "/api/projects/{project}/languages",
        "/api/projects/{project}/dependencies",
        "/api/projects/{project}/socle",
        "/api/projects/{project}/socle/plan",
        "/api/projects/{project}/databases",
        "/api/projects/{project}/database-versions",
        "/api/projects/{project}/logs",
        "/api/projects/{project}/logs/stream",
        "/api/projects/{project}/diagnostics",
        "/api/projects/{project}/odoo-server",
    ),
    "POST": (
        "/api/jobs",
        "/api/jobs/{job}/cancel",
        "/api/settings",
        "/api/remote-backups",
        "/api/errors/report",
        "/api/system/shutdown",
        "/api/system/docker/start",
        "/api/system/ssh-key/generate",
        "/api/projects/{project}/postgresql/open",
        "/api/projects/{project}/database-restore",
        "/api/projects/{project}/database-retention",
        "/api/projects/{project}/repository/inspect",
        "/api/projects/{project}/repository/branches",
        "/api/projects/{project}/repository/updates",
        "/api/projects/{project}/ticket-branches",
        "/api/projects/{project}/repository/databases",
        "/api/projects/{project}/module-zip/inspect",
        "/api/projects/{project}/module-zip",
    ),
    "DELETE": (
        "/api/errors",
        "/api/remote-backups",
        "/api/jobs",
        "/api/jobs/{job}",
        "/api/projects/{project}/jobs",
    ),
}

# Actions acceptées par POST /api/jobs. tests/test_web_runtime.py compare cette liste au
# code de répartition : une action ajoutée sans être publiée fait échouer les tests.
API_ACTIONS = (
    "container_command",
    "cleanup_staging",
    "convert_wsl_addon_links",
    "create_database",
    "create_project",
    "delete_module_code",
    "delete_project",
    "prune_docker_build_cache",
    "purge_deleted_projects",
    "purge_manager_folder",
    "uninstall",
    "remove_docker_images",
    "restore_deleted_project",
    "scan_disk_usage",
    "create_test_user",
    "create_ticket_annex",
    "drop_database",
    "drop_retention_database",
    "duplicate_database",
    "fix_expired_database",
    "ignore_missing_modules_locally",
    "install_git",
    "install_module",
    "install_socle",
    "install_traefik",
    "link_iotbox",
    "link_modules",
    "migrate_project",
    "module_sources",
    "neutralize_database",
    "regenerate_assets",
    "repair_enterprise_links",
    "repository_modules",
    "reset_admin_password",
    "restore_module_source",
    "reset_all_translations",
    "reset_module_translations",
    "restore_module_update_exclusions",
    "restore_remote_backup",
    "apply_docker_resources",
    "start_iotbox",
    "start_mailpit",
    "start_mobile_access",
    "start_offline_test",
    "start_project",
    "ticket_annex",
    "stop_iotbox",
    "stop_mailpit",
    "stop_mobile_access",
    "stop_offline_test",
    "stop_project",
    "set_offline",
    "set_online",
    "set_pip_requirements",
    "set_python_version",
    "switch_repository_branch",
    "uninstall_module",
    "update_all",
    "update_all_modules",
    "update_imported_modules",
    "update_local_modules",
    "update_module",
    "update_project",
)


ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)).resolve()
workspace_candidates = (
    Path.home() / "Documents" / "Developer" / "Odoo-projects",
    Path.home() / "Documents" / "Odoo-projects",
    Path.home() / "Odoo-projects",
)
DEFAULT_WORKSPACE_FALLBACK = next(
    (path for path in workspace_candidates if path.is_dir()),
    workspace_candidates[-1] if getattr(sys, "frozen", False) else ROOT,
)
DEFAULT_WORKSPACE = Path(os.environ.get("ODOO_WORKSPACE", DEFAULT_WORKSPACE_FALLBACK)).resolve()
SETTINGS_STORE = SettingsStore(DEFAULT_WORKSPACE)
SETTINGS = SETTINGS_STORE.load()
WORKSPACE = Path(SETTINGS.workspace).resolve()
LOCAL_MODULE_OVERRIDES = SETTINGS_STORE.path.with_name("local_module_overrides.json")
# Arrivée et échéance de chaque base : voir odoo_manager_core/database_retention.py.
DATABASE_RETENTION = RetentionStore(SETTINGS_STORE.path.with_name("database_retention.json"))
DELETED_PROJECTS = WORKSPACE / ".odoo_manager_deleted"
DELETED_MODULES = WORKSPACE / ".odoo_manager_deleted_modules"
HOST = os.environ.get("ODOO_GUI_HOST", "127.0.0.1")
# Jeton tiré par l'application à chaque lancement. Retiré de l'environnement dès sa lecture :
# git, docker et les scripts lancés par le backend n'en héritent pas. Vide quand le backend
# tourne seul : le démarrage est refusé si aucun jeton n'a été fourni.
API_TOKEN = os.environ.pop("ODOO_MANAGER_API_TOKEN", "")
API_TOKEN_HEADER = "X-SDK-Manager-Token"
PORT = int(os.environ.get("ODOO_GUI_PORT", str(SETTINGS.api_port)))
TRAEFIK_REPO = "ssh://git@gitlab.sudokeys.com:10022/devops/docker-local-tools.git"

SAFE_PROJECT_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_MODULE_RE = re.compile(r"^[A-Za-z0-9_,.-]+$")


def safe_path_is_dir(path):
    """Return False when the host cannot currently inspect a directory.

    Windows UNC paths backed by WSL can raise ``WinError 1`` while the
    distribution is stopped or reconnecting. Filesystem availability is a
    runtime state, so UI snapshots must not fail entirely in that situation.
    """
    try:
        return Path(path).is_dir()
    except OSError:
        return False


def safe_path_exists(path):
    """Return False when a path is absent or temporarily inaccessible."""
    try:
        return Path(path).exists()
    except OSError:
        return False


MAX_DB_NAME_BYTES = 63
MAX_JSON_BODY_BYTES = 1024 * 1024
MAX_DATABASE_BACKUP_BYTES = int(os.environ.get("ODOO_MANAGER_MAX_BACKUP_BYTES", 100 * 1024 * 1024 * 1024))

# Catalogue aligné sur https://www.odoo.com/fr_FR/page/all-apps : ordre et
# catégories de la page. Les modules absents d'une version sont signalés par l'UI.
SOCLE_SECTIONS = (
    ("website", "Site internet"),
    ("sales", "Ventes"),
    ("finance", "Finance"),
    ("inventory-manufacturing", "Inventaire & Fabrication"),
    ("human-resources", "Ressources humaines"),
    ("marketing", "Marketing"),
    ("services", "Services"),
    ("productivity", "Productivité"),
    ("customization", "Personnalisation"),
)

SOCLE_APPS = (
    ("website", "Site Web", "website", ("website",)),
    ("ecommerce", "eCommerce", "website", ("website_sale",)),
    ("blog", "Blog", "website", ("website_blog",)),
    ("forum", "Forum", "website", ("website_forum",)),
    ("elearning", "eLearning", "website", ("website_slides",)),
    ("live_chat", "Live Chat", "website", ("im_livechat",)),
    ("crm", "CRM", "sales", ("crm",)),
    ("sales", "Ventes", "sales", ("sale_management",)),
    ("point_of_sale", "Point de Vente", "sales", ("point_of_sale",)),
    ("subscriptions", "Abonnements", "sales", ("sale_subscription",)),
    ("rental", "Location", "sales", ("sale_renting",)),
    ("accounting_fr", "Comptabilité (configurée pour la France)", "finance", ("account_accountant", "l10n_fr")),
    ("invoicing_fr", "Facturation (configurée pour la France)", "finance", ("account", "l10n_fr")),
    ("invoicing", "Facturation", "finance", ("account",)),
    ("expenses", "Notes de frais", "finance", ("hr_expense",)),
    ("documents", "Documents", "finance", ("documents",)),
    ("spreadsheet", "Feuilles de calcul", "finance", ("documents_spreadsheet",)),
    ("sign", "Signature", "finance", ("sign",)),
    ("esg", "ESG", "finance", ("esg",)),
    ("inventory", "Inventaire", "inventory-manufacturing", ("stock",)),
    ("manufacturing", "Fabrication", "inventory-manufacturing", ("mrp",)),
    ("plm", "PLM", "inventory-manufacturing", ("mrp_plm",)),
    ("purchase", "Achats", "inventory-manufacturing", ("purchase",)),
    ("maintenance", "Maintenance", "inventory-manufacturing", ("maintenance",)),
    ("quality", "Qualité", "inventory-manufacturing", ("quality_control",)),
    ("employees", "Employés", "human-resources", ("hr",)),
    ("recruitment", "Recrutement", "human-resources", ("hr_recruitment",)),
    ("time_off", "Congés", "human-resources", ("hr_holidays",)),
    ("appraisals", "Évaluations", "human-resources", ("hr_appraisal",)),
    ("referrals", "Recommandation", "human-resources", ("hr_referral",)),
    ("fleet", "Parc automobile", "human-resources", ("fleet",)),
    ("marketing_automation", "Automatisation Marketing", "marketing", ("marketing_automation",)),
    ("email_marketing", "E-mail Marketing", "marketing", ("mass_mailing",)),
    ("sms_marketing", "Marketing par SMS", "marketing", ("mass_mailing_sms",)),
    ("social_marketing", "Social Marketing", "marketing", ("social",)),
    ("events", "Événements", "marketing", ("event",)),
    ("surveys", "Sondage", "marketing", ("survey",)),
    ("project", "Projet", "services", ("project",)),
    ("timesheets", "Feuilles de temps", "services", ("hr_timesheet",)),
    ("field_service", "Services sur site", "services", ("industry_fsm",)),
    ("helpdesk", "Assistance", "services", ("helpdesk",)),
    ("planning", "Planification", "services", ("planning",)),
    ("appointments", "Rendez-vous", "services", ("appointment",)),
    ("discuss", "Discussion", "productivity", ("mail",)),
    ("approvals", "Validations", "productivity", ("approvals",)),
    ("iot", "Internet des Objets", "productivity", ("iot",)),
    ("voip", "VoIP", "productivity", ("voip",)),
    ("knowledge", "Connaissances", "productivity", ("knowledge",)),
    ("ai", "IA", "productivity", ("ai_app",)),
    ("studio", "Studio", "customization", ("web_studio",)),
)

SOCLE_PRESETS = {app_id: (label, modules) for app_id, label, _section, modules in SOCLE_APPS}

MODULE_GRAPH_CACHE = {}
MODULE_GRAPH_TTL_SECONDS = 45

ACTIVE_PROCESSES = set()
ACTIVE_PROCESSES_LOCK = threading.Lock()

EVENT_WATCH_INTERVAL_SECONDS = 2
# Flux `docker events` branché : chaque changement de conteneur réveille la boucle, la
# relecture complète ne sert plus que de filet, au rythme de l'intervalle Docker des réglages.
EVENT_WATCH_IDLE_SECONDS = 15
EVENT_WAKE = threading.Event()
# Rafale d'événements d'un `docker compose up` : une seule relecture pour l'ensemble.
EVENT_DEBOUNCE_SECONDS = 0.3
# La liste des bases coûte un `docker exec psql` par projet démarré : inutile toutes les 2 s.
EVENT_DATABASES_MAX_AGE_SECONDS = 30
OVERVIEW_DATABASES_CACHE = {}
OVERVIEW_DATABASES_CACHE_LOCK = threading.Lock()
# Le serveur Odoo est lancé par `docker exec` : il ne revient pas quand son conteneur redémarre hors
# du gestionnaire, et sa disparition ne produit aucun événement Docker. Un `docker exec` par projet
# démarré le vérifie, au plus toutes les 15 s dans la boucle.
EVENT_ODOO_SERVERS_MAX_AGE_SECONDS = 15
OVERVIEW_ODOO_SERVERS_CACHE = {}
OVERVIEW_ODOO_SERVERS_CACHE_LOCK = threading.Lock()
# Sondes `docker exec` simultanées (overview, diagnostic) ; au-delà elles attendent leur tour.
DOCKER_PROBE_WORKERS = 8
EVENT_DOCKER_REFRESH = threading.Event()
_EVENT_WATCH_THREAD_STARTED = False
_EVENT_WATCH_THREAD_LOCK = threading.Lock()
LOCAL_MODULE_OVERRIDES_LOCK = threading.Lock()
ERROR_LOG_LOCK = threading.Lock()
ERROR_LOG_PATH = SETTINGS_STORE.path.with_name("errors.jsonl")
MAX_ERROR_LOG_BYTES = 2 * 1024 * 1024
MAX_ERROR_ENTRIES_RETURNED = 250


def sanitize_error_text(value, limit=4000):
    text = str(value or "").strip()
    text = re.sub(r"(https?://[^:/\s]+:)[^@/\s]+@", r"\1***@", text, flags=re.IGNORECASE)
    text = re.sub(
        r"(?i)(password|passwd|token|secret|authorization)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2***",
        text,
    )
    return text[:limit]


def record_manager_error(source, message, *, details="", project=""):
    entry = {
        "id": time.time_ns(),
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": sanitize_error_text(source, 160) or "manager",
        "project": sanitize_error_text(project, 120),
        "message": sanitize_error_text(message, 1200) or "Erreur sans message.",
        "details": sanitize_error_text(details, 4000),
    }
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    try:
        with ERROR_LOG_LOCK:
            ERROR_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            if ERROR_LOG_PATH.exists() and ERROR_LOG_PATH.stat().st_size >= MAX_ERROR_LOG_BYTES:
                previous = ERROR_LOG_PATH.with_name("errors.previous.jsonl")
                previous.unlink(missing_ok=True)
                ERROR_LOG_PATH.replace(previous)
            with ERROR_LOG_PATH.open("a", encoding="utf-8") as handle:
                handle.write(line)
    except OSError:
        traceback.print_exc()
    return entry


def manager_errors_snapshot():
    entries = []
    with ERROR_LOG_LOCK:
        lines = []
        for path in (ERROR_LOG_PATH.with_name("errors.previous.jsonl"), ERROR_LOG_PATH):
            try:
                lines.extend(path.read_text(encoding="utf-8", errors="replace").splitlines())
            except OSError:
                continue
    for line in lines[-MAX_ERROR_ENTRIES_RETURNED:]:
        try:
            entry = json.loads(line)
        except (TypeError, ValueError):
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    entries.reverse()
    return {"entries": entries, "path": str(ERROR_LOG_PATH)}


def clear_manager_errors():
    with ERROR_LOG_LOCK:
        ERROR_LOG_PATH.unlink(missing_ok=True)
        ERROR_LOG_PATH.with_name("errors.previous.jsonl").unlink(missing_ok=True)


def truthy(value):
    return str(value or "").strip().lower() in {"1", "true", "yes", "on", "oui"}


def path_is_relative_to(path, parent):
    """Comparaison lexicale, comme PurePath.relative_to, sans en recopier les segments.

    relative_to reconstruit chaque parent en Python : 55 % du temps de la liste
    des modules (4 000 appels pour un projet Enterprise).
    """
    flavour = ntpath if isinstance(path, PureWindowsPath) else posixpath
    path_text = flavour.normcase(str(path))
    parent_text = flavour.normcase(str(parent))
    if path_text == parent_text:
        return True
    return path_text.startswith(parent_text.rstrip(flavour.sep) + flavour.sep)


def project_imports_root(project):
    return WORKSPACE / project / "odoo" / "addons-store" / ".odoo_manager_imports"


def project_staging_imports_root(project):
    return WORKSPACE / ".odoo_manager_imports" / project


def database_restore_staging_root(project):
    return WORKSPACE / ".odoo_manager_imports" / "database-restores" / project


def module_import_roots(project):
    roots = (project_imports_root(project), project_staging_imports_root(project))
    if active_workspace_wsl_context():
        return roots
    return tuple(root.resolve() for root in roots)


def project_odoo_root(project):
    return WORKSPACE / project / "odoo"


def project_addons_link_parent(project):
    return project_odoo_root(project) / "addons"


def project_addons_storage_parent(project):
    return project_odoo_root(project) / "addons-store"


def project_legacy_addons_storage_parent(project):
    return project_odoo_root(project) / "odoo" / "addons"


def path_is_direct_child_of(path, parent):
    return path.resolve(strict=False).parent == parent.resolve(strict=False)


def unique_child(parent, name):
    candidate = parent / f"{time.strftime('%Y%m%d_%H%M%S')}_{name}"
    suffix = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = parent / f"{time.strftime('%Y%m%d_%H%M%S')}_{name}_{suffix}"
        suffix += 1
    return candidate


def command_env():
    env = os.environ.copy()
    env["PATH"] = executable_search_path()
    env["PYTHONUNBUFFERED"] = "1"
    env["ODOO_WORKSPACE"] = str(WORKSPACE)
    if SETTINGS.traefik_directory:
        env["TRAEFIK_DIR"] = str(Path(SETTINGS.traefik_directory).expanduser())
    env["ODOO_MANAGER_EXECUTION_MODE"] = SETTINGS.execution_mode
    env["ODOO_MANAGER_DOCKER"] = SETTINGS.docker_executable
    env["ODOO_MANAGER_BRAINKEYS"] = SETTINGS.brainkeys_executable
    if SETTINGS.wsl_distribution:
        env["ODOO_MANAGER_WSL_DISTRIBUTION"] = SETTINGS.wsl_distribution
    return env


def active_workspace_wsl_context():
    if platform_id() != "windows":
        return None
    return workspace_wsl_context(SETTINGS, WORKSPACE)


def workspace_tool_prefix():
    return workspace_command_prefix(SETTINGS, WORKSPACE)


def workspace_tool_cwd():
    return Path.home() if active_workspace_wsl_context() else WORKSPACE


def apply_settings(settings):
    global SETTINGS, WORKSPACE, DELETED_PROJECTS, DELETED_MODULES
    SETTINGS = settings
    WORKSPACE = Path(settings.workspace).resolve()
    DELETED_PROJECTS = WORKSPACE / ".odoo_manager_deleted"
    DELETED_MODULES = WORKSPACE / ".odoo_manager_deleted_modules"
    with MODULE_CACHE_LOCK:
        MODULE_CACHE.clear()
        WSL_MODULE_METADATA.clear()
    reset_docker_backend_cache()
    # Moteur, exécutable ou distribution ont pu changer : l'écoute suit les nouveaux réglages.
    DOCKER_EVENTS.restart()


def settings_snapshot():
    payload = SETTINGS.to_dict()
    payload.update(
        {
            "config_file": str(SETTINGS_STORE.path),
            "workspace_exists": safe_path_is_dir(WORKSPACE),
            "platform": platform_id(),
            "api_port_actual": PORT,
            # Adresses acceptées par ce backend : l'interface prévient si la page ouverte n'en fait pas partie.
            "active_browser_origins": sorted(allowed_browser_origins()),
        }
    )
    return payload


# L'interface de développement (next dev, port 3000) n'existe pas dans l'application livrée :
# le backend empaqueté refuse cette origine, qu'un autre serveur local pourrait occuper.
DEV_BROWSER_ORIGINS = frozenset({"http://127.0.0.1:3000", "http://localhost:3000"})
BROWSER_ORIGINS = frozenset({"app://sdk"})
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def allowed_browser_origins():
    origins = BROWSER_ORIGINS | {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
    if getattr(sys, "frozen", False):
        return origins
    # Interface ouverte dans un navigateur par une autre adresse, par exemple une route Traefik
    # (http://rika.localhost) : ces adresses se règlent dans Paramètres › Avancé.
    return origins | DEV_BROWSER_ORIGINS | frozenset(SETTINGS.allowed_origins)


def request_hostname(host_header):
    host = str(host_header or "").strip().lower()
    if host.startswith("["):
        return host[1 : host.index("]")] if "]" in host else ""
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def untrusted_request_reason(headers):
    """Protège l'API locale, sans authentification, des pages web du navigateur.

    Un Host hors loopback trahit un DNS rebinding. Un Origin étranger trahit une
    requête CSRF : les requêtes « simples » (text/plain, multipart) partent sans
    preflight et la CORS n'empêche que la lecture de la réponse, pas l'action.
    Les clients locaux sans navigateur (Electron main, scripts) n'envoient pas d'Origin.
    """
    if request_hostname(headers.get("Host")) not in LOOPBACK_HOSTNAMES:
        return "Hôte non autorisé."
    origin = headers.get("Origin")
    if origin is not None and origin not in allowed_browser_origins():
        return "Origine non autorisée."
    return ""


# Interface ouverte dans un navigateur (odoo_next_gui.sh) : un flux EventSource ne sait pas
# envoyer d'en-tête, la page passe alors son jeton dans l'adresse. Jamais le proxy de `next dev`,
# qui le donnerait à tout ce qui joint son port. Le backend livré dans l'application ignore ce paramètre.
DEV_TOKEN_QUERY_PARAMETER = "sdk_token"


def dev_query_token(path):
    if getattr(sys, "frozen", False):
        return ""
    values = urllib.parse.parse_qs(urllib.parse.urlparse(path or "").query).get(DEV_TOKEN_QUERY_PARAMETER)
    return values[0] if values else ""


def api_token_error(headers, token=None, query_token=""):
    """Refuse une requête sans le jeton de l'application.

    Host et Origin arrêtent les pages web, pas un autre processus du poste : un module Odoo
    exécuté dans un conteneur joint la boucle locale de l'hôte et peut forger ces en-têtes.
    """
    expected = API_TOKEN if token is None else token
    if not expected:
        return "Jeton de l'API locale non configuré."
    provided = headers.get(API_TOKEN_HEADER) or ""
    authorization = headers.get("Authorization") or ""
    if not provided and authorization[:7].lower() == "bearer ":
        provided = authorization[7:].strip()
    provided = provided or query_token
    if hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8")):
        return ""
    return "Jeton de l'API locale manquant ou invalide."


def add_cors_headers(handler):
    origin = handler.headers.get("Origin", "")
    if origin in allowed_browser_origins():
        handler.send_header("Access-Control-Allow-Origin", origin)
        handler.send_header("Vary", "Origin")


def json_response(handler, payload, status=200):
    # Lecture d'un projet tout juste supprimé : attendue, l'interface se met à jour seule.
    expected_gone = isinstance(payload, dict) and payload.get("code") == PROJECT_NOT_FOUND_CODE
    if status >= 400 and isinstance(payload, dict) and payload.get("error") and not expected_gone:
        record_manager_error(
            f"API {getattr(handler, 'command', '')} {getattr(handler, 'path', '')}",
            payload["error"],
            details=f"HTTP {status}",
        )
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(body)))
        add_cors_headers(handler)
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return None


def empty_response(handler, status=204):
    try:
        handler.send_response(status)
        handler.send_header("Content-Length", "0")
        add_cors_headers(handler)
        handler.end_headers()
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return None


def html_response(handler, body, status=200):
    data = body.encode("utf-8")
    try:
        handler.send_response(status)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        add_cors_headers(handler)
        handler.end_headers()
        handler.wfile.write(data)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        return None


def run_capture(args, cwd=None, timeout=12, stdout_only=False):
    """(code, sortie et erreurs mêlées) ; `stdout_only` : une réussite ne rend que la sortie standard."""
    requested_cwd = Path(cwd) if cwd is not None else None
    command_cwd = requested_cwd
    if command_cwd is None:
        command_cwd = next(
            (
                candidate
                for candidate in (WORKSPACE, WORKSPACE.parent, Path.home(), ROOT)
                if safe_path_is_dir(candidate)
            ),
            Path.cwd(),
        )
    command = [str(argument) for argument in args]
    if platform_id() == "windows" and command_uses_wsl(command):
        try:
            command = wsl_command_with_cwd(command, command_cwd, SETTINGS, WORKSPACE)
        except RuntimeError as exc:
            return 2, str(exc)
        command_cwd = Path.home()
    elif requested_cwd is not None and not safe_path_is_dir(requested_cwd):
        return 2, f"Dossier de travail introuvable: {requested_cwd}"
    try:
        result = job_control.run_process(
            command,
            timeout,
            cwd=str(command_cwd),
            env=command_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if stdout_only else subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **hidden_process_kwargs(),
        )
        if stdout_only and result.returncode != 0:
            return result.returncode, "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
        return result.returncode, result.stdout.strip()
    except OSError as exc:
        return 127, str(exc)
    except subprocess.TimeoutExpired as exc:
        return 124, (exc.stdout or "").strip()


def docker_available():
    status = docker_status(SETTINGS)
    return status["running"], status["message"]


def default_traefik_directory():
    return Path.home() / "docker-local-tools" / "traefik"


def traefik_directory_label():
    if SETTINGS.traefik_directory:
        return str(Path(SETTINGS.traefik_directory).expanduser())
    return str(default_traefik_directory())


def local_traefik_directory():
    if SETTINGS.traefik_directory:
        return Path(SETTINGS.traefik_directory).expanduser()
    return default_traefik_directory()


def project_service():
    return ProjectService(SETTINGS, WORKSPACE, traefik_dir=local_traefik_directory())


def traefik_compose_probe():
    directory = local_traefik_directory()
    if not directory or not directory.exists():
        return False, False, False
    has_compose = any(
        (directory / name).exists()
        for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
    )
    return has_compose, True, has_compose


TRAEFIK_DETECTION_MAX_AGE_SECONDS = 10
TRAEFIK_DETECTION_LOCK = threading.Lock()
TRAEFIK_DETECTION = {"key": None, "checked_at": 0.0, "value": None}


def invalidate_traefik_detection():
    with TRAEFIK_DETECTION_LOCK:
        TRAEFIK_DETECTION["checked_at"] = 0.0


def detected_traefik(docker_running=True):
    """Instance Traefik qui sert les projets et son port HTTP, mémorisés quelques secondes.

    L'aperçu est rafraîchi en continu : sans cache, chaque URL de projet relancerait `docker ps`.
    Docker arrêté, seul le compose de Traefik indique le port qui sera publié.
    """
    service = project_service()
    if not docker_running:
        return {"instance": None, "managed": False, "http_port": service.traefik_http_port_from_config()}
    key = (tuple(docker_command(SETTINGS)), str(service.traefik_dir or ""))
    with TRAEFIK_DETECTION_LOCK:
        fresh = time.monotonic() - TRAEFIK_DETECTION["checked_at"] < TRAEFIK_DETECTION_MAX_AGE_SECONDS
        if TRAEFIK_DETECTION["key"] == key and fresh:
            return TRAEFIK_DETECTION["value"]
    instance = service.traefik_instance(refresh=True)
    value = {
        "instance": instance,
        "managed": bool(instance and service.is_managed_traefik(instance)),
        "http_port": service.traefik_http_port(),
    }
    with TRAEFIK_DETECTION_LOCK:
        TRAEFIK_DETECTION.update(key=key, checked_at=time.monotonic(), value=value)
    return value


def running_in_wsl():
    if os.path.exists("/proc/sys/fs/binfmt_misc/WSLInterop"):
        return True
    return hasattr(os, "uname") and "microsoft" in os.uname().release.lower()


def local_port_listening(port, tables=("/proc/net/tcp", "/proc/net/tcp6")):
    """Vrai si un processus écoute déjà sur ce port TCP, lu sans droits dans /proc.

    Sous WSL, toutes les distributions partagent le réseau de la VM : le Traefik de Docker
    Desktop y occupe le port 80 et empêche celui de l'environnement Linux de démarrer.
    """
    wanted = f":{port:04X}"
    for table in tables:
        try:
            with open(table, encoding="ascii") as handle:
                next(handle, None)
                for line in handle:
                    fields = line.split()
                    # Colonne 4 : état, 0A = LISTEN.
                    if len(fields) > 3 and fields[1].endswith(wanted) and fields[3] == "0A":
                        return True
        except OSError:
            continue
    return False


def traefik_status(docker=None):
    docker = docker or docker_status(SETTINGS)
    has_compose, exists, valid = traefik_compose_probe()
    detection = detected_traefik(docker["running"])
    instance = detection["instance"]
    http_port = detection["http_port"]
    problems = instance.compatibility_problems() if instance and instance.running and not detection["managed"] else []
    running = bool(instance and instance.running and not problems)
    external = running and not detection["managed"]
    port_hint = "" if http_port == 80 else f" (port HTTP {http_port})"

    if running and external:
        state = "running"
        message = f"Traefik déjà installé sur ce poste ({instance.name}), utilisé tel quel{port_hint}."
    elif running:
        state = "running"
        message = f"Traefik est opérationnel{port_hint}."
    elif problems:
        state = "conflict"
        message = f"Une instance Traefik existante ({instance.describe()}) ne peut pas servir les projets : {'; '.join(problems)}."
    # Ailleurs, un port pris est remplacé par un port libre au démarrage de Traefik.
    elif platform_id() == "linux" and running_in_wsl() and local_port_listening(http_port):
        state = "port_busy"
        message = (
            f"Le port {http_port} est déjà occupé, probablement par le Traefik de Docker Desktop : "
            "arrête-le pour que les projets de l'environnement Linux soient accessibles."
        )
    elif not exists:
        state = "missing"
        message = "Traefik n'est pas installé dans le dossier attendu."
    elif not valid:
        state = "invalid"
        message = "Le dossier de Traefik est incomplet : réinstalle Traefik."
    else:
        state = "stopped"
        message = "Traefik est installé mais pas démarré."

    return {
        "state": state,
        "path": traefik_directory_label(),
        "installed": has_compose,
        "running": running,
        "message": message,
        "http_port": http_port,
        "container": instance.name if instance else "",
        "external": external,
        "repo": TRAEFIK_REPO,
        "requires_docker": not docker["running"],
        "can_install": docker["running"] and not valid,
        "can_start": docker["running"] and valid and not running,
    }


def mailpit_status(docker, traefik):
    """Capture locale des e-mails : les bases neutralisées envoient vers `mailpit:1025`."""
    state = container_status(mailpit.MAILPIT_CONTAINER) if docker["running"] else "absent"
    running = state == "running"
    return {
        "state": state,
        "running": running,
        "installed": state != "absent",
        "message": mailpit.status_message(state, traefik["running"]),
        "url": url_with_port(f"http://{mailpit.MAILPIT_HOST}/", traefik.get("http_port")),
        "can_start": docker["running"] and traefik["running"] and not running,
    }


# (projet, version, recette) de la box, relus par `docker inspect` une fois par conteneur et non à chaque rafraîchissement.
IOTBOX_OWNER = None
IOTBOX_START_SECONDS = 300


def iotbox_owner(state):
    global IOTBOX_OWNER
    if state == "absent":
        IOTBOX_OWNER = None
        return "", "", ""
    if IOTBOX_OWNER is None:
        code, output = run_capture(
            docker_command(
                SETTINGS,
                "inspect",
                "--format",
                f'{{{{index .Config.Labels "{iot_box.IOTBOX_PROJECT_LABEL}"}}}}|'
                f'{{{{index .Config.Labels "{iot_box.IOTBOX_VERSION_LABEL}"}}}}|'
                f'{{{{index .Config.Labels "{iot_box.IOTBOX_RECIPE_LABEL}"}}}}',
                iot_box.IOTBOX_CONTAINER,
            ),
            timeout=5,
            stdout_only=True,
        )
        if code != 0 or output.count("|") != 2:
            return "", "", ""
        IOTBOX_OWNER = tuple(output.strip().split("|"))
    return IOTBOX_OWNER


def iotbox_network(state):
    """(réseau local, port des terminaux publié) voulus pour la box.

    Son propre port compte comme libre, et un port occupé est repris dès qu'il se libère.
    """
    published = iotbox_owner(state)[2].endswith(f":{iot_box.IOTBOX_TERMINAL_PORT}")
    return iot_box.local_lan(), published or not host_port_in_use(iot_box.IOTBOX_TERMINAL_PORT)


def iotbox_status(docker, traefik):
    """IoT Box virtuelle partagée : elle tourne avec le code Odoo d'un projet à la fois."""
    state = container_status(iot_box.IOTBOX_CONTAINER) if docker["running"] else "absent"
    project, version, _recipe = iotbox_owner(state)
    return {
        "state": state,
        "running": state == "running",
        "installed": state != "absent",
        "project": project,
        "version": version,
        "versions": list(iot_box.IOTBOX_MODULES),
        "url": url_with_port(f"http://{iot_box.IOTBOX_HOST}/", traefik.get("http_port")),
        "can_start": docker["running"] and traefik["running"],
    }


def mobile_access_owner(name=mobile_access.MOBILE_CONTAINER):
    """(projet, adresse, recette) d'un relais (accès mobile ou adresse de test), relus sur son conteneur."""
    code, output = run_capture(
        docker_command(SETTINGS, "inspect", "--format", mobile_access.OWNER_FORMAT, name),
        timeout=5,
        stdout_only=True,
    )
    return mobile_access.parse_owner(code, output)


def mobile_access_status(docker):
    """Accès d'un téléphone à Odoo : un seul projet à la fois, ouvert à la demande."""
    running = docker["running"] and container_status(mobile_access.MOBILE_CONTAINER) == "running"
    project, url, _recipe = mobile_access_owner() if running else ("", "", "")
    return {"running": running, "project": project, "url": url, "can_start": docker["running"]}


def offline_test_status(docker):
    """Adresse de test du mode hors ligne : `online` faux tant que « Passer hors ligne » l'a coupée."""
    state = container_status(mobile_access.OFFLINE_CONTAINER) if docker["running"] else "absent"
    owner = mobile_access_owner(mobile_access.OFFLINE_CONTAINER) if state != "absent" else ("", "", "")
    project, url, _recipe = owner
    return {"open": state != "absent", "online": state == "running", "project": project, "url": url}


def abandoned_staging_snapshot():
    """Dossiers de créations interrompues, proposés au nettoyage par l'interface."""
    entries = abandoned_staging_entries(WORKSPACE)
    return {
        "count": len(entries),
        "names": [entry["name"] for entry in entries[:20]],
        "oldest_modified_at": min((entry["modified_at"] for entry in entries), default=0),
    }


def system_status_snapshot(docker=None):
    docker = docker or docker_status(SETTINGS)
    traefik = traefik_status(docker)
    return {
        "docker": docker,
        "traefik": traefik,
        "mailpit": mailpit_status(docker, traefik),
        "iotbox": iotbox_status(docker, traefik),
        "mobile": mobile_access_status(docker),
        "offline_test": offline_test_status(docker),
        "workspace": str(WORKSPACE),
        "workspace_exists": safe_path_is_dir(WORKSPACE),
        # Bases clients copiées chez Apple : signalé en permanence, pas seulement après une analyse du disque.
        "workspace_icloud_synced": workspace_synced_by_icloud(),
        "abandoned_staging": abandoned_staging_snapshot(),
    }


def preferred_git_runtime():
    if platform_id() != "windows":
        available = executable_available("git", SETTINGS)
        return {
            "kind": "native",
            "label": "Système",
            "distribution": "",
            "available": available,
            "command": [resolve_executable("git", SETTINGS)],
            "native_available": available,
            "wsl_available": False,
        }

    context = active_workspace_wsl_context()
    distribution = context.distribution if context else SETTINGS.wsl_distribution
    native_available = host_executable_available("git")
    # Git pour Windows suffit hors workspace WSL : aucune sonde WSL dans ce cas.
    needs_wsl_probe = bool(context) or not native_available
    wsl_distribution = find_wsl_executable_distribution("git", distribution) if needs_wsl_probe else None
    wsl_available = wsl_distribution is not None
    use_wsl = (bool(context) and wsl_available) or (not native_available and wsl_available)
    if use_wsl:
        return {
            "kind": "wsl",
            "label": f"WSL ({wsl_distribution})" if wsl_distribution else "WSL",
            "distribution": wsl_distribution or "",
            "available": True,
            "command": [*wsl_command_prefix(wsl_distribution or ""), "git"],
            "native_available": native_available,
            "wsl_available": wsl_available,
        }
    return {
        "kind": "native",
        "label": "Windows",
        "distribution": "",
        "available": native_available,
        "command": [resolve_host_executable("git")],
        "native_available": native_available,
        "wsl_available": wsl_available,
    }


def ssh_runtime():
    git_runtime = preferred_git_runtime()
    if git_runtime["available"]:
        return git_runtime
    context = active_workspace_wsl_context()
    if context and host_executable_available("wsl.exe"):
        return {
            **git_runtime,
            "kind": "wsl",
            "label": f"WSL ({context.distribution})",
            "distribution": context.distribution,
        }
    return git_runtime


def project_creation_prerequisites():
    git_runtime = preferred_git_runtime()
    git_probe_cwd = Path.home() if git_runtime["kind"] == "wsl" else (WORKSPACE if WORKSPACE.exists() else ROOT)
    git_code, git_output = run_capture(
        [*git_runtime["command"], "--version"],
        cwd=git_probe_cwd,
        timeout=8,
    )
    selected_ssh_runtime = ssh_runtime()
    if selected_ssh_runtime["kind"] == "wsl":
        prefix = wsl_command_prefix(selected_ssh_runtime["distribution"])
        key_code, key_output = run_capture(
            [
                *prefix,
                "sh",
                "-lc",
                'find "$HOME/.ssh" -maxdepth 1 -type f -name "*.pub" -print 2>/dev/null',
            ],
            cwd=git_probe_cwd,
            timeout=8,
        )
        ssh_keys = (
            [Path(line.strip()).name for line in key_output.splitlines() if line.strip()] if key_code == 0 else []
        )
    else:
        ssh_dir = Path.home() / ".ssh"
        ssh_keys = sorted(path.name for path in ssh_dir.glob("*.pub") if path.is_file()) if ssh_dir.exists() else []

    if selected_ssh_runtime["kind"] == "wsl":
        prefix = wsl_command_prefix(selected_ssh_runtime["distribution"])
        keygen_code, _keygen_output = run_capture(
            [*prefix, "sh", "-lc", "command -v ssh-keygen >/dev/null 2>&1"],
            cwd=git_probe_cwd,
            timeout=6,
        )
        ssh_keygen_available = keygen_code == 0
    else:
        ssh_keygen_available = (
            host_executable_available("ssh-keygen")
            if platform_id() == "windows"
            else executable_available("ssh-keygen", SETTINGS)
        )

    git_install_supported = platform_id() == "windows" and (
        host_executable_available("wsl.exe") or host_executable_available("winget")
    )

    wsl_context = active_workspace_wsl_context()
    if wsl_context:
        workspace_prefix = wsl_command_prefix(wsl_context.distribution)
        workspace_linux = workspace_execution_path(WORKSPACE, SETTINGS, WORKSPACE)
        workspace_code, _workspace_output = run_capture(
            [*workspace_prefix, "test", "-d", workspace_linux],
            cwd=Path.home(),
            timeout=6,
        )
        writable_code, _writable_output = run_capture(
            [*workspace_prefix, "test", "-w", workspace_linux],
            cwd=Path.home(),
            timeout=6,
        )
        workspace_exists = workspace_code == 0
        workspace_ready = workspace_exists and writable_code == 0
    else:
        workspace_exists = WORKSPACE.exists() and WORKSPACE.is_dir()
        writable_parent = WORKSPACE.parent
        while not writable_parent.exists() and writable_parent != writable_parent.parent:
            writable_parent = writable_parent.parent
        workspace_ready = (
            os.access(WORKSPACE, os.W_OK)
            if workspace_exists
            else writable_parent.is_dir() and os.access(writable_parent, os.W_OK)
        )

    return {
        "workspace": str(WORKSPACE),
        "workspace_exists": workspace_exists,
        "workspace_ready": workspace_ready,
        "git_available": git_code == 0,
        "git_version": git_output.splitlines()[0] if git_code == 0 and git_output else "",
        "git_native_available": git_runtime["native_available"],
        "git_wsl_available": git_runtime["wsl_available"],
        "git_install_supported": git_install_supported,
        "git_install_message": (
            f"Git peut être installé automatiquement dans WSL ({wsl_context.distribution})."
            if wsl_context and git_install_supported
            else "Git peut être installé automatiquement avec Windows Package Manager."
            if git_install_supported
            else "Installe Git dans l'environnement du dossier de projets."
        ),
        "ssh_key_present": bool(ssh_keys),
        "ssh_keys": ssh_keys,
        "ssh_keygen_available": ssh_keygen_available,
        "tool_environment": git_runtime["label"],
        "gitlab_ssh_keys_url": "https://gitlab.sudokeys.com/-/user_settings/ssh_keys",
        "github_ssh_keys_url": "https://github.com/settings/keys",
        "supported_versions": list(SUPPORTED_ODOO_VERSIONS),
    }


def ssh_public_keys_snapshot():
    runtime = ssh_runtime()
    if runtime["kind"] == "wsl":
        script = (
            'for key in "$HOME"/.ssh/*.pub; do '
            '[ -f "$key" ] || continue; '
            'printf "%s\\t" "${key##*/}"; tr -d "\\r\\n" < "$key"; printf "\\n"; '
            "done"
        )
        code, output = run_capture(
            [*wsl_command_prefix(runtime["distribution"]), "sh", "-lc", script],
            cwd=Path.home(),
            timeout=8,
        )
        if code != 0:
            raise RuntimeError("Impossible de lire les clés SSH dans WSL.")
        keys = []
        for line in output.splitlines():
            name, separator, public_key = line.partition("\t")
            if separator and public_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-")):
                keys.append({"name": name, "public_key": public_key})
        return {"keys": keys}

    ssh_dir = Path.home() / ".ssh"
    keys = []
    if ssh_dir.is_dir():
        for path in sorted(ssh_dir.glob("*.pub")):
            try:
                public_key = path.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if public_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-")):
                keys.append({"name": path.name, "public_key": public_key})
    return {"keys": keys}


def validate_ssh_comment(value):
    comment = str(value or "").strip()
    if len(comment) > 254 or any(ord(character) < 32 for character in comment):
        raise ValueError("Le commentaire de la clé SSH est invalide.")
    return comment


SSH_KEY_BACKUP_DIRNAME = "odoo-manager-backups"


def backup_native_ssh_key(ssh_dir):
    backup_dir = ssh_dir / SSH_KEY_BACKUP_DIRNAME / time.strftime("%Y%m%d_%H%M%S")
    suffix = 1
    while backup_dir.exists():
        backup_dir = backup_dir.with_name(f"{time.strftime('%Y%m%d_%H%M%S')}_{suffix}")
        suffix += 1
    backup_dir.mkdir(mode=0o700, parents=True)
    for name in ("id_ed25519", "id_ed25519.pub"):
        source = ssh_dir / name
        if source.exists() or source.is_symlink():
            shutil.move(str(source), str(backup_dir / name))
    return backup_dir


def generate_ssh_key(comment="", replace=False):
    comment = validate_ssh_comment(comment)
    existing = ssh_public_keys_snapshot()["keys"]
    default_existing = next((key for key in existing if key["name"] == "id_ed25519.pub"), None)
    if default_existing and not replace:
        return {**default_existing, "created": False, "message": "La clé Ed25519 existe déjà."}

    backup_location = ""
    runtime = ssh_runtime()
    if runtime["kind"] == "wsl":
        comment_argument = f" -C {shlex.quote(comment)}" if comment else ""
        if replace:
            # L'ancienne paire est déplacée, jamais supprimée : elle peut encore servir ailleurs que sur GitLab.
            existing_key_step = (
                'if [ -e "$HOME/.ssh/id_ed25519" ] || [ -e "$HOME/.ssh/id_ed25519.pub" ]; then '
                f'backup="$HOME/.ssh/{SSH_KEY_BACKUP_DIRNAME}/$(date +%Y%m%d_%H%M%S)_$$" && '
                'mkdir -p "$backup" && chmod 700 "$backup" && '
                "for name in id_ed25519 id_ed25519.pub; do "
                '[ -e "$HOME/.ssh/$name" ] && mv "$HOME/.ssh/$name" "$backup/$name"; done; '
                'echo "BACKUP:$backup"; fi; '
            )
        else:
            existing_key_step = (
                'if [ -e "$HOME/.ssh/id_ed25519" ]; then '
                'echo "Une clé privée id_ed25519 existe déjà sans clé publique." >&2; exit 3; fi; '
            )
        script = (
            'mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh" && '
            + existing_key_step
            + f'ssh-keygen -t ed25519 -f "$HOME/.ssh/id_ed25519" -N ""{comment_argument}'
        )
        code, output = run_capture(
            [*wsl_command_prefix(runtime["distribution"]), "sh", "-lc", script],
            cwd=Path.home(),
            timeout=30,
        )
        backup_line = next((line for line in output.splitlines() if line.startswith("BACKUP:")), "")
        backup_location = backup_line.removeprefix("BACKUP:").strip()
        if code != 0:
            raise RuntimeError(output or "Impossible de générer la clé SSH dans WSL.")
    else:
        if not executable_available("ssh-keygen", SETTINGS):
            raise RuntimeError("ssh-keygen est introuvable. Installe Git avant de générer la clé SSH.")
        ssh_dir = Path.home() / ".ssh"
        ssh_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        private_key = ssh_dir / "id_ed25519"
        if replace and (private_key.exists() or private_key.with_suffix(".pub").exists()):
            backup_location = str(backup_native_ssh_key(ssh_dir))
        elif private_key.exists():
            raise RuntimeError("Une clé privée id_ed25519 existe déjà sans clé publique. Aucun fichier n'a été écrasé.")
        command = [resolve_executable("ssh-keygen", SETTINGS), "-t", "ed25519", "-f", str(private_key), "-N", ""]
        if comment:
            command.extend(["-C", comment])
        code, output = run_capture(command, cwd=Path.home(), timeout=30)
        if code != 0:
            raise RuntimeError(output or "Impossible de générer la clé SSH.")

    generated = ssh_public_keys_snapshot()["keys"]
    public_key = next((key for key in generated if key["name"] == "id_ed25519.pub"), None)
    if not public_key:
        raise RuntimeError("La clé a été générée mais sa partie publique reste introuvable.")
    if replace and backup_location:
        return {
            **public_key,
            "created": True,
            "backup": backup_location,
            "message": f"Nouvelle clé SSH Ed25519 générée. L'ancienne clé est conservée dans {backup_location}.",
        }
    return {**public_key, "created": True, "message": "Clé SSH Ed25519 générée."}


def install_git_job(job):
    try:
        install_git(job)
    finally:
        # Git vient peut-être d'apparaître : la détection mise en cache ne doit pas le masquer.
        reset_wsl_executable_cache()


def install_git(job):
    if platform_id() != "windows":
        raise RuntimeError("L'installation automatique de Git est disponible sous Windows.")

    wsl_context = active_workspace_wsl_context()
    if wsl_context:
        current_code, current_output = run_capture(
            [*workspace_tool_prefix(), "git", "--version"],
            cwd=workspace_tool_cwd(),
            timeout=8,
        )
        if current_code == 0:
            job.add(current_output or f"Git est déjà installé dans WSL ({wsl_context.distribution}).")
            return
        script = (
            "set -eu; "
            "if command -v apt-get >/dev/null 2>&1; then apt-get update && apt-get install -y git openssh-client; "
            "elif command -v dnf >/dev/null 2>&1; then dnf install -y git openssh-clients; "
            "elif command -v yum >/dev/null 2>&1; then yum install -y git openssh-clients; "
            "elif command -v apk >/dev/null 2>&1; then apk add git openssh-client; "
            "elif command -v zypper >/dev/null 2>&1; then zypper --non-interactive install git openssh; "
            "elif command -v pacman >/dev/null 2>&1; then pacman -Sy --noconfirm git openssh; "
            "else echo 'Gestionnaire de paquets WSL non pris en charge.' >&2; exit 2; fi"
        )
        job.add(f"Installation de Git dans WSL ({wsl_context.distribution})...")
        code = run_stream(
            job,
            [*wsl_command_prefix(wsl_context.distribution, user="root"), "sh", "-lc", script],
            cwd=workspace_tool_cwd(),
        )
        git_code, git_output = run_capture(
            [*workspace_tool_prefix(), "git", "--version"],
            cwd=workspace_tool_cwd(),
            timeout=12,
        )
        if code != 0 or git_code != 0:
            raise RuntimeError("Git n'a pas été détecté dans WSL après l'installation.")
        job.add(git_output or "Git installé dans WSL.")
        return

    if not executable_available("winget", SETTINGS):
        raise RuntimeError(
            "Windows Package Manager (winget) est introuvable. Mets Windows à jour ou installe App Installer."
        )

    current_code, current_output = run_capture([resolve_executable("git", SETTINGS), "--version"], timeout=8)
    if current_code == 0:
        job.add(current_output or "Git est déjà installé.")
        return

    winget = resolve_executable("winget", SETTINGS)
    command = [
        winget,
        "install",
        "--id",
        "Git.Git",
        "--exact",
        "--source",
        "winget",
        "--silent",
        "--accept-source-agreements",
        "--accept-package-agreements",
        "--disable-interactivity",
    ]
    job.add("Installation silencieuse de Git pour Windows avec winget...")
    code = run_stream(job, command, cwd=WORKSPACE.parent if WORKSPACE.parent.is_dir() else Path.home())
    git_code, git_output = run_capture([resolve_executable("git", SETTINGS), "--version"], timeout=12)
    if code != 0 or git_code != 0:
        raise RuntimeError("Git n'a pas été détecté après l'installation. Consulte les détails du job puis réessaie.")
    job.add(git_output or "Git installé.")


def container_status(name):
    detected = container_states_via_api()
    if detected is not None:
        return detected.get(name, "absent")
    code, output = run_capture(docker_command(SETTINGS, "inspect", "-f", "{{.State.Status}}", name), timeout=5)
    if code != 0 or not output:
        return "absent"
    return output.splitlines()[0].strip()


def container_states_via_api():
    """États des conteneurs par l'API du moteur, ou None pour repasser par la CLI."""
    client = active_engine_client(SETTINGS)
    if client is None:
        return None
    try:
        return client.container_states()
    except EngineUnavailable:
        return None


def container_statuses(names):
    names = tuple(names)
    if not names:
        return {}
    # La boucle d'événements relit ces états toutes les 2 s : 8 ms par l'API contre 150 ms par la CLI.
    detected = container_states_via_api()
    if detected is not None:
        return {name: detected.get(name, "absent") for name in names}
    code, output = run_capture(
        docker_command(SETTINGS, "ps", "-a", "--format", "{{.Names}}|{{.State}}"),
        timeout=8,
    )
    if code != 0:
        return {name: container_status(name) for name in names}

    detected = {}
    for line in output.splitlines():
        name, separator, state = line.partition("|")
        if separator and name in names:
            detected[name] = state.strip() or "absent"
    return {name: detected.get(name, "absent") for name in names}


def project_dirs():
    projects = []
    try:
        workspace_available = WORKSPACE.is_dir()
    except OSError:
        return projects
    if not workspace_available:
        return projects
    try:
        items = tuple(WORKSPACE.iterdir())
    except OSError:
        return projects
    for item in items:
        try:
            is_directory = item.is_dir()
        except OSError:
            continue
        if not is_directory:
            continue
        try:
            has_compose = any(
                (item / name).exists()
                for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
            )
        except OSError:
            continue
        if has_compose:
            projects.append(item.name)
    return sorted(projects)


class ProjectNotFoundError(ValueError):
    """Projet absent du workspace : supprimé ou renommé pendant qu'une requête de l'interface était en vol."""


PROJECT_NOT_FOUND_CODE = "project_not_found"


def validate_project(project):
    if not project or not SAFE_PROJECT_RE.match(project):
        raise ValueError("Nom de projet invalide.")
    if project not in project_dirs():
        raise ProjectNotFoundError("Projet introuvable.")
    return project


def validate_db(db_name):
    if not isinstance(db_name, str) or not db_name:
        raise ValueError("Nom de base invalide.")
    if any(ord(character) < 32 or ord(character) == 127 for character in db_name):
        raise ValueError("Nom de base contenant un caractère de contrôle invalide.")
    if len(db_name.encode("utf-8")) > MAX_DB_NAME_BYTES:
        raise ValueError(f"Nom de base trop long ({MAX_DB_NAME_BYTES} octets maximum).")
    return db_name


def validate_new_db(db_name):
    db_name = validate_db(db_name)
    if db_name != db_name.strip() or db_name in {".", ".."} or "/" in db_name or "\\" in db_name:
        raise ValueError("Nom de base incompatible avec le stockage local.")
    return db_name


def validate_odoo_db(db_name):
    db_name = validate_db(db_name)
    if db_name == "postgres":
        raise ValueError("Sélectionne une base Odoo, pas la base système postgres.")
    return db_name


def validate_modules(modules):
    if not modules or not SAFE_MODULE_RE.match(modules):
        raise ValueError("Nom de module invalide.")
    return modules


def validate_socle_presets(value):
    requested = list(dict.fromkeys(item.strip() for item in str(value or "").split(",") if item.strip()))
    if not requested:
        raise ValueError("Sélectionne au moins une application du socle.")
    unknown = sorted(set(requested) - set(SOCLE_PRESETS))
    if unknown:
        raise ValueError("Applications de socle inconnues : " + ", ".join(unknown))
    return requested


def module_name_list(modules):
    value = validate_modules(modules)
    names = sorted({name.strip() for name in value.split(",") if name.strip()})
    if not names:
        raise ValueError("Aucun module fourni.")
    return names


def validate_required_text(value, label, max_len=160):
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{label} manquant.")
    if len(text) > max_len:
        raise ValueError(f"{label} trop long.")
    return text


def validate_lang(lang):
    lang = str(lang or "fr_FR").strip()
    if not re.match(r"^[a-z]{2}_[A-Z]{2}$", lang):
        raise ValueError("Langue invalide.")
    return lang


def validate_country(country):
    country = str(country or "").strip().upper()
    if country and not re.match(r"^[A-Z]{2}$", country):
        raise ValueError("Pays invalide. Utilise un code ISO sur 2 lettres, par exemple FR.")
    return country


def compose_file(project):
    return compose_file_in(WORKSPACE / project)


def compose_file_in(path):
    for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        candidate = path / name
        if safe_path_exists(candidate):
            return candidate
    return None


def project_url(project, traefik_port=None):
    if traefik_port is None:
        traefik_port = detected_traefik()["http_port"]
    file = compose_file(project)
    if file:
        try:
            content = file.read_text(encoding="utf-8", errors="ignore")
            match = re.search(r"Host\(`([^`]+)`\)", content)
            if match:
                return url_with_port(f"http://{match.group(1)}/", traefik_port)
        except OSError:
            pass

    code, output = run_capture(docker_command(SETTINGS, "port", f"odoo-{project}", "8069/tcp"), timeout=1)
    if code == 0 and output:
        first = output.splitlines()[0].strip()
        port = first.rsplit(":", 1)[-1]
        if port.isdigit():
            return f"http://localhost:{port}/"
    return url_with_port(f"http://dev.{project}.localhost/", traefik_port)


# Version lue dans un fichier, gardée tant que sa date de modification ne change pas : l'état général
# repasse sur chaque projet toutes les quelques secondes.
FILE_VERSION_CACHE = {}


def file_version(path, pattern):
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return ""
    key = (str(path), pattern)
    cached = FILE_VERSION_CACHE.get(key)
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        match = re.search(pattern, path.read_text(encoding="utf-8", errors="ignore"))
    except OSError:
        return ""
    version = ".".join(match.groups()) if match else ""
    FILE_VERSION_CACHE[key] = (mtime, version)
    return version


def project_odoo_version(project):
    release_file = WORKSPACE / project / "odoo" / "odoo" / "odoo" / "release.py"
    version = file_version(release_file, r"version_info\s*=\s*\((\d+),\s*(\d+)")
    if version:
        return version
    compose = compose_file(project)
    return file_version(compose, r"docker-odoo-local:(\d+\.\d+)") if compose else ""


def psql_capture(project, query, db_name=None, timeout=12):
    """Requête dans le PostgreSQL du projet : une réussite ne rend que son résultat.

    Le serveur écrit ses avertissements sur la sortie d'erreur même quand la requête réussit
    (« collation version mismatch » après un changement d'image) : mêlés au résultat, ils
    s'affichaient comme des bases dans la liste.
    """
    return run_capture(
        docker_command(SETTINGS, *psql_arguments(project, db_name or "postgres", query)),
        timeout=timeout,
        stdout_only=True,
    )


def list_databases_for(project, check_container=True):
    if check_container and container_status(f"postgresql-{project}") != "running":
        return []
    query = "select datname from pg_database where datistemplate = false order by datname;"
    code, output = psql_capture(project, query)
    if code != 0:
        return []
    return [line.strip() for line in output.splitlines() if line.strip()]


def database_oids_for(project, check_container=True):
    """{base: oid} des bases du projet, ou None si PostgreSQL ne répond pas.

    None n'est pas « aucune base » : le registre des échéances ne doit rien oublier sur un échec.
    """
    if check_container and container_status(f"postgresql-{project}") != "running":
        return None
    query = "select oid, datname from pg_database where datistemplate = false;"
    code, output = psql_capture(project, query)
    if code != 0:
        return None
    databases = {}
    for line in output.splitlines():
        oid, separator, name = line.strip().partition("|")
        if separator and oid.isdigit() and name:
            databases[name] = int(oid)
    return databases


def remember_database_arrival(job, project, db_name, origin, source=None):
    """Note l'arrivée d'une base ; un échec ne fait pas échouer l'action qui l'a créée.

    Sans fiche, la base serait de toute façon découverte au prochain relevé, avec 30 jours.
    """
    try:
        oids = database_oids_for(project, check_container=False) or {}
        if db_name not in oids:
            return
        record = DATABASE_RETENTION.record_arrival(str(WORKSPACE), project, db_name, oids[db_name], origin, source)
    except (OSError, RuntimeError, ValueError) as exc:
        job.add(f"Date d'arrivée de la base non enregistrée : {exc}")
        return
    if record["expires_at"] is not None:
        deadline = time.strftime("%d/%m/%Y", time.localtime(record["expires_at"]))
        job.add(f"Cette base sera supprimée automatiquement le {deadline}, sauf si tu la gardes plus longtemps.")


def open_postgresql_console(project, db_name):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    container = f"postgresql-{project}"
    if container_status(container) != "running":
        raise RuntimeError("Le conteneur PostgreSQL du projet n'est pas démarré.")
    if db_name not in list_databases_for(project, check_container=False):
        raise ValueError("La base Odoo sélectionnée n'existe plus dans PostgreSQL.")

    command = docker_command(
        SETTINGS,
        "exec",
        "-it",
        container,
        "psql",
        "-U",
        "postgres",
        "-d",
        db_name,
    )
    result = open_terminal_command(
        SETTINGS,
        command,
        cwd=WORKSPACE,
        label=f"la console PostgreSQL de {db_name}",
    )
    if not result.ok:
        raise RuntimeError(result.message)
    return {"ok": True, "message": result.message, "database": db_name}


# Version de base et nombre de clés étrangères en une seule requête par base.
DATABASE_STATE_SQL = (
    "select coalesce((select latest_version from ir_module_module where name='base' limit 1), '') || '|' || "
    "(select count(*) from pg_constraint c join pg_namespace n on n.oid = c.connamespace "
    "where c.contype = 'f' and n.nspname = 'public');"
)


def databases_being_restored(project):
    """Bases en cours de chargement par une restauration : leurs clés étrangères arrivent à la fin."""
    with JOBS_LOCK:
        return {
            str(job.args[3])
            for job in JOBS.values()
            if job.status in JOB_UNFINISHED_STATUSES
            and job.target is restore_database_job
            and len(job.args) > 3
            and job.args[0] == project
        }


def database_base_versions(project, databases):
    """(version de base par base, bases dont la restauration s'est arrêtée avant la fin)."""
    versions = {}
    incomplete = []
    if container_status(f"postgresql-{project}") != "running":
        return versions, incomplete
    restoring = databases_being_restored(project)
    db_names = [db_name for db_name in databases if db_name != "postgres"]
    if not db_names:
        return versions, incomplete
    # Un `docker exec psql` par base (100 à 200 ms chacun) : en parallèle, le temps ne croît plus avec les bases.
    with ThreadPoolExecutor(
        max_workers=min(DOCKER_PROBE_WORKERS, len(db_names)), thread_name_prefix="database-versions"
    ) as executor:
        results = executor.map(lambda db_name: psql_capture(project, DATABASE_STATE_SQL, db_name, timeout=8), db_names)
        captures = list(zip(db_names, results, strict=True))
    for db_name, (code, output) in captures:
        lines = output.strip().splitlines() if code == 0 else []
        version, _separator, foreign_keys = lines[0].partition("|") if lines else ("", "", "")
        if version:
            versions[db_name] = version
            # pg_dump écrit les clés étrangères en dernier : une base Odoo sans aucune a été coupée en route.
            if foreign_keys == "0" and db_name not in restoring:
                incomplete.append(db_name)
    return versions, incomplete


WSL_MODULE_METADATA = {}


def linux_path_is_relative_to(path, parent):
    path = posixpath.normpath(path)
    parent = posixpath.normpath(parent)
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def wsl_module_roots(project, distribution):
    # Traduits une fois par liste : les retraduire pour chacun des ~1 300 modules
    # multipliait les résolutions de chemins Windows.
    def translate(path):
        return wsl_execution_path(path, distribution)

    return (
        translate(project_addons_link_parent(project)),
        translate(project_addons_storage_parent(project)),
        translate(project_legacy_addons_storage_parent(project)),
        [translate(root) for root in module_import_roots(project)],
    )


WSL_SHELL_AVAILABILITY = {}
WSL_SHELL_AVAILABILITY_TTL_SECONDS = 60


def wsl_shell_available(distribution):
    """`wsl.exe` coûte de 0,3 à plusieurs secondes : on ne le relance pas à chaque liste."""
    now = time.monotonic()
    cached = WSL_SHELL_AVAILABILITY.get(distribution)
    if cached and now - cached[0] < WSL_SHELL_AVAILABILITY_TTL_SECONDS:
        return cached[1]
    available = wsl_executable_available("sh", distribution)
    # Seul le succès est mémorisé : sans distribution, l'échec de wsl.exe est immédiat, et
    # un WSL installé entre-temps doit être pris en compte sans attendre l'expiration.
    if available:
        WSL_SHELL_AVAILABILITY[distribution] = (now, available)
    else:
        WSL_SHELL_AVAILABILITY.pop(distribution, None)
    return available


def wsl_module_metadata(
    project,
    linux_path,
    source_path,
    is_link,
    distribution,
    host_path="",
    host_source_path="",
    roots=None,
):
    link_parent, storage_parent, legacy_parent, imports_roots = roots or wsl_module_roots(project, distribution)
    parent = posixpath.dirname(linux_path)
    source_parent = posixpath.dirname(source_path)
    name = posixpath.basename(linux_path)
    link_path = linux_path if parent == link_parent else ""
    if not link_path:
        candidate_link = posixpath.join(link_parent, name)
        if candidate_link == linux_path:
            link_path = candidate_link

    direct_storage = source_parent == storage_parent
    direct_legacy = source_parent == legacy_parent
    imported = any(linux_path_is_relative_to(source_path, root) for root in imports_roots)
    in_storage = linux_path_is_relative_to(source_path, storage_parent)

    if parent == link_parent and is_link:
        if direct_storage:
            kind = "lien vers addons-store"
            removal_mode = "link_and_storage"
            removal_note = "Supprime le lien odoo/addons et le dossier dans odoo/addons-store."
            removable = True
        elif direct_legacy:
            kind = "lien vers ancien stockage"
            removal_mode = "link_and_legacy_storage"
            removal_note = "Supprime le lien odoo/addons et le dossier dans l'ancien odoo/odoo/addons."
            removable = True
        elif imported:
            kind = "lien vers import outil"
            removal_mode = "link_and_import"
            removal_note = "Supprime le lien odoo/addons et le dossier extrait géré par l'outil."
            removable = True
        elif in_storage:
            kind = "lien vers dépôt addons-store"
            removal_mode = "protected_store"
            removal_note = (
                "Module fourni par un dépôt sous addons-store; suppression du lien seule le ferait réapparaître."
            )
            removable = False
        else:
            kind = "lien vers source externe"
            removal_mode = "link_only"
            removal_note = "Supprime le lien dans odoo/addons. La source externe est conservée."
            removable = True
    elif parent == link_parent:
        kind = "dossier direct dans odoo/addons"
        removal_mode = "directory"
        removal_note = "Déplace le dossier du module hors de odoo/addons."
        removable = True
    elif parent == storage_parent:
        kind = "addons-store"
        removal_mode = "protected_source"
        removal_note = "Module dans odoo/addons-store sans lien géré dans odoo/addons."
        removable = False
    elif parent == legacy_parent:
        kind = "ancien stockage"
        removal_mode = "protected_legacy_source"
        removal_note = "Module dans l'ancien dossier odoo/odoo/addons sans lien géré dans odoo/addons."
        removable = False
    elif in_storage:
        kind = "addons-store"
        removal_mode = "protected"
        removal_note = "Module hors du dossier odoo/addons du projet."
        removable = False
    else:
        kind = "source externe"
        removal_mode = "protected"
        removal_note = "Module hors du dossier odoo/addons du projet."
        removable = False

    host_path = host_path or wsl_unc_path(distribution, linux_path)
    host_source_path = host_source_path or wsl_unc_path(distribution, source_path)
    return host_path, {
        "path": host_path,
        "link_path": host_path if link_path else "",
        "source_path": host_source_path,
        "path_kind": kind,
        "removable": removable,
        "removal_mode": removal_mode,
        "removal_note": removal_note,
    }


def module_parent_candidates(project):
    """Dossiers scannés pour les addons, dans l'ordre de priorité du premier nom trouvé."""
    base = project_odoo_root(project)
    return [
        project_addons_link_parent(project),
        project_addons_storage_parent(project),
        project_legacy_addons_storage_parent(project),
        base / "odoo" / "odoo" / "addons",
        base / "addons-store" / "odoo_entreprise",
        base / "addons-store" / "odoo_enterprise",
    ]


def is_module_directory_name(name):
    """Vrai pour un nom de dossier qu'Odoo peut charger comme module.

    Une copie faite dans le Finder ou l'Explorateur (« sale 2 », « sale - Copie ») n'en est pas
    un : Odoo l'ignore, la liste des modules aussi, sinon le module y apparaît deux fois.
    """
    return bool(SAFE_MODULE_RE.fullmatch(name)) and "," not in name


def active_wsl_distribution():
    context = active_workspace_wsl_context()
    return context.distribution if context else SETTINGS.wsl_distribution


def wsl_module_dirs(project):
    distribution = active_wsl_distribution()
    linux_candidates = [wsl_execution_path(path, distribution) for path in module_parent_candidates(project)]
    script = (
        'found_parent=0; for parent do [ -d "$parent" ] && found_parent=1; done; '
        '[ "$found_parent" -eq 1 ] || { echo "Aucun dossier addons lisible depuis WSL." >&2; exit 3; }; '
        'for parent do [ -d "$parent" ] || continue; '
        'find "$parent" -mindepth 1 -maxdepth 1 \\( -type d -o -type l \\) -print 2>/dev/null | '
        "while IFS= read -r child; do "
        '[ -f "$child/__manifest__.py" ] || [ -f "$child/__openerp__.py" ] || continue; '
        # Aucun sous-processus pour un dossier ordinaire : readlink seulement pour les liens,
        # les chemins Windows sont calculés côté Python (wsl_windows_path).
        'target="$child"; linked=0; '
        'if [ -L "$child" ]; then linked=1; target=$(readlink -f -- "$child" 2>/dev/null || printf "%s" "$child"); fi; '
        'printf "%s\\t%s\\t%s\\n" "$child" "$target" "$linked"; '
        "done; done"
    )
    code, output = run_capture(
        [*wsl_command_prefix(distribution), "sh", "-c", script, "odoo-manager", *linux_candidates],
        cwd=workspace_tool_cwd(),
        timeout=30,
    )
    if code != 0:
        detail = output.strip() or "La commande de détection des addons a échoué dans WSL."
        raise RuntimeError(f"Impossible de lire les modules du projet depuis WSL : {detail}")

    seen = set()
    paths = []
    roots = wsl_module_roots(project, distribution)
    for line in output.splitlines():
        parts = line.split("\t", 4)
        if len(parts) < 3:
            continue
        linux_path, source_path, linked = parts[:3]
        windows_path = wsl_windows_path(posixpath.normpath(linux_path), distribution)
        windows_source_path = wsl_windows_path(posixpath.normpath(source_path or linux_path), distribution)
        name = posixpath.basename(linux_path)
        if not is_module_directory_name(name) or name in seen:
            continue
        seen.add(name)
        host_path, metadata = wsl_module_metadata(
            project,
            posixpath.normpath(linux_path),
            posixpath.normpath(source_path or linux_path),
            linked == "1",
            distribution,
            windows_path,
            windows_source_path,
            roots=roots,
        )
        WSL_MODULE_METADATA[host_path.casefold()] = metadata
        paths.append(Path(host_path))
    return paths


def project_has_wsl_links(project):
    """Liens WSL hérités d'une ancienne version : Windows ne peut pas les lire."""
    if platform_id() != "windows":
        return False
    return any(contains_wsl_symlink(parent) for parent in module_parent_candidates(project))


def project_reads_modules_through_wsl(project):
    # Un scan natif prend 0,2 s contre 30 à 70 s via WSL : WSL seulement quand Windows ne peut pas lire les liens.
    return project_has_wsl_links(project) and wsl_shell_available(SETTINGS.wsl_distribution)


def module_dirs(project):
    if active_workspace_wsl_context():
        yield from wsl_module_dirs(project)
        return
    if project_reads_modules_through_wsl(project):
        try:
            yield from wsl_module_dirs(project)
            return
        except RuntimeError:
            # A native scan remains useful when WSL is temporarily unavailable.
            # Individual inaccessible WSL links are ignored below instead of
            # turning the whole modules endpoint into an HTTP 500 response.
            pass
    candidates = module_parent_candidates(project)
    seen = set()
    readable_parent = False
    access_errors = []
    for parent in candidates:
        try:
            exists = parent.exists()
        except OSError as exc:
            access_errors.append(f"{parent}: {exc}")
            continue
        if not exists:
            continue
        try:
            children = sorted(parent.iterdir(), key=lambda p: p.name.lower())
            readable_parent = True
        except OSError as exc:
            access_errors.append(f"{parent}: {exc}")
            continue
        for child in children:
            if not is_module_directory_name(child.name):
                continue
            try:
                is_directory = child.is_dir()
                is_link = child.is_symlink()
            except OSError as exc:
                access_errors.append(f"{child}: {exc}")
                continue
            if not is_directory and not is_link:
                continue
            manifest = child / "__manifest__.py"
            openerp = child / "__openerp__.py"
            try:
                has_manifest = manifest.exists() or openerp.exists()
            except OSError as exc:
                access_errors.append(f"{child}: {exc}")
                continue
            if not has_manifest:
                continue
            key = child.name
            if key in seen:
                continue
            seen.add(key)
            yield child
    if not readable_parent and access_errors:
        raise RuntimeError(
            "Impossible de lire les dossiers addons du projet sous Windows : " + " ; ".join(access_errors[:3])
        )


MODULE_CACHE = {}
MODULE_CACHE_LOCK = threading.Lock()

# Odoo stores Studio customizations under this virtual module name. It has no
# addon directory and must not be reported as missing source code.
DATABASE_ONLY_MODULES = frozenset({"studio_customization"})
TRANSIENT_MODULE_STATES = frozenset({"to install", "to upgrade", "to remove"})
ACTIVE_MODULE_STATES = frozenset({"installed", *TRANSIENT_MODULE_STATES})


def load_local_module_overrides():
    try:
        payload = json.loads(LOCAL_MODULE_OVERRIDES.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    workspaces = payload.get("workspaces")
    if not isinstance(workspaces, dict):
        workspaces = {}
    return {"version": 1, "workspaces": workspaces}


def ignored_missing_modules(project, db_name):
    with LOCAL_MODULE_OVERRIDES_LOCK:
        payload = load_local_module_overrides()
    workspace = payload["workspaces"].get(str(WORKSPACE), {})
    project_config = workspace.get(project, {}) if isinstance(workspace, dict) else {}
    modules = project_config.get(db_name, []) if isinstance(project_config, dict) else []
    return {name for name in modules if isinstance(name, str) and SAFE_MODULE_RE.fullmatch(name)}


def remember_ignored_missing_modules(project, db_name, modules):
    with LOCAL_MODULE_OVERRIDES_LOCK:
        payload = load_local_module_overrides()
        workspaces = payload["workspaces"]
        workspace = workspaces.setdefault(str(WORKSPACE), {})
        project_config = workspace.setdefault(project, {})
        current = {
            name for name in project_config.get(db_name, []) if isinstance(name, str) and SAFE_MODULE_RE.fullmatch(name)
        }
        current.update(modules)
        project_config[db_name] = sorted(current)
        LOCAL_MODULE_OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
        temporary = LOCAL_MODULE_OVERRIDES.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(LOCAL_MODULE_OVERRIDES)


def forget_ignored_missing_modules(project, db_name, modules):
    with LOCAL_MODULE_OVERRIDES_LOCK:
        payload = load_local_module_overrides()
        workspaces = payload["workspaces"]
        workspace = workspaces.get(str(WORKSPACE), {})
        project_config = workspace.get(project, {}) if isinstance(workspace, dict) else {}
        current = set(project_config.get(db_name, [])) if isinstance(project_config, dict) else set()
        current.difference_update(modules)
        if isinstance(project_config, dict):
            project_config[db_name] = sorted(current)
        LOCAL_MODULE_OVERRIDES.parent.mkdir(parents=True, exist_ok=True)
        temporary = LOCAL_MODULE_OVERRIDES.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(LOCAL_MODULE_OVERRIDES)


def local_ignore_plan(states, available_names, requested, dependencies, already_excluded=None):
    requested = set(requested)
    already_excluded = set(already_excluded or ())
    candidates = sorted(
        name
        for name in requested
        if name in states
        and states[name].get("state") in TRANSIENT_MODULE_STATES
        and name not in available_names
        and name not in DATABASE_ONLY_MODULES
    )
    invalid = sorted(requested - set(candidates))
    excluded = set(candidates) | already_excluded
    automatic = set()
    changed = True
    while changed:
        changed = False
        for dependent, dependency in dependencies:
            if dependency not in excluded or dependent in excluded:
                continue
            if states.get(dependent, {}).get("state") not in ACTIVE_MODULE_STATES:
                continue
            excluded.add(dependent)
            automatic.add(dependent)
            changed = True
    return candidates, invalid, sorted(automatic)


def modules_missing_from_code(states, available_names, accepted_states):
    return sorted(
        name
        for name, state in states.items()
        if state.get("state") in accepted_states and name not in available_names and name not in DATABASE_ONLY_MODULES
    )


def clear_project_module_cache(project):
    with MODULE_CACHE_LOCK:
        MODULE_CACHE.pop(project, None)
        MODULE_GRAPH_CACHE.pop(project, None)
        WSL_MODULE_METADATA.clear()
    WSL_SHELL_AVAILABILITY.clear()


def safe_resolve(path):
    """Resolve a path without failing on Windows links owned by WSL."""
    path = Path(path)
    try:
        return path.resolve(strict=False)
    except OSError:
        return path.absolute()


def path_scope(parent):
    """Test « `path` est dans `parent` », même règle que path_is_relative_to, par chaînes.

    pathlib parcourt les parents du chemin à chaque test : ~2 000 tests par liste de modules
    coûtaient 20 ms, contre 0,6 ms ici. La règle reste lexicale et la casse suit normcase,
    comme pathlib (ignorée sous Windows, respectée ailleurs).
    """
    parent_text = os.path.normcase(os.fspath(parent))
    prefix = parent_text if parent_text.endswith(os.sep) else parent_text + os.sep

    def contains(path):
        text = os.path.normcase(os.fspath(path))
        return text == parent_text or text.startswith(prefix)

    return contains


@dataclass(frozen=True)
class ModuleLayout:
    """Dossiers résolus d'un projet, calculés une fois par liste de modules.

    Partagé au sein d'une seule liste : jamais réutilisé entre requêtes ni par une opération
    destructive, qui refait ses propres contrôles avec path_is_relative_to.
    """

    link_parent: Path
    storage_parent: Path
    legacy_storage_parent: Path
    imports_roots: tuple
    # Parent d'un module tel que module_dirs le donne (casse normalisée) -> le même, résolu.
    known_parents: dict
    in_storage: object
    in_imports: tuple

    def in_import_root(self, path):
        return any(contains(path) for contains in self.in_imports)


def module_layout_context(project):
    link_parent = safe_resolve(project_addons_link_parent(project))
    storage_parent = safe_resolve(project_addons_storage_parent(project))
    legacy_storage_parent = safe_resolve(project_legacy_addons_storage_parent(project))
    imports_roots = tuple(module_import_roots(project))
    return ModuleLayout(
        link_parent=link_parent,
        storage_parent=storage_parent,
        legacy_storage_parent=legacy_storage_parent,
        imports_roots=imports_roots,
        known_parents={
            os.path.normcase(os.fspath(project_addons_link_parent(project))): link_parent,
            os.path.normcase(os.fspath(project_addons_storage_parent(project))): storage_parent,
            os.path.normcase(os.fspath(project_legacy_addons_storage_parent(project))): legacy_storage_parent,
        },
        in_storage=path_scope(storage_parent),
        in_imports=tuple(path_scope(root) for root in imports_roots),
    )


def module_parent_in_layout(project, path, layout):
    """Parent résolu d'un module sans relancer la résolution des dossiers déjà résolus du contexte.

    Sous Windows, chaque résolution coûte un appel système (GetFinalPathNameByHandle) :
    la refaire pour le parent commun de ~1 400 modules doublait le temps de la liste.
    Un parent absent de la table est simplement résolu : la table n'évite qu'un coût.
    """
    parent = os.path.dirname(os.fspath(path))
    return layout.known_parents.get(os.path.normcase(parent)) or safe_resolve(parent)


def module_location_info(project, path, layout=None):
    metadata = WSL_MODULE_METADATA.get(str(path).casefold())
    if metadata:
        return {key: metadata[key] for key in ("path", "link_path", "source_path", "path_kind")}
    layout = layout or module_layout_context(project)
    link_parent = layout.link_parent
    storage_parent = layout.storage_parent
    legacy_storage_parent = layout.legacy_storage_parent
    parent = module_parent_in_layout(project, path, layout)
    source_path = safe_resolve(path) if path.is_symlink() else path

    link_path = ""
    if parent == link_parent:
        link_path = str(path)
    else:
        candidate_link = project_addons_link_parent(project) / path.name
        try:
            if candidate_link.exists() or candidate_link.is_symlink():
                link_path = str(candidate_link)
        except OSError:
            pass

    if parent == link_parent and path.is_symlink():
        # source_path et les dossiers du contexte sont déjà résolus.
        if source_path.parent == storage_parent:
            kind = "lien vers addons-store"
        elif source_path.parent == legacy_storage_parent:
            kind = "lien vers ancien stockage"
        elif layout.in_import_root(source_path):
            kind = "lien vers import outil"
        elif layout.in_storage(source_path):
            kind = "lien vers dépôt addons-store"
        else:
            kind = "lien vers source externe"
    elif parent == link_parent:
        kind = "dossier direct dans odoo/addons"
    elif parent == storage_parent:
        kind = "addons-store"
    elif parent == legacy_storage_parent:
        kind = "ancien stockage"
    elif layout.in_storage(safe_resolve(path)):
        kind = "addons-store"
    else:
        kind = "source externe"

    return {
        "path": str(path),
        "link_path": link_path,
        "source_path": str(source_path),
        "path_kind": kind,
    }


def module_origin(source_path):
    """enterprise, odoo (code standard d'Odoo, dans odoo/odoo/) ou other."""
    normalized_path = str(source_path).replace("\\", "/").casefold()
    if "/addons-store/odoo_entreprise/" in normalized_path or "/addons-store/odoo_enterprise/" in normalized_path:
        return "enterprise"
    if "/odoo/odoo/addons/" in normalized_path and "/addons-store/" not in normalized_path.split("/odoo/odoo/", 1)[1]:
        return "odoo"
    return "other"


def basic_module(project, path, layout=None):
    location = module_location_info(project, path, layout)
    name = posixpath.basename(str(path).replace("\\", "/"))
    return {
        "name": name,
        "title": name,
        "summary": "",
        "version": "",
        "category": "",
        "installable": True,
        "origin": module_origin(location["source_path"]),
        **location,
    }


def module_removal_info(project, path, layout=None):
    metadata = WSL_MODULE_METADATA.get(str(path).casefold())
    if metadata:
        return {key: metadata[key] for key in ("removable", "removal_mode", "removal_note")}
    layout = layout or module_layout_context(project)
    link_parent = layout.link_parent
    storage_parent = layout.storage_parent
    legacy_storage_parent = layout.legacy_storage_parent
    parent = module_parent_in_layout(project, path, layout)

    if parent != link_parent:
        if parent == storage_parent:
            return {
                "removable": False,
                "removal_mode": "protected_source",
                "removal_note": "Module dans odoo/addons-store sans lien géré dans odoo/addons.",
            }
        if parent == legacy_storage_parent:
            return {
                "removable": False,
                "removal_mode": "protected_legacy_source",
                "removal_note": "Module dans l'ancien dossier odoo/odoo/addons sans lien géré dans odoo/addons.",
            }
        return {
            "removable": False,
            "removal_mode": "protected",
            "removal_note": "Module hors du dossier odoo/addons du projet.",
        }

    if path.is_symlink():
        # La cible est résolue à chaque lecture ; les dossiers du contexte le sont déjà.
        target = safe_resolve(path)
        if target.parent == storage_parent:
            return {
                "removable": True,
                "removal_mode": "link_and_storage",
                "removal_note": "Supprime le lien odoo/addons et le dossier dans odoo/addons-store.",
            }
        if target.parent == legacy_storage_parent:
            return {
                "removable": True,
                "removal_mode": "link_and_legacy_storage",
                "removal_note": "Supprime le lien odoo/addons et le dossier dans l'ancien odoo/odoo/addons.",
            }
        if layout.in_import_root(target):
            return {
                "removable": True,
                "removal_mode": "link_and_import",
                "removal_note": "Supprime le lien odoo/addons et le dossier extrait géré par l'outil.",
            }
        if layout.in_storage(target):
            return {
                "removable": False,
                "removal_mode": "protected_store",
                "removal_note": "Module fourni par un dépôt sous addons-store; suppression du lien seule le ferait réapparaître.",
            }
        return {
            "removable": True,
            "removal_mode": "link_only",
            "removal_note": "Supprime le lien dans odoo/addons. La source externe est conservée.",
        }

    return {
        "removable": True,
        "removal_mode": "directory",
        "removal_note": "Déplace le dossier du module hors de odoo/addons.",
    }


def installed_modules(project, db_name, check_container=True):
    if not db_name or (check_container and container_status(f"postgresql-{project}") != "running"):
        return {}
    # Le titre (shortdesc) sert à la recherche : texte jusqu'à Odoo 15, JSON traduit ensuite. Il vient
    # en dernier, car il peut contenir le séparateur. `application` marque les applications d'Odoo
    # (Inventaire, Ventes), que la recherche fait passer avant leurs modules complémentaires.
    query = (
        "select name,state,coalesce(latest_version,''),coalesce(application,false),"
        "replace(coalesce(shortdesc::text,''),E'\\n',' ') from ir_module_module order by name;"
    )
    code, output = psql_capture(project, query, db_name, timeout=18)
    states = {}
    if code != 0:
        return states
    for line in output.splitlines():
        parts = line.split("|", 4)
        if len(parts) >= 2:
            states[parts[0]] = {
                "state": parts[1],
                "installed_version": parts[2] if len(parts) > 2 else "",
                "application": len(parts) > 3 and parts[3] == "t",
                "title": module_title_from_shortdesc(parts[4]) if len(parts) > 4 else "",
            }
    return states


def module_title_from_shortdesc(raw):
    """Titre lisible d'un module : « Ventes » plutôt que sale_management, en français si traduit."""
    raw = raw.strip()
    if not raw.startswith("{"):
        return raw
    try:
        translations = json.loads(raw)
    except ValueError:
        return raw
    if not isinstance(translations, dict):
        return raw
    return str(translations.get("fr_FR") or translations.get("en_US") or next(iter(translations.values()), ""))


def modules_for(project, db_name=None):
    cache_key = project
    layout = module_layout_context(project)
    now = time.time()
    with MODULE_CACHE_LOCK:
        cached = MODULE_CACHE.get(cache_key)
        if cached and now - cached["created_at"] < 45:
            base_modules = [dict(item) for item in cached["modules"]]
        else:
            base_modules = None

    if base_modules is None:
        base_modules = [basic_module(project, path, layout) for path in module_dirs(project)]
        # Les liens Linux peuvent être illisibles depuis Windows : le graphe lit alors les
        # manifestes en une seule commande WSL, comme pour les dépendances.
        wsl_modules = any(str(module["path"]).casefold() in WSL_MODULE_METADATA for module in base_modules)
        if wsl_modules:
            try:
                authors = wsl_module_graph(project)
            except RuntimeError:
                authors = {}
        else:
            authors = {}
        for module in base_modules:
            metadata = authors.get(module["name"])
            manifest = metadata if metadata is not None else read_manifest_dict(Path(module["path"]))
            module["author"] = str(manifest.get("author") or "").strip()
        module_repository_roots(project, base_modules, layout)
        if base_modules:
            with MODULE_CACHE_LOCK:
                MODULE_CACHE[cache_key] = {"created_at": now, "modules": [dict(item) for item in base_modules]}

    states = installed_modules(project, db_name) if db_name else {}
    modules = []
    for module in base_modules:
        module = dict(module)
        state = states.get(module["name"], {})
        module["state"] = state.get("state", "disponible")
        module["installed_version"] = state.get("installed_version", "")
        module["title"] = state.get("title") or module["name"]
        module["application"] = state.get("application", False)
        module.update(module_removal_info(project, Path(module["path"]), layout))
        modules.append(module)
    return modules


IMPORTED_SOURCES_FILE = "sources.json"


def project_path_variants(path, resolved=None):
    """Chemin tel qu'écrit et résolu : les chemins des modules sont l'un ou l'autre selon leur lien.

    `resolved` évite une résolution déjà faite : chacune coûte un appel système sous Windows.
    """
    return {git_checkouts.normalized(path), git_checkouts.normalized(resolved or safe_resolve(path))}


def project_layout_variants(project, layout=None):
    """Variantes des dossiers addons-store, odoo/, du projet et des projets, résolues une seule fois."""
    storage = layout.storage_parent if layout else safe_resolve(project_addons_storage_parent(project))
    return {
        "storage": project_path_variants(project_addons_storage_parent(project), storage),
        "odoo": project_path_variants(project_odoo_root(project), storage.parent),
        "project": project_path_variants(WORKSPACE / project, storage.parent.parent),
        "workspace": project_path_variants(WORKSPACE, storage.parent.parent.parent),
    }


def module_checkout_finder(variants):
    """Recherche des dépôts sous odoo/, sans jamais retenir odoo/ lui-même ni le dossier du projet.

    Ces deux dossiers peuvent être des dépôts (modèle de projet, dépôt de production) qui ne
    suivent pas les modules copiés dans addons-store : les leur attribuer serait faux.
    """
    return git_checkouts.CheckoutFinder(boundaries=variants["project"] | variants["odoo"] | variants["workspace"])


def module_repository_roots(project, modules, layout=None):
    """Ajoute à chaque module la racine de son dépôt (clone Git ou téléchargement SDK), vide sinon."""
    variants = project_layout_variants(project, layout)
    project_roots = variants["project"]
    finder = module_checkout_finder(variants)
    storage_parents = variants["storage"]
    inside_project = tuple(root + os.sep for root in project_roots)
    for module in modules:
        source = module.get("source_path") or module["path"]
        # Un module rangé seul à la racine d'addons-store, ou hors du projet, peut être lui-même un dépôt.
        check_module = git_checkouts.normalized(os.path.dirname(source)) in storage_parents or not (
            git_checkouts.normalized(source).startswith(inside_project)
        )
        module["repository"] = finder.root(source, check_module=check_module)


def imported_sources_path(project):
    return project_imports_root(project) / IMPORTED_SOURCES_FILE


def read_imported_sources(project):
    """Dépôt, branche et commit des modules copiés depuis un dépôt Git par « Ajouter des modules ».

    Ces copies n'emportent ni .git ni info.sdk : sans cette note, leur dépôt serait perdu.
    """
    try:
        data = json.loads(imported_sources_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    modules = data.get("modules") if isinstance(data, dict) else None
    if not isinstance(modules, dict):
        return {}
    return {name: source for name, source in modules.items() if isinstance(name, str) and isinstance(source, dict)}


def write_imported_sources(project, sources):
    path = imported_sources_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.tmp")
    temporary.write_text(json.dumps({"modules": sources}, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)


def record_imported_sources(project, names, url, branch, commit="", replaced=None):
    """Note le dépôt des modules importés ; `replaced` : lien d'origine des modules qui remplacent un dépôt.

    Réimporter un module garde le lien d'origine noté au premier remplacement.
    """
    sources = read_imported_sources(project)
    imported_at = time.strftime("%Y-%m-%d %H:%M")
    for name in names:
        entry = {"url": url, "branch": branch, "commit": commit, "imported_at": imported_at}
        replaced_link = (replaced or {}).get(name) or sources.get(name, {}).get("replaced_link")
        if replaced_link:
            entry["replaced_link"] = str(replaced_link)
        sources[name] = entry
    write_imported_sources(project, sources)


def replaced_module_path(project, link_value):
    """Dossier du module que désignait un lien d'odoo/addons, s'il est dans odoo/ et contient un module."""
    if not link_value:
        return None
    candidate = Path(str(link_value))
    target = (
        candidate
        if candidate.is_absolute()
        else Path(os.path.normpath(project_addons_link_parent(project) / candidate))
    )
    if not path_is_relative_to(target, project_odoo_root(project)):
        return None
    try:
        return target if any((target / manifest).is_file() for manifest in MANIFEST_FILENAMES) else None
    except OSError:
        return None


def module_source_label(project, directory):
    """« gazdom-addons (master) » pour le dossier d'un module rangé dans un dépôt, sinon son chemin dans odoo/."""
    root = module_checkout_finder(project_layout_variants(project)).root(directory, check_module=True)
    if root:
        info = git_checkouts.read_checkout(root) or {}
        name = str(info.get("remote_label") or "").rsplit("/", 1)[-1] or os.path.basename(root)
        revision = info.get("branch") or info.get("tag") or str(info.get("commit") or "")[:7]
        return f"{name} ({revision})" if revision else name
    try:
        return Path(directory).parent.relative_to(project_odoo_root(project)).as_posix()
    except ValueError:
        return str(Path(directory).parent)


def forget_imported_sources(project, names):
    """Oublie l'origine des modules remplacés par un autre import ou supprimés du projet."""
    sources = read_imported_sources(project)
    if not any(name in sources for name in names):
        return
    for name in names:
        sources.pop(name, None)
    write_imported_sources(project, sources)


def storage_checkouts(project, variants):
    """Dépôts rangés directement dans addons-store (clones Git ou téléchargements SDK)."""
    storage = project_addons_storage_parent(project)
    finder = module_checkout_finder(variants)
    try:
        children = sorted(storage.iterdir(), key=lambda path: path.name.lower())
    except OSError:
        return []
    return [
        str(safe_resolve(child)) for child in children if not child.name.startswith(".") and finder.is_checkout(child)
    ]


def repository_entry(root, standard_roots):
    info = git_checkouts.read_checkout(root) or {
        "source": "git",
        "branch": "",
        "tag": "",
        "commit": "",
        "remote": "",
        "remote_label": "",
    }
    # Le nom du dépôt plutôt que celui du dossier : odoo/ peut contenir le dépôt de production du client.
    name = info["remote_label"].rsplit("/", 1)[-1] if info["remote_label"] else ""
    return {
        "id": root,
        "name": name or os.path.basename(root.rstrip("/\\")),
        "path": root,
        "standard": git_checkouts.normalized(root) in standard_roots,
        **info,
    }


def module_repositories(project, modules):
    """Dépôts d'où viennent les modules, standards (Odoo, Enterprise) en dernier.

    Complète `repository` des modules hors de tout dépôt : leur import enregistré, le code d'Odoo
    quand il n'est pas un clone, ou le dépôt d'addons-store qui contient un module du même nom
    (Odoo charge alors une copie de ce module). Une copie sans aucun dépôt connu reste sans dépôt.
    """
    variants = project_layout_variants(project)
    storage_parents = variants["storage"]
    odoo_roots = project_path_variants(project_legacy_addons_storage_parent(project).parent)
    standard_roots = odoo_roots | {
        os.path.join(storage, name) for storage in storage_parents for name in ("odoo_entreprise", "odoo_enterprise")
    }
    inside_odoo = tuple(root + os.sep for root in odoo_roots)
    imported = checkouts = None
    repositories = {}
    resolved_roots = {}
    for module in modules:
        root = module.get("repository", "")
        if root:
            # Un même dépôt, atteint par un lien ou directement, ne doit former qu'un groupe.
            if root not in resolved_roots:
                resolved_roots[root] = str(safe_resolve(root))
            root = module["repository"] = resolved_roots[root]
            if root not in repositories:
                repositories[root] = repository_entry(root, standard_roots)
            continue
        source = module.get("source_path") or module["path"]
        if git_checkouts.normalized(source).startswith(inside_odoo):
            module["repository"] = "odoo"
            repositories.setdefault(
                "odoo",
                {
                    "id": "odoo",
                    "name": "odoo",
                    "path": "",
                    "standard": True,
                    "source": "odoo",
                    "branch": project_odoo_version(project) or "",
                    "tag": "",
                    "commit": "",
                    "remote": "",
                    "remote_label": "",
                },
            )
            continue
        if git_checkouts.normalized(os.path.dirname(source)) not in storage_parents:
            continue
        if imported is None:
            imported = read_imported_sources(project)
        origin = imported.get(module["name"])
        url = str((origin or {}).get("url") or "")
        if not url:
            if checkouts is None:
                checkouts = storage_checkouts(project, variants)
            root = next(
                (
                    checkout
                    for checkout in checkouts
                    if any(
                        os.path.isfile(os.path.join(checkout, module["name"], manifest))
                        for manifest in ("__manifest__.py", "__openerp__.py")
                    )
                ),
                "",
            )
            if root:
                module["repository"] = root
                if root not in repositories:
                    repositories[root] = repository_entry(root, standard_roots)
            continue
        branch = str(origin.get("branch") or "")
        key = f"import:{url}#{branch}"
        module["repository"] = key
        original = replaced_module_path(project, origin.get("replaced_link"))
        if original is not None:
            module["replaced_repository"] = module_source_label(project, original)
        repositories.setdefault(
            key,
            {
                "id": key,
                "name": url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git"),
                "path": "",
                "standard": False,
                "source": "import",
                "branch": branch,
                "tag": "",
                "commit": str(origin.get("commit") or ""),
                "remote": git_checkouts.without_credentials(url),
                "remote_label": git_checkouts.remote_label(url),
                "imported_at": str(origin.get("imported_at") or ""),
            },
        )
    return sorted(repositories.values(), key=lambda repository: (repository["standard"], repository["name"].lower()))


RESTORE_COMPLETENESS_SQL = (
    "select count(*) from pg_constraint c join pg_namespace n on n.oid = c.connamespace "
    "where c.contype = 'f' and n.nspname = 'public';"
)


def db_query_lines(project, db_name, query, timeout=18):
    code, output = psql_capture(project, query, db_name, timeout=timeout)
    if code != 0:
        raise RuntimeError(output or "Requête PostgreSQL impossible.")
    return [line.strip() for line in output.splitlines() if line.strip()]


def restore_was_interrupted(project, db_name):
    """Vrai pour une base Odoo sans aucune clé étrangère : sa restauration a été coupée.

    pg_dump écrit les clés étrangères en tout dernier ; une base Odoo en compte des milliers. Une
    restauration interrompue (Odoo relancé au bout de limit_time_real, disque plein) laisse des
    tables remplies mais aucune clé étrangère.
    """
    try:
        lines = db_query_lines(project, db_name, RESTORE_COMPLETENESS_SQL)
    except RuntimeError:
        return False
    return bool(lines) and lines[0] == "0"


def filestore_files(project, db_name):
    filestore_root = (WORKSPACE / project / "odoo_data" / "filestore").resolve(strict=False)
    filestore = (filestore_root / db_name).resolve(strict=False)
    files = set()
    if filestore == filestore_root or not path_is_relative_to(filestore, filestore_root):
        return files, filestore
    context = active_workspace_wsl_context()
    if context:
        linux_filestore = workspace_execution_path(filestore, SETTINGS, WORKSPACE)
        code, output = run_capture(
            [
                *wsl_command_prefix(context.distribution),
                "find",
                linux_filestore,
                "-mindepth",
                "2",
                "-maxdepth",
                "2",
                "-type",
                "f",
                "-printf",
                "%P\\n",
            ],
            cwd=WORKSPACE,
            timeout=30,
        )
        if code == 0:
            files.update(line.strip() for line in output.splitlines() if line.strip())
        return files, filestore
    if not filestore.exists():
        return files, filestore
    for path in filestore.glob("*/*"):
        if path.is_file():
            try:
                files.add(str(path.relative_to(filestore)))
            except ValueError:
                pass
    return files, filestore


def filestore_summary(stored, actual):
    referenced = set(stored)
    present = referenced & actual
    missing = referenced - actual
    return {
        "referenced": len(stored),
        "referenced_unique": len(referenced),
        "actual": len(present),
        "physical_total": len(actual),
        "missing": len(missing),
        "module_update_supported": True,
    }, sorted(missing)


def filestore_diagnostic_issue(db_name, filestore, missing):
    displayed = list(missing[:5])
    remaining = len(missing) - len(displayed)
    if remaining > 0:
        displayed.append(f"... {remaining} autre(s) fichier(s) manquant(s) non affiché(s)")
    return {
        "severity": "warning",
        "title": f"Filestore partiel pour {db_name} (non bloquant pour la MAJ des modules)",
        "details": (
            f"{len(missing)} fichier(s) référencé(s) par ir_attachment sont absents de {filestore}. "
            "Il n'est pas nécessaire de télécharger le filestore pour mettre à jour le code des modules. "
            "Utilisez le mode sans filestore : les références seront conservées et seuls les médias absents "
            "resteront indisponibles."
        ),
        "items": displayed,
    }


def database_diagnostics(project, db_name, available_paths):
    """Diagnostic d'une base : ses informations et, dans l'ordre, les problèmes à remonter au projet."""
    db_info = {
        "name": db_name,
        "issues": [],
        "pending_modules": [],
        "pending_missing_modules": [],
        "ignored_missing_modules": [],
        "local_excluded_modules": [],
    }
    issues = []

    def report(issue):
        issues.append(issue)
        db_info["issues"].append(issue)

    # PostgreSQL vient d'être vu démarré : pas de `docker inspect` à chaque base.
    states = installed_modules(project, db_name, check_container=False)
    if not states:
        issues.append(
            {
                "severity": "error",
                "title": f"Impossible de lire les modules de {db_name}",
                "details": "La table ir_module_module est inaccessible ou ne contient aucun module.",
                "items": [],
            }
        )
        return db_info, issues

    if restore_was_interrupted(project, db_name):
        report(
            {
                "severity": "error",
                "title": f"Base {db_name} incomplète : sa restauration s'est arrêtée avant la fin",
                "details": (
                    "Il lui manque une partie de sa structure : elle n'est pas fiable, même si Odoo l'ouvre. "
                    "Supprime cette base, puis restaure de nouveau la sauvegarde."
                ),
                "items": [],
            }
        )

    pending_missing = modules_missing_from_code(states, available_paths, TRANSIENT_MODULE_STATES)
    db_info["pending_missing_modules"] = pending_missing
    db_info["pending_modules"] = [
        {
            "name": name,
            "state": state.get("state", ""),
            "code_available": name in available_paths or name in DATABASE_ONLY_MODULES,
        }
        for name, state in sorted(states.items())
        if state.get("state") in TRANSIENT_MODULE_STATES and name not in DATABASE_ONLY_MODULES
    ]
    pending_missing_names = set(pending_missing)
    pending_available = sorted(
        f"{name} · {state.get('state', '')}"
        for name, state in states.items()
        if state.get("state") in TRANSIENT_MODULE_STATES
        and name not in pending_missing_names
        and name not in DATABASE_ONLY_MODULES
    )
    if pending_available:
        issue = {
            "severity": "warning",
            "title": f"Opération module en attente dans {db_name}",
            "details": "Le code de ces modules est disponible, mais Odoo doit encore terminer leur opération.",
            "items": pending_available[:40],
        }
        report(issue)

    configured_ignored = ignored_missing_modules(project, db_name)
    installed_missing_all = modules_missing_from_code(states, available_paths, {"installed"})
    ignored_installed_missing = sorted(set(installed_missing_all) & configured_ignored)
    installed_missing = sorted(set(installed_missing_all) - configured_ignored)
    db_info["ignored_missing_modules"] = ignored_installed_missing
    local_excluded = sorted(name for name in configured_ignored if states.get(name, {}).get("state") == "installed")
    db_info["local_excluded_modules"] = local_excluded
    if installed_missing:
        issue = {
            "severity": "error",
            "title": f"Modules installés absents du code dans {db_name}",
            "details": "La base les considère installés, mais aucun dossier addon correspondant n'est présent dans les chemins montés.",
            "items": installed_missing[:60],
        }
        report(issue)

    if local_excluded:
        issue = {
            "severity": "warning",
            "title": f"Modules exclus des mises à jour sur la copie locale {db_name}",
            "details": (
                "Leur opération en attente a été annulée localement sans désinstallation ni suppression de données. "
                "Les prochaines mises à jour utiliseront une liste explicite et les laisseront inchangés."
            ),
            "items": local_excluded[:60],
        }
        report(issue)

    if pending_missing:
        issue = {
            "severity": "error",
            "title": f"Modules en attente absents du code dans {db_name}",
            "details": (
                "Odoo ne peut pas terminer leur opération tant que leurs dossiers addon et leurs dépendances "
                "ne sont pas restaurés dans les chemins montés."
            ),
            "items": pending_missing[:60],
        }
        report(issue)

    stored = db_query_lines(
        project,
        db_name,
        "select store_fname from ir_attachment where store_fname is not null and store_fname <> '' order by store_fname;",
        timeout=18,
    )
    actual, filestore = filestore_files(project, db_name)
    filestore_stats, missing = filestore_summary(stored, actual)
    db_info["filestore"] = {"path": str(filestore), **filestore_stats}
    if missing:
        issue = filestore_diagnostic_issue(db_name, filestore, missing)
        report(issue)
    return db_info, issues


def project_diagnostics(project, only_db=None):
    project = validate_project(project)
    docker_ok, docker_message = docker_available()
    diagnostics = {
        "project": project,
        "docker_ok": docker_ok,
        "issues": [],
        "databases": [],
    }
    if not docker_ok:
        diagnostics["issues"].append(
            {
                "severity": "error",
                "title": "Docker indisponible",
                "details": docker_message,
                "items": [],
            }
        )
        return diagnostics

    statuses = container_statuses((f"odoo-{project}", f"postgresql-{project}"))
    odoo_status = statuses[f"odoo-{project}"]
    pg_status = statuses[f"postgresql-{project}"]
    diagnostics["odoo_status"] = odoo_status
    diagnostics["postgres_status"] = pg_status
    if pg_status != "running":
        diagnostics["issues"].append(
            {
                "severity": "error",
                "title": "PostgreSQL n'est pas démarré",
                "details": f"Conteneur postgresql-{project}: {pg_status}",
                "items": [],
            }
        )
        return diagnostics

    with ThreadPoolExecutor(max_workers=DOCKER_PROBE_WORKERS, thread_name_prefix="project-diagnostics") as executor:
        # Le parcours des addons (disque) avance pendant la lecture des bases (Docker).
        module_paths = executor.submit(lambda: {path.name: path for path in module_dirs(project)})
        databases = [db_name for db_name in list_databases_for(project, check_container=False) if db_name != "postgres"]
        if only_db:
            # Mise à jour d'une base : diagnostiquer les autres (filestore, psql) ne servait à rien.
            databases = [db_name for db_name in databases if db_name == only_db]
        available_paths = module_paths.result()
        # Chaque base coûte deux `docker exec psql` et un parcours de son filestore, indépendants d'une
        # base à l'autre : en série, le diagnostic enchaînait 13 `docker exec` pour 3 bases (1,1 s).
        for db_info, issues in executor.map(
            lambda db_name: database_diagnostics(project, db_name, available_paths), databases
        ):
            diagnostics["databases"].append(db_info)
            diagnostics["issues"].extend(issues)

    if not diagnostics["issues"]:
        diagnostics["issues"].append(
            {
                "severity": "success",
                "title": "Aucun problème structurel détecté",
                "details": "Conteneurs, modules installés et filestore semblent cohérents.",
                "items": [],
            }
        )

    return diagnostics


def invalidate_overview_databases(project=None):
    with OVERVIEW_DATABASES_CACHE_LOCK:
        if project is None:
            OVERVIEW_DATABASES_CACHE.clear()
        else:
            OVERVIEW_DATABASES_CACHE.pop(project, None)


def cached_overview_databases(project, max_age):
    """Liste des bases encore valide pour `max_age`, ou None s'il faut interroger PostgreSQL."""
    if max_age is None:
        return None
    with OVERVIEW_DATABASES_CACHE_LOCK:
        cached = OVERVIEW_DATABASES_CACHE.get(project)
    if cached and time.monotonic() - cached[0] < max_age:
        return list(cached[1])
    return None


def probe_overview_databases(project, max_age=None):
    now = time.monotonic()
    databases = list_databases_for(project, check_container=False)
    # Une liste vide peut venir d'un PostgreSQL encore en démarrage : on ne la garde pas.
    if databases and max_age is not None:
        with OVERVIEW_DATABASES_CACHE_LOCK:
            OVERVIEW_DATABASES_CACHE[project] = (now, list(databases))
    return databases


def probe_projects(projects, cached, probe, thread_name_prefix):
    """Résultat de `probe` pour chaque projet ; les sondes que `cached` ne sert pas partent en parallèle.

    Chaque sonde est un `docker exec` (~50 ms sous Docker Desktop). En série, l'overview
    grandissait avec le nombre de projets démarrés : 233 ms pour 5 contre 92 ms en parallèle.
    """
    results = {}
    pending = []
    for project in projects:
        value = cached(project)
        if value is None:
            pending.append(project)
        else:
            results[project] = value
    if len(pending) == 1:
        results[pending[0]] = probe(pending[0])
    elif pending:
        workers = min(DOCKER_PROBE_WORKERS, len(pending))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix=thread_name_prefix) as executor:
            results.update(zip(pending, executor.map(probe, pending), strict=True))
    return results


def overview_databases_by_project(projects, max_age=None):
    """Bases de chaque projet démarré, par un `docker exec psql` que le cache ne sert pas."""
    return probe_projects(
        projects,
        lambda project: cached_overview_databases(project, max_age),
        lambda project: probe_overview_databases(project, max_age),
        "overview-databases",
    )


def invalidate_overview_odoo_servers(project=None):
    with OVERVIEW_ODOO_SERVERS_CACHE_LOCK:
        if project is None:
            OVERVIEW_ODOO_SERVERS_CACHE.clear()
        else:
            OVERVIEW_ODOO_SERVERS_CACHE.pop(project, None)


def odoo_server_status(project):
    """`running`, `stopped` ou `unknown` : le serveur Odoo du conteneur démarré, pas le conteneur lui-même."""
    state = project_service().odoo_server_state(f"odoo-{project}")
    if state in {"running", "unknown"}:
        return state
    return "stopped"


def cached_overview_odoo_server(project, max_age):
    if max_age is None:
        return None
    with OVERVIEW_ODOO_SERVERS_CACHE_LOCK:
        cached = OVERVIEW_ODOO_SERVERS_CACHE.get(project)
    if cached and time.monotonic() - cached[0] < max_age:
        return cached[1]
    return None


def probe_overview_odoo_server(project, max_age=None):
    now = time.monotonic()
    status = odoo_server_status(project)
    # Docker trop lent pour répondre : l'état sera relu au prochain passage.
    if status != "unknown" and max_age is not None:
        with OVERVIEW_ODOO_SERVERS_CACHE_LOCK:
            OVERVIEW_ODOO_SERVERS_CACHE[project] = (now, status)
    return status


def overview_odoo_servers(projects, max_age=None):
    """État du serveur Odoo de chaque projet dont le conteneur Odoo tourne."""
    return probe_projects(
        projects,
        lambda project: cached_overview_odoo_server(project, max_age),
        lambda project: probe_overview_odoo_server(project, max_age),
        "overview-odoo-servers",
    )


def docker_poll_seconds():
    try:
        return max(3, int(SETTINGS.docker_poll_interval))
    except (TypeError, ValueError):
        return 10


def other_project_folders():
    """Dossiers hors workspace où Docker a déjà lancé des projets Odoo (installation existante)."""
    code, output = run_capture(
        docker_command(
            SETTINGS,
            "ps",
            "-a",
            "--filter",
            "label=com.docker.compose.project.working_dir",
            "--format",
            CONTAINER_FOLDER_FORMAT,
        ),
        timeout=8,
    )
    return project_folders_from_containers(output, WORKSPACE) if code == 0 else []


def overview(docker=None, databases_max_age=None, odoo_servers_max_age=None):
    docker = docker or docker_status(SETTINGS)
    docker_ok = docker["running"]
    docker_message = docker["message"]
    project_names = project_dirs()
    container_names = [name for project in project_names for name in (f"odoo-{project}", f"postgresql-{project}")]
    statuses = container_statuses(container_names) if docker_ok else {}
    traefik_port = detected_traefik(docker_ok)["http_port"] if project_names else None
    running_postgres = [project for project in project_names if statuses.get(f"postgresql-{project}") == "running"]
    databases_by_project = overview_databases_by_project(running_postgres, databases_max_age)
    running_odoo = [project for project in project_names if statuses.get(f"odoo-{project}") == "running"]
    odoo_servers = overview_odoo_servers(running_odoo, odoo_servers_max_age)
    annexes = ticket_annexes_by_project(project_names, traefik_port) if docker_ok and project_names else {}
    projects = []
    service = project_service()
    for project in project_names:
        odoo_status = statuses.get(f"odoo-{project}", "absent") if docker_ok else "docker off"
        pg_status = statuses.get(f"postgresql-{project}", "absent") if docker_ok else "docker off"
        if pg_status == "running":
            databases = databases_by_project[project]
        else:
            databases = []
            invalidate_overview_databases(project)
        url = project_url(project, traefik_port=traefik_port)
        projects.append(
            {
                "name": project,
                "odoo_version": project_odoo_version(project),
                "python_version": service.project_python_version(project),
                "pip_requirements": service.project_pip_requirements(project),
                "odoo_status": odoo_status,
                # Conteneur démarré, serveur Odoo absent : Traefik répondrait 502 Bad Gateway.
                "odoo_server": odoo_servers.get(project),
                "postgres_status": pg_status,
                "url": url,
                "database_manager_url": urllib.parse.urljoin(url, "web/database/manager"),
                "databases": databases,
                "database_versions": {},
                # Lu en mémoire, sans PostgreSQL : l'échéance reste affichée projet arrêté.
                "database_retention": retention_summary(DATABASE_RETENTION.project_state(str(WORKSPACE), project)),
                # Serveurs Odoo de tickets, à côté de dev : voir ticket_annexes.
                "ticket_annexes": annexes.get(project, []),
            }
        )
    return {
        "workspace": str(WORKSPACE),
        "docker_ok": docker_ok,
        "docker_message": docker_message,
        "projects": projects,
        # Workspace vide alors que Docker fait déjà tourner des projets Odoo ailleurs : l'accueil propose ce dossier.
        "other_project_folders": other_project_folders() if docker_ok and not project_names else [],
    }


APP_UPDATE_CHECK_SECONDS = 6 * 60 * 60
APP_UPDATE_RETRY_SECONDS = 30 * 60
# Bouton « Rechercher une mise à jour » : cliqué à répétition, il n'interroge GitLab qu'une fois
# par intervalle et rend sinon la réponse qui vient d'être lue.
APP_UPDATE_FORCE_MIN_SECONDS = 10
APP_UPDATE_LOCK = threading.Lock()
APP_UPDATE = {"checked_at": None, "value": None}


# Nouveautés d'une version publiée, lues dans son tag : un seul fichier, sans télécharger le reste.
RELEASE_NOTES_PATH = "odoo_manager_core/release_notes.py"
REMOTE_NOTES_LOCK = threading.Lock()
REMOTE_NOTES = {}


def remote_release_notes(tag):
    """Nouveautés publiées sous `tag` sur GitLab ; None si elles n'ont pas pu être lues.

    `--filter=blob:none` ne rapatrie que l'arborescence ; `git show` va ensuite chercher
    le seul fichier des nouveautés (~120 Ko et quelques secondes en tout). Il est lu sans
    être exécuté. Une lecture réussie est gardée pour la durée du service.
    """
    with REMOTE_NOTES_LOCK:
        if tag in REMOTE_NOTES:
            return REMOTE_NOTES[tag]
        cache = SETTINGS_STORE.path.with_name("release-notes-cache")
        cache.mkdir(parents=True, exist_ok=True)
        service = project_service()
        if not (cache / "HEAD").exists():
            service.capture(service.git("init", "-q", "--bare", "."), cwd=cache, timeout=20)
        code, _output = service.capture(
            service.git(
                "--git-dir=.",
                "fetch",
                "-q",
                "--depth",
                "1",
                "--filter=blob:none",
                RELEASES_REPOSITORY,
                f"refs/tags/{tag}",
            ),
            cwd=cache,
            timeout=60,
        )
        if code != 0:
            return None
        code, output = service.capture(
            service.git("--git-dir=.", "show", f"FETCH_HEAD:{RELEASE_NOTES_PATH}"),
            cwd=cache,
            timeout=60,
            stdout_only=True,
        )
        # Version publiée avant l'arrivée des nouveautés : rien à montrer, mais pas une erreur.
        notes = parse_release_notes(output) if code == 0 else ()
        REMOTE_NOTES[tag] = notes
        return notes


def app_update_notes_payload():
    """Nouveautés de la version installée et des précédentes, puis celles de la mise à jour proposée."""
    current = version_key(APP_VERSION)
    installed = [entry for entry in RELEASE_NOTES if version_key(entry[0]) <= current]
    update = app_update_payload()
    upcoming, error = [], ""
    if update.get("update_available") and update.get("tag"):
        notes = remote_release_notes(update["tag"])
        if notes is None:
            error = "Les nouveautés de la mise à jour n'ont pas pu être lues : réessaie plus tard."
        else:
            latest = version_key(update["latest"])
            upcoming = [entry for entry in notes if current < version_key(entry[0]) <= latest]
    return {
        "current": APP_VERSION,
        "installed": release_notes_payload(installed),
        "upcoming": release_notes_payload(upcoming),
        "upcoming_error": error,
    }


def app_update_payload(force=False):
    """Dernière version publiée sur GitLab, relue au plus toutes les six heures.

    `force` (bouton « Rechercher une mise à jour ») relit GitLab tout de suite, sauf si une
    lecture vient d'avoir lieu. Sans accès à GitLab (hors réseau, clé SSH refusée), la réponse
    le dit en clair dans `error`, sans erreur HTTP : l'annonce de la barre latérale n'affiche
    alors rien, la fenêtre « À propos » donne la raison.
    """
    with APP_UPDATE_LOCK:
        checked_at, value = APP_UPDATE["checked_at"], APP_UPDATE["value"]
        if checked_at is not None and value is not None:
            if force:
                max_age = APP_UPDATE_FORCE_MIN_SECONDS
            else:
                max_age = APP_UPDATE_CHECK_SECONDS if value.get("checked") else APP_UPDATE_RETRY_SECONDS
            if time.monotonic() - checked_at < max_age:
                return value
    service = project_service()
    code, output = service.capture(
        service.git("ls-remote", "--tags", "--refs", RELEASES_REPOSITORY, "app-v*"),
        cwd=Path.home(),
        timeout=20,
    )
    if code == 0:
        value = {**release_update(APP_VERSION, output), "checked": True, "error": ""}
    else:
        value = {
            "current": APP_VERSION,
            "latest": "",
            "tag": "",
            "update_available": False,
            "url": RELEASES_PAGE,
            "checked": False,
            "error": release_check_error(code, output),
        }
    # Heure de la vérification, affichée par « À propos ».
    value["checked_at"] = int(time.time())
    with APP_UPDATE_LOCK:
        APP_UPDATE.update(checked_at=time.monotonic(), value=value)
    return value


def api_version_payload():
    """Identité du service, lue avant tout autre appel.

    `application` suit les manifestes de l'application ; `api` ne bouge que si une route
    ou une action publiée disparaît ou change de forme.
    """
    return {
        "application": APP_VERSION,
        "api": API_VERSION,
        "instance_id": os.environ.get("ODOO_MANAGER_INSTANCE_ID", ""),
    }


def api_capabilities_payload():
    """Contrat publié : ce que ce Manager sait faire, sans rien sonder.

    Aucun appel à Docker, à WSL ni au disque : un intégrateur interroge cette route à
    chaque démarrage, elle doit rester immédiate.
    """
    return {
        **api_version_payload(),
        "endpoints": {method: list(paths) for method, paths in API_ENDPOINTS.items()},
        "actions": list(API_ACTIONS),
        "features": {
            "platform": platform_id(),
            "execution_mode": SETTINGS.execution_mode,
            "job_cancellation": True,
            "job_queue": True,
        },
    }


def bootstrap_snapshot():
    """Return one coherent startup snapshot backed by a single Docker probe."""
    docker = docker_status(SETTINGS)
    return {
        "overview": overview(docker),
        "system_status": system_status_snapshot(docker),
        "settings": settings_snapshot(),
        "jobs": jobs_snapshot(compact=True),
    }


MODULE_OPERATION_CANCEL_HINT = (
    "Le processus Odoo est arrêté, les modules que l'action a laissés en attente reprennent leur état précédent, "
    "puis Odoo redémarre. Les modules déjà traités par Odoo restent modifiés."
)
ODOO_SCRIPT_CANCEL_HINT = "Le script Odoo est arrêté avant d'enregistrer ses modifications, puis Odoo redémarre."
MODULE_FILES_CANCEL_HINT = (
    "Les modules déjà copiés par cette action sont retirés et les versions remplacées restaurées."
)
# (arrêt possible, ce que fait l'arrêt ou pourquoi il est impossible), par fonction d'action.
JOB_CANCEL_POLICIES = {
    "container_command_job": (
        True,
        "La commande est interrompue ; ses modifications déjà effectuées ne sont pas annulées.",
    ),
    "module_sources_job": (True, "La recherche s’arrête ; rien n’a été modifié dans le projet."),
    "start_project_job": (
        True,
        "Les conteneurs et le serveur Odoo démarrés par cette action sont arrêtés ; ce qui tournait déjà reste démarré.",
    ),
    "stop_project_job": (True, "L'arrêt est interrompu : les conteneurs déjà arrêtés le restent."),
    "set_offline_job": (False, "arrêt court d'un conteneur."),
    "set_online_job": (False, "démarrage court d'un conteneur."),
    "update_project_job": (
        True,
        "Le téléchargement en cours est interrompu. Un git pull commencé va d'abord à son terme.",
    ),
    "update_all_projects_job": (
        True,
        "La mise à jour s'arrête au projet en cours. Un git pull commencé va d'abord à son terme.",
    ),
    "module_command_job": (True, MODULE_OPERATION_CANCEL_HINT),
    "update_all_modules_job": (True, MODULE_OPERATION_CANCEL_HINT),
    "update_imported_modules_job": (True, MODULE_OPERATION_CANCEL_HINT),
    "reset_module_translations_job": (True, MODULE_OPERATION_CANCEL_HINT),
    "install_socle_job": (True, MODULE_OPERATION_CANCEL_HINT),
    "neutralize_database_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "regenerate_assets_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "reset_all_translations_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "reset_admin_password_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "create_test_user_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "fix_expired_database_job": (True, ODOO_SCRIPT_CANCEL_HINT),
    "restore_database_job": (
        True,
        "La restauration est interrompue. Le gestionnaire tente de supprimer la base partielle et son filestore ; consulte le journal pour vérifier le nettoyage.",
    ),
    "create_database_job": (
        True,
        "La création est interrompue et la base partiellement créée est supprimée avec son filestore.",
    ),
    "duplicate_database_job": (
        True,
        "La duplication est interrompue et la copie partielle est supprimée avec son filestore.",
    ),
    "drop_database_job": (
        True,
        "Possible tant que la suppression n'a pas commencé dans PostgreSQL ; ensuite elle va à son terme.",
    ),
    "drop_retention_database_job": (
        True,
        "Possible tant que la suppression n'a pas commencé dans PostgreSQL ; ensuite elle va à son terme.",
    ),
    "delete_project_job": (
        True,
        "Possible pendant l'arrêt des conteneurs : le projet est conservé. Le déplacement du dossier ne peut pas être interrompu.",
    ),
    "delete_module_code_job": (
        True,
        "Possible pendant la désinstallation Odoo (modules remis en état). La suppression des fichiers ne peut pas être interrompue.",
    ),
    "repository_modules_job": (True, MODULE_FILES_CANCEL_HINT),
    "restore_module_source_job": (
        False,
        "Le lien du module est remplacé en un instant ; l'arrêter laisserait le module sans version.",
    ),
    "switch_repository_branch_job": (
        True,
        "Possible pendant la récupération depuis le serveur ; le remplacement des fichiers va à son terme.",
    ),
    "import_zip_modules_job": (True, MODULE_FILES_CANCEL_HINT),
    "link_modules_job": (True, MODULE_FILES_CANCEL_HINT),
    "create_project_job": (
        True,
        "La création est interrompue : le projet partiellement créé et ses conteneurs sont retirés (dossier conservé dans la corbeille du gestionnaire).",
    ),
    "install_traefik_job": (True, "Le téléchargement est interrompu ; aucun dossier partiel n'est conservé."),
    "convert_wsl_addon_links_job": (
        True,
        "La conversion s'arrête entre deux liens ; relance-la plus tard pour la terminer.",
    ),
    "install_git_job": (False, "l'installeur Windows ne peut pas être interrompu sans risque."),
    "scan_disk_usage_job": (True, "L'analyse s'arrête ; relance-la quand tu veux."),
    "purge_deleted_projects_job": (
        True,
        "Possible entre deux projets ; un projet en cours de suppression va à son terme.",
    ),
    "restore_deleted_project_job": (False, "déplacement court d'un dossier."),
    "apply_docker_resources_job": (False, "Docker Desktop doit redémarrer jusqu'au bout pour rester utilisable."),
    "database_retention_job": (
        True,
        "Le contrôle s'arrête ; une base en cours de suppression va à son terme, et les conteneurs "
        "démarrés pour le contrôle sont arrêtés.",
    ),
    "purge_manager_folder_job": (
        True,
        "Possible entre deux dossiers ; un dossier en cours de suppression va à son terme.",
    ),
    "remove_docker_images_job": (True, "Possible entre deux images."),
    "prune_docker_build_cache_job": (False, "opération courte de Docker."),
    "start_mailpit_job": (True, "Le téléchargement de l'image s'arrête ; relance l'action pour le reprendre."),
    "stop_mailpit_job": (False, "arrêt court d'un conteneur."),
    "start_mobile_access_job": (True, "Le téléchargement de l'image s'arrête ; relance l'action pour la reprendre."),
    "stop_mobile_access_job": (False, "arrêt court d'un conteneur."),
    "start_offline_test_job": (True, "Le téléchargement de l'image s'arrête ; relance l'action pour la reprendre."),
    "stop_offline_test_job": (False, "arrêt court d'un conteneur."),
    "start_iotbox_job": (True, "La préparation de la box s'arrête ; relance l'action pour la reprendre."),
    "stop_iotbox_job": (False, "arrêt court d'un conteneur."),
    "link_iotbox_job": (True, "La connexion s'arrête ; une installation du module IoT déjà lancée va à son terme."),
    "repair_enterprise_links_job": (False, "opération courte sur les liens de modules."),
    "cancel_missing_module_operations_job": (
        False,
        "modification courte de la base, appliquée en une seule transaction.",
    ),
    "restore_module_update_exclusions_job": (
        False,
        "modification courte de la base, appliquée en une seule transaction.",
    ),
}


def refresh_after_job():
    """Une action a pu démarrer ou arrêter des conteneurs, créer ou supprimer des bases."""
    invalidate_overview_databases()
    invalidate_overview_odoo_servers()
    EVENT_DOCKER_REFRESH.set()
    EVENT_WAKE.set()


# Durée habituelle, en secondes, des actions qui ne découpent pas elles-mêmes leur barre
# d'avancement : sans mesure, elle règle sa vitesse. Les autres actions durent 30 s par défaut.
JOB_EXPECTED_DURATIONS = {
    "start_project_job": 40,
    "stop_project_job": 15,
    "set_offline_job": 5,
    "set_online_job": 5,
    "update_project_job": 60,
    "update_all_projects_job": 180,
    "neutralize_database_job": 60,
    "regenerate_assets_job": 60,
    "reset_all_translations_job": 180,
    "drop_database_job": 20,
    "delete_project_job": 30,
    "repository_modules_job": 60,
    "switch_repository_branch_job": 60,
    "install_traefik_job": 60,
    "install_git_job": 120,
    "start_mailpit_job": 40,
    "stop_mailpit_job": 10,
    "start_mobile_access_job": 15,
    "stop_mobile_access_job": 5,
    "start_offline_test_job": 15,
    "stop_offline_test_job": 5,
    "start_iotbox_job": 30,
    "stop_iotbox_job": 10,
    "link_iotbox_job": 90,
    "purge_deleted_projects_job": 60,
    "database_retention_job": 60,
    "remove_docker_images_job": 60,
    "convert_wsl_addon_links_job": 60,
    "apply_docker_resources_job": 120,
}


# Les fonctions sont relues à chaque appel : un test peut remplacer record_manager_error dans ce module.
job_queue.configure(
    cancel_policies=JOB_CANCEL_POLICIES,
    expected_durations=JOB_EXPECTED_DURATIONS,
    record_error=lambda *args, **kwargs: record_manager_error(*args, **kwargs),
    on_finished=lambda: refresh_after_job(),
)


def terminate_active_subprocesses(wait_seconds=0.5):
    with ACTIVE_PROCESSES_LOCK:
        processes = list(ACTIVE_PROCESSES)
    for process in processes:
        if process.poll() is None:
            try:
                process.terminate()
            except OSError:
                pass
    deadline = time.monotonic() + wait_seconds
    for process in processes:
        remaining = max(0, deadline - time.monotonic())
        if process.poll() is None:
            try:
                process.wait(timeout=remaining)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    process.kill()
                except OSError:
                    pass


def run_stream(job, args, cwd=None):
    cwd = cwd or WORKSPACE
    command = [str(argument) for argument in args]
    process_cwd = Path(cwd)
    if platform_id() == "windows" and command_uses_wsl(command):
        command = wsl_command_with_cwd(command, process_cwd, SETTINGS, WORKSPACE)
        process_cwd = Path.home()
    elif not process_cwd.is_dir():
        raise RuntimeError(f"Dossier de travail introuvable: {process_cwd}")
    job_control.checkpoint()
    job.add("$ " + " ".join(command))
    process = subprocess.Popen(
        command,
        cwd=str(process_cwd),
        env=command_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **hidden_process_kwargs(),
    )
    with ACTIVE_PROCESSES_LOCK:
        ACTIVE_PROCESSES.add(process)
    job_control.track_process(process)
    try:
        assert process.stdout is not None
        for line in process.stdout:
            job.add(line)
        code = process.wait()
    except BaseException:
        process.kill()
        process.wait()
        raise
    finally:
        job_control.untrack_process(process)
        if process.stdout is not None:
            process.stdout.close()
        with ACTIVE_PROCESSES_LOCK:
            ACTIVE_PROCESSES.discard(process)
    job.add(f"Code retour: {code}")
    job_control.checkpoint()
    if code != 0 and job.status == "running":
        job.status = "error"
    return code


def available_update_modules(project, db_name, states=None, available_names=None, excluded_names=None):
    states = states if states is not None else installed_modules(project, db_name)
    available_names = available_names if available_names is not None else {path.name for path in module_dirs(project)}
    excluded_names = set(excluded_names or ())
    return sorted(
        name
        for name, state in states.items()
        if name in available_names and name not in excluded_names and state.get("state") in {"installed", "to upgrade"}
    )


def active_local_module_exceptions(project, db_name, states=None, available_names=None):
    states = states if states is not None else installed_modules(project, db_name)
    configured = ignored_missing_modules(project, db_name)
    return sorted(name for name in configured if states.get(name, {}).get("state") == "installed")


def cancel_missing_module_operations_job(job, project, db_name, modules):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    requested = module_name_list(modules)

    if container_status(f"postgresql-{project}") != "running":
        project_service().start_project(project, log=job.add)

    states = installed_modules(project, db_name)
    if not states:
        raise RuntimeError(f"Impossible de lire les modules de {db_name}.")

    available_names = {path.name for path in module_dirs(project)}
    dependency_lines = db_query_lines(
        project,
        db_name,
        "select m.name || '|' || d.name "
        "from ir_module_module_dependency d "
        "join ir_module_module m on m.id = d.module_id "
        "where m.state in ('installed','to install','to upgrade','to remove') "
        "order by m.name,d.name;",
    )
    dependencies = []
    for line in dependency_lines:
        dependent, separator, dependency = line.partition("|")
        if separator:
            dependencies.append((dependent, dependency))

    candidates, invalid, automatic_exclusions = local_ignore_plan(
        states,
        available_names,
        requested,
        dependencies,
        already_excluded=ignored_missing_modules(project, db_name),
    )
    if invalid:
        raise RuntimeError("Ces modules ne sont pas des opérations en attente avec code absent: " + ", ".join(invalid))
    reset_modules = sorted(
        set(candidates)
        | {name for name in automatic_exclusions if states.get(name, {}).get("state") in TRANSIENT_MODULE_STATES}
    )
    quoted = ",".join(database_restore.sql_literal(name) for name in reset_modules)
    query = (
        "begin; "
        "lock table ir_module_module in row exclusive mode; "
        "update ir_module_module "
        "set state = case when state = 'to install' then 'uninstalled' else 'installed' end "
        f"where name in ({quoted}) and state in ('to install','to upgrade','to remove') "
        "returning name; "
        "select name || '|' || state from ir_module_module "
        f"where name in ({quoted}) and state in ('installed','uninstalled') order by name; "
        "commit;"
    )
    changed_lines = db_query_lines(project, db_name, query)
    changed = {}
    for line in changed_lines:
        name, separator, state = line.partition("|")
        if separator and name in reset_modules:
            changed[name] = state
    if set(changed) != set(reset_modules):
        missing = sorted(set(reset_modules) - set(changed))
        raise RuntimeError("La base n'a pas confirmé la modification de: " + ", ".join(missing))

    retained = sorted(
        {name for name, state in changed.items() if state == "installed"}
        | {name for name in automatic_exclusions if states.get(name, {}).get("state") == "installed"}
    )
    if retained:
        remember_ignored_missing_modules(project, db_name, retained)

    job.add("Opérations annulées pour les modules dont le code est absent:")
    for name in candidates:
        job.add(f"- {name}: {states[name].get('state')} -> {changed[name]}")
    if automatic_exclusions:
        job.add("Dépendants exclus automatiquement de cette mise à jour locale:")
        for name in automatic_exclusions:
            previous = states.get(name, {}).get("state", "inconnu")
            current = changed.get(name, previous)
            job.add(f"- {name}: {previous} -> {current}")
    job.add("Aucune donnée métier, table ou pièce jointe n'a été supprimée.")
    job.add("Les prochaines mises à jour utiliseront uniquement les modules non exclus dont le code est disponible.")


def restore_module_update_exclusions_job(job, project, db_name, modules):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    requested = module_name_list(modules)
    configured = ignored_missing_modules(project, db_name)
    invalid = sorted(set(requested) - configured)
    if invalid:
        raise RuntimeError("Ces modules ne sont pas exclus localement: " + ", ".join(invalid))

    quoted = ",".join(f"'{name}'" for name in requested)
    query = (
        "begin; "
        "lock table ir_module_module in row exclusive mode; "
        "update ir_module_module set state = 'to upgrade' "
        f"where name in ({quoted}) and state = 'installed' "
        "returning name || '|' || state; "
        "commit;"
    )
    changed_lines = db_query_lines(project, db_name, query)
    changed = {
        name
        for line in changed_lines
        for name, separator, state in [line.partition("|")]
        if separator and state == "to upgrade" and name in requested
    }
    if changed != set(requested):
        missing = sorted(set(requested) - changed)
        raise RuntimeError("La base n'a pas confirmé la réactivation de: " + ", ".join(missing))

    forget_ignored_missing_modules(project, db_name, requested)
    job.add("Modules réactivés pour la prochaine mise à jour:")
    for name in sorted(changed):
        job.add(f"- {name}: installed -> to upgrade")
    job.add("Si leur code est absent, le diagnostic les signalera de nouveau avant la mise à jour.")


def legacy_workspace_path():
    """Ancien dossier de projets Windows, vu depuis la distribution.

    L'application le transmet au lancement (ODOO_MANAGER_LEGACY_WORKSPACE) ; un réglage
    explicite l'emporte.
    """
    configured = str(getattr(SETTINGS, "legacy_workspace", "") or "").strip()
    configured = configured or os.environ.get("ODOO_MANAGER_LEGACY_WORKSPACE", "").strip()
    return Path(configured) if configured else None


def migration_snapshot():
    """Projets restés sur le disque Windows, proposés à la migration."""
    source = legacy_workspace_path()
    if not source or not safe_path_is_dir(source):
        return {"available": False, "source": str(source or ""), "projects": [], "dismissed": False}
    # Lus une fois pour tout l'instantané : un `docker ps` par projet coûterait une seconde.
    states = migration_container_states()
    return {
        "available": True,
        "source": str(source),
        "dismissed": bool(getattr(SETTINGS, "migration_banner_dismissed", False)),
        "projects": migration_candidates(
            source,
            WORKSPACE,
            migration_privileges(),
            container_state=lambda project: container_state_of(states, project),
        ),
    }


def migration_container_states():
    """Conteneurs connus des deux moteurs, ou None si aucun ne répond.

    Le moteur d'origine fait foi pour ces projets : ils tournaient sous Docker Desktop, que
    le moteur de la distribution ne voit pas. Sans lui, un conteneur tué laissait son
    `postmaster.pid` derrière lui et le projet restait marqué « en cours d'exécution ».
    """
    local = container_states_via_api()
    if local is None:
        code, output = run_capture(
            docker_command(SETTINGS, "ps", "-a", "--format", "{{.Names}}|{{.State}}"),
            timeout=8,
        )
        local = {} if code == 0 else None
        for line in output.splitlines() if code == 0 else []:
            name, separator, state = line.partition("|")
            if separator:
                local[name.strip()] = state.strip() or CONTAINER_ABSENT
    legacy = legacy_engine_states(migration_privileges())
    if local is None and not legacy:
        return None
    states = dict(local or {})
    states.update(legacy)
    return states


def migration_privileges():
    """sudo sous Linux : la base du projet appartient à l'uid PostgreSQL du conteneur."""
    return privileged_prefix() if platform_id() == "linux" else []


def migrate_project_job(job, project, force=False):
    """Copie un projet du disque Windows vers l'environnement Linux, sans toucher à l'original.

    `force` ne passe outre qu'un verrou que personne n'a pu confirmer : un conteneur que le
    moteur dit en cours d'exécution refuse la copie, forcée ou non.
    """
    source_root = legacy_workspace_path()
    if not source_root:
        raise RuntimeError("Aucun ancien dossier de projets n'est connu.")
    source = source_root / project
    if not is_project_directory(source):
        raise ValueError(f"{project} n'est pas un projet Odoo dans {source_root}.")
    prefix = migration_privileges()
    states = migration_container_states()
    stopped, confirmed = project_status(source, prefix, container_state=lambda name: container_state_of(states, name))
    if not stopped and confirmed:
        raise RuntimeError(
            f"{project} tourne encore : arrête-le dans l'ancienne application avant de le migrer, "
            "sinon sa base serait copiée dans un état incohérent."
        )
    if not stopped and not force:
        raise RuntimeError(
            f"Le verrou PostgreSQL de {project} est encore là et aucun moteur Docker joignable ne "
            "connaît ses conteneurs. Vérifie qu'il est bien arrêté, puis relance la migration."
        )
    if not stopped:
        job.add(f"Verrou PostgreSQL présent mais non confirmé : migration de {project} demandée malgré tout.")
    destination = WORKSPACE / project

    job_progress.span("Mesure du projet", end=5, expected=30)
    job.add(f"Mesure de {project}...")
    # Lue une seule fois : elle sert à la mesure puis au contrôle de la copie.
    source_listing = list_tree(source, prefix) if prefix else None
    measured = measure_project(source, prefix, listing=source_listing)
    job.add(f"{measured['files']} fichiers, {measured['bytes'] / (1024**3):.1f} Go à copier.")
    free = shutil.disk_usage(WORKSPACE).free
    if free < measured["bytes"] * 1.1:
        raise RuntimeError("Espace disque insuffisant dans l'environnement Linux pour cette copie.")

    def report(copied, total):
        job_progress.measure(copied, total or measured["files"])

    job_progress.span("Copie du projet", end=88, expected=300)

    try:
        if prefix:
            copy_project_privileged(
                source, destination, prefix, log=job.add, progress=report, total_files=measured["files"]
            )
        else:
            copy_project(source, destination, log=job.add, progress=report, total_files=measured["files"])
    except Exception:
        # Une copie interrompue ne doit pas laisser un demi-projet dans la liste.
        if prefix:
            subprocess.run([*prefix, "rm", "-rf", "--", str(destination)], check=False, timeout=600)
        else:
            shutil.rmtree(destination, ignore_errors=True)
        raise

    job_progress.span("Contrôle de la copie", end=99, expected=60)
    job.add("Contrôle de la copie...")
    comparison = compare_projects(source, destination, prefix, source_listing=source_listing)
    if not comparison["identical"]:
        job.add(
            f"{comparison['missing_count']} fichier(s) manquant(s), "
            f"{comparison['different_links_count']} lien(s) différent(s)."
        )
        raise RuntimeError("La copie ne correspond pas à l'original : le projet migré a été conservé pour inspection.")
    clear_project_module_cache(project)
    invalidate_overview_databases(project)
    job.add(f"{project} est migré. L'original reste dans {source_root} : supprime-le quand tu l'auras vérifié.")
    return {"project": project, "files": comparison["copied_files"], "source": str(source)}


def cleanup_staging_job(job):
    """Supprime les dossiers de créations interrompues, jamais un projet."""
    entries = abandoned_staging_entries(WORKSPACE)
    if not entries:
        job.add("Aucun dossier de préparation à nettoyer.")
        return {"removed": 0}

    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    free_before = shutil.disk_usage(WORKSPACE).free
    removed = 0
    for entry in entries:
        path = Path(entry["path"])
        job.add(f"Suppression de {path.name}...")
        creator.cleanup_staging_path(path, log=job.add)
        if path.exists():
            job.add(f"{path.name} n'a pas pu être supprimé.")
            continue
        removed += 1
    freed = max(0, shutil.disk_usage(WORKSPACE).free - free_before)
    job.add(f"{removed} dossier(s) supprimé(s), {freed / (1024**3):.1f} Go libérés.")
    return {"removed": removed, "freed_bytes": freed}


def install_traefik_job(job):
    status = docker_status(SETTINGS)
    if not status["running"]:
        raise RuntimeError("Docker doit être installé et démarré avant l'installation de Traefik.")
    # Même résolution que ProjectService.git : sous Windows, Git peut n'exister que dans WSL.
    git_runtime = preferred_git_runtime()
    git_probe_cwd = Path.home() if git_runtime["kind"] == "wsl" else (WORKSPACE if WORKSPACE.exists() else ROOT)
    git_code, git_output = run_capture([*git_runtime["command"], "--version"], cwd=git_probe_cwd, timeout=8)
    if git_code != 0:
        raise RuntimeError(
            "Git est introuvable, côté Windows comme dans WSL. Utilise le bouton Installer dans l'étape Git."
            if platform_id() == "windows"
            else "Git doit être installé avant Traefik. Utilise le bouton Installer dans l'étape Git."
        )
    job.add(git_output.splitlines()[0] if git_output else "Git détecté.")
    job.add(f"Git utilisé : {git_runtime['label']}.")
    try:
        project_service().install_traefik(TRAEFIK_REPO, log=job.add)
    finally:
        invalidate_traefik_detection()


def start_mailpit_job(job):
    docker = docker_status(SETTINGS)
    if not docker["running"]:
        raise RuntimeError("Docker doit être démarré pour lancer Mailpit.")
    code, _output = run_capture(docker_command(SETTINGS, "network", "inspect", TRAEFIK_NETWORK), timeout=10)
    if code != 0:
        raise RuntimeError(f"Le réseau {TRAEFIK_NETWORK} est introuvable : installe et démarre Traefik d'abord.")
    state = container_status(mailpit.MAILPIT_CONTAINER)
    if state == "running":
        job.add("Mailpit est déjà démarré.")
        return
    if state == "absent":
        job.add(f"Installation de Mailpit ({mailpit.MAILPIT_IMAGE})...")
        if run_stream(job, docker_command(SETTINGS, "pull", mailpit.MAILPIT_PINNED_IMAGE)) != 0:
            raise RuntimeError("Docker n'a pas pu télécharger Mailpit.")
        if run_stream(job, docker_command(SETTINGS, "tag", mailpit.MAILPIT_PINNED_IMAGE, mailpit.MAILPIT_IMAGE)) != 0:
            raise RuntimeError("Docker n'a pas pu préparer l'image de Mailpit.")
        command = docker_command(SETTINGS, *mailpit.run_arguments(TRAEFIK_NETWORK))
    else:
        job.add("Démarrage de Mailpit...")
        command = docker_command(SETTINGS, "start", mailpit.MAILPIT_CONTAINER)
    if run_stream(job, command) != 0:
        raise RuntimeError("Docker n'a pas pu démarrer Mailpit.")
    job.add(f"Mailpit est disponible sur http://{mailpit.MAILPIT_HOST}/ (SMTP : {mailpit.MAILPIT_CONTAINER}:1025).")
    job.add("Les bases neutralisées y envoient leurs e-mails ; relance « Neutraliser et contrôler » sur une base")
    job.add("neutralisée avant cette version pour rediriger ses e-mails vers Mailpit.")


def stop_mailpit_job(job):
    if container_status(mailpit.MAILPIT_CONTAINER) != "running":
        job.add("Mailpit est déjà arrêté.")
        return
    if run_stream(job, docker_command(SETTINGS, "stop", mailpit.MAILPIT_CONTAINER)) != 0:
        raise RuntimeError("Docker n'a pas pu arrêter Mailpit.")


def start_mobile_access_job(job, project):
    project = validate_project(project)
    if not docker_status(SETTINGS)["running"]:
        raise RuntimeError("Docker doit être démarré pour ouvrir l'accès mobile.")
    if container_status(f"odoo-{project}") != "running":
        raise RuntimeError(f"Démarre {project} avant d'ouvrir l'accès mobile.")
    # Sous WSL, c'est l'adresse de la VM : l'application Windows la relaie depuis son Wi-Fi (electron/lan-relay.cjs).
    ip = iot_box.local_ip()
    if not ip:
        raise RuntimeError("Ce poste n'est relié à aucun réseau : connecte-le au Wi-Fi, puis réessaie.")
    url = mobile_access.access_url(ip)
    port = mobile_access.MOBILE_PORT
    state = container_status(mobile_access.MOBILE_CONTAINER)
    # Un relais d'une version précédente (sans filtre de la gestion des bases) est refait.
    if state == "running" and mobile_access_owner() == (project, url, mobile_access.RECIPE):
        job.add(f"L'accès mobile est déjà ouvert sur {url}")
        return
    if (
        state != "absent"
        and run_stream(job, docker_command(SETTINGS, "rm", "--force", mobile_access.MOBILE_CONTAINER)) != 0
    ):
        raise RuntimeError("Docker n'a pas pu fermer l'accès mobile précédent.")
    # Sur l'adresse publiée : un programme qui n'écoute qu'en local sur ce port ne gêne pas.
    if host_port_in_use(port, host=ip):
        raise RuntimeError(f"Le port {port} est déjà utilisé sur ce poste : ferme le programme qui l'occupe.")
    job.add(f"Ouverture de {project} aux appareils du même Wi-Fi...")
    command = docker_command(SETTINGS, *mobile_access.run_arguments(project, ip, TRAEFIK_NETWORK))
    if run_stream(job, command) != 0:
        raise RuntimeError("Docker n'a pas pu ouvrir l'accès mobile.")
    job.add(f"Odoo est ouvert sur {url}")
    job.add("Les échanges ne sont pas chiffrés : n'ouvre cet accès que sur un Wi-Fi de confiance et ferme-le ensuite.")


def stop_mobile_access_job(job):
    if container_status(mobile_access.MOBILE_CONTAINER) == "absent":
        job.add("L'accès mobile est déjà fermé.")
        return
    if run_stream(job, docker_command(SETTINGS, "rm", "--force", mobile_access.MOBILE_CONTAINER)) != 0:
        raise RuntimeError("Docker n'a pas pu fermer l'accès mobile.")


def start_offline_test_job(job, project):
    project = validate_project(project)
    if not docker_status(SETTINGS)["running"]:
        raise RuntimeError("Docker doit être démarré pour ouvrir l'adresse de test.")
    if container_status(f"odoo-{project}") != "running":
        raise RuntimeError(f"Démarre {project} avant d'ouvrir l'adresse de test.")
    name, port = mobile_access.OFFLINE_CONTAINER, mobile_access.OFFLINE_PORT
    state = container_status(name)
    if state == "running" and mobile_access_owner(name) == (project, mobile_access.OFFLINE_URL, mobile_access.RECIPE):
        job.add(f"L'adresse de test est déjà ouverte : {mobile_access.OFFLINE_URL}")
        return
    if state != "absent" and run_stream(job, docker_command(SETTINGS, "rm", "--force", name)) != 0:
        raise RuntimeError("Docker n'a pas pu fermer l'adresse de test précédente.")
    if host_port_in_use(port, host=mobile_access.OFFLINE_HOST):
        raise RuntimeError(f"Le port {port} est déjà utilisé sur ce poste : ferme le programme qui l'occupe.")
    command = docker_command(
        SETTINGS,
        *mobile_access.run_arguments(
            project, mobile_access.OFFLINE_HOST, TRAEFIK_NETWORK, name, port, mobile_access.OFFLINE_URL
        ),
    )
    if run_stream(job, command) != 0:
        raise RuntimeError("Docker n'a pas pu ouvrir l'adresse de test.")
    job.add(
        f"Odoo est ouvert sur {mobile_access.OFFLINE_URL} : connecte-toi et ouvre les écrans à tester, "
        "puis utilise Passer hors ligne. Hors ligne, seuls les écrans déjà ouverts restent consultables."
    )


def stop_offline_test_job(job):
    name = mobile_access.OFFLINE_CONTAINER
    if container_status(name) != "absent" and run_stream(job, docker_command(SETTINGS, "rm", "--force", name)) != 0:
        raise RuntimeError("Docker n'a pas pu fermer l'adresse de test.")


def project_relays(project, states):
    """Relais (adresse de test, accès mobile) ouverts pour ce projet et dans l'un de ces états Docker."""
    names = (mobile_access.OFFLINE_CONTAINER, mobile_access.MOBILE_CONTAINER)
    return [name for name in names if container_status(name) in states and mobile_access_owner(name)[0] == project]


def set_offline_job(job, project):
    """Vraie coupure réseau pour les pages ouvertes via les relais ; Odoo et ses bases restent démarrés."""
    project = validate_project(project)
    relays = project_relays(project, {"running"})
    if not relays:
        raise RuntimeError("Ouvre d'abord l'adresse de test, et ouvre Odoo dessus.")
    if run_stream(job, docker_command(SETTINGS, "stop", "--time", "0", *relays)) != 0:
        raise RuntimeError("Docker n'a pas pu couper l'accès à Odoo.")
    # Odoo ne voit la coupure qu'à sa prochaine demande au serveur : rien ne change à l'écran avant un clic.
    job.add(
        "Les pages ouvertes sur l'adresse de test (et sur mobile) n'ont plus de réseau. Odoo reste démarré. "
        "Dans Odoo, clique sur un menu ou une fiche : le bandeau « Travail hors ligne » apparaît (Odoo 20 et plus ; "
        "avant, seule la caisse a un mode hors ligne)."
    )


def set_online_job(job, project):
    project = validate_project(project)
    relays = project_relays(project, {"exited", "created"})
    if not relays:
        job.add("Rien à rétablir : l'adresse de test n'est pas coupée.")
        return
    if run_stream(job, docker_command(SETTINGS, "start", *relays)) != 0:
        raise RuntimeError("Docker n'a pas pu rétablir l'accès à Odoo.")


def start_iotbox_job(job, project):
    global IOTBOX_OWNER
    project = validate_project(project)
    version = project_odoo_version(project)
    reason = iot_box.unsupported_reason(version)
    if reason:
        raise RuntimeError(reason)
    if not safe_path_exists(WORKSPACE / project / "odoo" / "odoo" / "odoo-bin"):
        raise RuntimeError(f"Le code Odoo de {project} est introuvable : l'IoT Box ne peut pas démarrer.")
    if not docker_status(SETTINGS)["running"]:
        raise RuntimeError("Docker doit être démarré pour lancer l'IoT Box.")
    code, _output = run_capture(docker_command(SETTINGS, "network", "inspect", TRAEFIK_NETWORK), timeout=10)
    if code != 0:
        raise RuntimeError(f"Le réseau {TRAEFIK_NETWORK} est introuvable : installe et démarre Traefik d'abord.")

    state = container_status(iot_box.IOTBOX_CONTAINER)
    lan, terminal_port = iotbox_network(state)
    if state != "absent" and iotbox_owner(state) == (project, version, iot_box.box_recipe(lan, terminal_port)):
        if state == "running":
            job.add(f"L'IoT Box tourne déjà avec {project} (Odoo {version}).")
            return
        job.add("Démarrage de l'IoT Box...")
        if run_stream(job, docker_command(SETTINGS, "start", iot_box.IOTBOX_CONTAINER)) != 0:
            raise RuntimeError("Docker n'a pas pu démarrer l'IoT Box.")
        job.add(f"L'IoT Box est disponible sur http://{iot_box.IOTBOX_HOST}/.")
        return

    code, recipe = run_capture(
        docker_command(
            SETTINGS,
            "image",
            "inspect",
            "--format",
            f'{{{{index .Config.Labels "{iot_box.IOTBOX_RECIPE_LABEL}"}}}}',
            iot_box.image_tag(version),
        ),
        timeout=10,
        stdout_only=True,
    )
    if code != 0 or recipe.strip() != iot_box.RECIPE_DIGEST:
        job.add(f"Préparation de l'IoT Box pour Odoo {version} (quelques minutes la première fois)...")
        context = iot_box.write_build_context(SETTINGS_STORE.path.parent / "iotbox-build")
        if run_stream(job, docker_command(SETTINGS, *iot_box.build_arguments(version)), cwd=context) != 0:
            raise RuntimeError("Docker n'a pas pu préparer l'IoT Box.")

    if state != "absent":
        # Une seule box à la fois : celle d'un autre projet ou d'une autre version est remplacée, son volume reste.
        job.add("Remplacement de l'IoT Box précédente...")
        IOTBOX_OWNER = None
        if run_stream(job, docker_command(SETTINGS, "rm", "--force", iot_box.IOTBOX_CONTAINER)) != 0:
            raise RuntimeError("Docker n'a pas pu retirer l'IoT Box précédente.")
    job.add(f"Démarrage de l'IoT Box avec le code Odoo {version} de {project}...")
    IOTBOX_OWNER = None
    command = docker_command(SETTINGS, *iot_box.run_arguments(project, version, TRAEFIK_NETWORK, lan, terminal_port))
    if run_stream(job, command, cwd=WORKSPACE / project) != 0:
        raise RuntimeError("Docker n'a pas pu démarrer l'IoT Box.")
    job.add(f"L'IoT Box est disponible sur http://{iot_box.IOTBOX_HOST}/.")
    job.add("Les appareils USB ne sont pas visibles depuis la box : utilise des appareils reliés au réseau.")
    port = iot_box.IOTBOX_TERMINAL_PORT
    if terminal_port:
        job.add(f"Terminaux de paiement Ingenico : indique-leur l'adresse {iot_box.local_ip()}, port {port}.")
    else:
        job.add(f"Le port {port} est déjà pris sur cette machine : les terminaux de paiement Ingenico ne joindront pas")
        job.add("la box. Libère-le puis redémarre l'IoT Box.")


def iotbox_failure(job, message, detail=""):
    """Erreur à lever, après avoir mis dans l'activité ce que la box a écrit : sans cela, rien à diagnostiquer."""
    _code, logs = run_capture(docker_command(SETTINGS, "logs", "--tail", "30", iot_box.IOTBOX_CONTAINER), timeout=15)
    for line in f"{logs}\n{detail}".splitlines():
        job.add(line)
    return RuntimeError(message)


def connect_iotbox(job, version, pairing):
    """Envoie le jeton à la box, qui peut mettre plusieurs minutes à démarrer sur une machine lente."""
    deadline = time.monotonic() + IOTBOX_START_SECONDS
    told_slow = False
    detail = ""
    while time.monotonic() < deadline:
        if container_status(iot_box.IOTBOX_CONTAINER) != "running":
            raise iotbox_failure(job, "L'IoT Box s'est arrêtée pendant son démarrage. Voir son journal ci-dessus.")
        code, output = run_capture(docker_command(SETTINGS, *iot_box.connect_command(version, pairing)), timeout=30)
        detail = iot_box.connect_failure(output) if code == 0 else output
        if code == 0 and not detail:
            return
        if not told_slow and deadline - time.monotonic() < IOTBOX_START_SECONDS - 30:
            told_slow = True
            job.add("L'IoT Box démarre encore, cela peut prendre quelques minutes...")
        time.sleep(2)
    raise iotbox_failure(job, "L'IoT Box ne répond toujours pas après 5 minutes. Voir son journal ci-dessus.", detail)


def link_iotbox_job(job, project, db_name):
    """Relie la box à une base, comme l'assistant « Connecter une IoT Box » d'Odoo, sans passer par sa page."""
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    version = project_odoo_version(project)
    reason = iot_box.unsupported_reason(version)
    if reason:
        raise RuntimeError(reason)
    if container_status(f"odoo-{project}") != "running":
        raise RuntimeError(f"Démarre d'abord {project} : la box se relie à une base allumée.")

    if installed_modules(project, db_name).get("iot", {}).get("state") != "installed":
        job.add(f"Installation de l'application IoT dans {db_name}...")
        module_command_job(job, "--install-module", project, db_name, "iot")
    state = container_status(iot_box.IOTBOX_CONTAINER)
    wanted = iot_box.box_recipe(*iotbox_network(state))
    if state != "running" or iotbox_owner(state) != (project, version, wanted):
        start_iotbox_job(job, project)

    code, output = psql_capture(
        project,
        "select key, value from ir_config_parameter where key in ('database.uuid', 'database.enterprise_code');",
        db_name,
    )
    if code != 0:
        raise RuntimeError(f"Impossible de lire la base {db_name}.")
    parameters = dict(line.split("|", 1) for line in output.splitlines() if "|" in line)
    # Même jeton que celui de l'assistant d'Odoo : la base le reconnaît quand la box se présente.
    token = secrets.token_hex(16)
    code, output = psql_capture(project, iot_box.store_token_sql(version, token), db_name)
    if code != 0:
        raise RuntimeError(f"Impossible de préparer la connexion dans {db_name} : {output[-300:]}")

    pairing = iot_box.pairing_token(
        project, db_name, token, parameters.get("database.uuid", ""), parameters.get("database.enterprise_code", "")
    )
    job.add(f"Connexion de l'IoT Box à {db_name}...")
    connect_iotbox(job, version, pairing)

    # La box se présente sous son numéro de série (19, 20) ou son adresse MAC (17, 18) ; son « ip » dans Odoo devient
    # le nom de son certificat dès qu'elle en a un.
    _code, mac = run_capture(
        docker_command(
            SETTINGS,
            "inspect",
            "--format",
            "{{range .NetworkSettings.Networks}}{{.MacAddress}}{{end}}",
            iot_box.IOTBOX_CONTAINER,
        ),
        timeout=10,
        stdout_only=True,
    )
    _code, serial = run_capture(
        docker_command(SETTINGS, "exec", iot_box.IOTBOX_CONTAINER, "cat", "/home/pi/serial-number"),
        timeout=10,
        stdout_only=True,
    )
    identifiers = iot_box.box_identifiers(mac, serial)
    job.add("Attente de la box dans Odoo...")
    deadline = time.monotonic() + IOTBOX_START_SECONDS
    while time.monotonic() < deadline:  # la box redémarre puis se présente à la base
        time.sleep(2)
        code, name = psql_capture(
            project, f"select name from iot_box where identifier in ({identifiers}) limit 1;", db_name
        )
        if code == 0 and name.strip():
            job.add(f"L'IoT Box est reliée à {db_name} : elle apparaît dans Odoo sous « {name.strip()} » (app IoT).")
            job.add("Les imprimantes du réseau y apparaissent en quelques minutes, si elles sont allumées.")
            return
    raise iotbox_failure(
        job, f"La box n'apparaît pas dans {db_name} après 5 minutes. Ouvre la page de l'IoT Box pour voir son état."
    )


def stop_iotbox_job(job):
    if container_status(iot_box.IOTBOX_CONTAINER) != "running":
        job.add("L'IoT Box est déjà arrêtée.")
        return
    if run_stream(job, docker_command(SETTINGS, "stop", iot_box.IOTBOX_CONTAINER)) != 0:
        raise RuntimeError("Docker n'a pas pu arrêter l'IoT Box.")


def start_project_job(job, project):
    project = validate_project(project)
    try:
        project_service().start_project(project, log=job.add)
    finally:
        invalidate_traefik_detection()


def set_pip_requirements_job(job, project, text):
    project = validate_project(project)
    project_service().set_project_pip_requirements(project, text, log=job.add)


def set_python_version_job(job, project, version):
    project = validate_project(project)
    project_service().set_python_version(project, version, log=job.add)


def update_project_job(job, project):
    project = validate_project(project)
    project_service().update_project(project, log=job.add)
    clear_project_module_cache(project)


def update_all_projects_job(job):
    projects = project_dirs()
    project_service().update_all_projects(log=job.add)
    for project in projects:
        clear_project_module_cache(project)


def neutralize_database_job(job, project, db_name):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    if db_name not in list_databases_for(project):
        raise ValueError("La base Odoo sélectionnée n'existe plus dans PostgreSQL.")
    project_service().run_odoo_neutralize_command(project, db_name, log=job.add)


def validate_admin_password(password):
    password = str(password or "")
    if not password.strip():
        raise ValueError("Saisis le nouveau mot de passe administrateur.")
    if len(password) > 128:
        raise ValueError("Le mot de passe administrateur ne doit pas dépasser 128 caractères.")
    if any(ord(char) < 32 for char in password):
        raise ValueError("Le mot de passe administrateur contient des caractères non autorisés.")
    return password


def existing_odoo_database(project, db_name):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    if db_name not in list_databases_for(project):
        raise ValueError("La base Odoo sélectionnée n'existe plus dans PostgreSQL.")
    return project, db_name


def reset_module_translations_job(job, project, db_name, modules):
    module_command_job(job, "--update-module", project, db_name, modules, overwrite_translations=True)


def regenerate_assets_job(job, project, db_name):
    project, db_name = existing_odoo_database(project, db_name)
    project_service().run_odoo_regenerate_assets(project, db_name, log=job.add)


ODOO_LANGUAGE_CODE_RE = re.compile(r"^[a-z]{2,3}(?:_[A-Z]{2})?(?:@[a-z]+)?$")


def validate_language_codes(value):
    codes = list(dict.fromkeys(code.strip() for code in str(value or "").split(",") if code.strip()))
    invalid = [code for code in codes if not ODOO_LANGUAGE_CODE_RE.fullmatch(code)]
    if invalid:
        raise ValueError("Code(s) de langue invalide(s) : " + ", ".join(invalid))
    return codes


def installed_languages(project, db_name):
    lines = db_query_lines(project, db_name, "select code, name from res_lang where active order by name;")
    return [{"code": code, "name": name} for code, _, name in (line.partition("|") for line in lines)]


def reset_all_translations_job(job, project, db_name, languages):
    project, db_name = existing_odoo_database(project, db_name)
    project_service().run_odoo_reset_all_translations(
        project,
        db_name,
        validate_language_codes(languages),
        log=job.add,
    )


def reset_admin_password_job(job, project, db_name, password):
    project, db_name = existing_odoo_database(project, db_name)
    project_service().run_odoo_reset_admin_password(project, db_name, validate_admin_password(password), log=job.add)


TEST_USER_LOGIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}$")


def validate_test_user_login(login):
    login = str(login or "").strip()
    if not login:
        raise ValueError("Saisis l'identifiant de l'utilisateur de recette.")
    if not TEST_USER_LOGIN_RE.fullmatch(login):
        raise ValueError(
            "L'identifiant de recette accepte lettres, chiffres et . _ @ + -, sans espace, 64 caractères au plus."
        )
    if login.lower() in {"admin", "__system__"}:
        raise ValueError("Cet identifiant est réservé à l'administrateur : choisis-en un autre.")
    return login


def create_test_user_job(job, project, db_name, login, with_settings=False):
    project, db_name = existing_odoo_database(project, db_name)
    project_service().run_odoo_create_test_user(
        project, db_name, validate_test_user_login(login), with_settings=bool(with_settings), log=job.add
    )


def fix_expired_database_job(job, project, db_name):
    project, db_name = existing_odoo_database(project, db_name)
    project_service().run_odoo_fix_expired_database(project, db_name, log=job.add)


def local_odoo_connection(url, timeout):
    """Connexion HTTP vers une instance locale, servie par Traefik sur la boucle locale.

    Windows ne résout pas les sous-domaines de .localhost (getaddrinfo, erreur 11001),
    contrairement aux navigateurs, à macOS et à Linux : on se connecte à 127.0.0.1 en
    gardant le nom d'hôte dans l'en-tête Host, comme la sonde de disponibilité d'Odoo.
    Retourne (connexion, chemin, en-tête Host).
    """
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname
    if parsed.scheme not in {"http", "https"} or not host:
        raise RuntimeError(f"URL Odoo invalide : {url}")
    connect_host = host if host in {"127.0.0.1", "localhost", "::1"} else "127.0.0.1"
    connection_type = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(connect_host, parsed.port, timeout=timeout)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    host_header = host if parsed.port in {None, 80, 443} else f"{host}:{parsed.port}"
    return connection, target, host_header


def post_form_no_redirect(url, data, timeout=240):
    body = urllib.parse.urlencode(data).encode("utf-8")
    connection, target, host_header = local_odoo_connection(url, timeout)
    with job_control.interruptible(connection.close):
        return send_form_no_redirect(connection, target, host_header, body)


class OdooHttpError(RuntimeError):
    """Réponse d'erreur d'Odoo : `status` distingue un refus (4xx) d'une erreur interne (5xx)."""

    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def send_form_no_redirect(connection, target, host_header, body):
    try:
        connection.request(
            "POST",
            target,
            body=body,
            headers={"Host": host_header, "Content-Type": "application/x-www-form-urlencoded"},
        )
        response = connection.getresponse()
        if response.status in (301, 302, 303, 307, 308):
            return response.status, ""
        if response.status >= 400:
            content = response.read(131072).decode("utf-8", errors="replace")
            # Odoo 20 renvoie ses refus en HTTP 422, le message dans l'alerte de la page : sans
            # l'extraire, seul l'en-tête HTML de la page remontait.
            odoo_error = extract_odoo_page_error(content)
            if odoo_error:
                raise OdooHttpError(
                    f"Odoo a refusé la demande (code {response.status}) : {odoo_error}", response.status
                )
            # Le HTML brut de la page n'aide personne : seul son texte, abrégé, est gardé.
            page_text = " ".join(re.sub(r"<[^>]+>", " ", content).split())[:300]
            detail = f" : {page_text}" if page_text else "."
            raise OdooHttpError(f"Odoo a refusé la demande (code {response.status}){detail}", response.status)
        return response.status, response.read(131072).decode("utf-8", errors="replace")
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"Odoo ne répond pas sur {host_header} : {exc}") from exc
    finally:
        connection.close()


def ensure_backup_matches_project_version(project, details):
    """Refuse avant l'envoi une sauvegarde d'une autre version d'Odoo que celle du projet.

    Odoo n'importe que les bases de sa propre version : une sauvegarde 15.0 restaurée dans un
    projet 19.0 échoue après de longues minutes d'envoi, sur une erreur SQL illisible
    (« operator does not exist: character varying ->> unknown »).
    """
    backup_version = details.get("odoo_version") or ""
    project_version = project_odoo_version(project) or ""
    if backup_version and project_version and backup_version != project_version:
        raise ValueError(
            f"Cette sauvegarde vient d'Odoo {backup_version}, mais le projet {project} est en Odoo "
            f"{project_version}. Odoo ne restaure que les bases de sa propre version : restaure-la dans "
            f"un projet Odoo {backup_version}, ou migre la base avant de la restaurer ici."
        )


def check_restore_space(job, service, project, dump_bytes, filestore_bytes):
    """Refuse avant de commencer une restauration qui ne tiendrait pas sur le disque.

    Une base de plusieurs dizaines de Go qui sature le disque à mi-parcours échoue au bout d'une
    heure et laisse une base inutilisable : mieux vaut le dire tout de suite.
    """
    database_needed, files_needed = database_restore.space_needed(dump_bytes, filestore_bytes)
    checks = [(f"postgresql-{project}", POSTGRES_DATA_DIR, database_needed, "les bases PostgreSQL")]
    if files_needed:
        checks.append((f"odoo-{project}", ODOO_DATA_DIR, files_needed, "les filestores"))
    for container, path, needed, label in checks:
        available = service.container_free_bytes(container, path)
        if available is None:
            job.add(f"Espace libre pour {label} non mesuré : la restauration continue.")
            continue
        job.add(
            f"Espace libre pour {label} : {database_restore.format_bytes(available)} "
            f"(environ {database_restore.format_bytes(needed)} nécessaires)."
        )
        if available < needed:
            raise RuntimeError(
                f"Espace disque insuffisant : cette sauvegarde demande environ {database_restore.format_bytes(needed)} "
                f"pour {label}, il reste {database_restore.format_bytes(available)}. Libère de la place (anciennes "
                "bases, projets supprimés, images Docker inutilisées dans Paramètres) puis relance la restauration."
            )


def neutralize_restored_database(job, service, project, db_name):
    """Neutralisation complète par Odoo ; un paquet Python manquant est installé puis l'essai repris."""
    installed = []
    lines = []

    def log(line):
        lines.append(str(line))
        job.add(line)

    while True:
        lines.clear()
        try:
            return service.run_odoo_neutralize_command(project, db_name, log=log)
        except NeutralizationRestartError:
            raise
        except RuntimeError as exc:
            recent = "\n".join(lines[-400:])
            import_name = missing_python_import(recent)
            package = python_version_requirement(recent) or (
                python_package_for_import(import_name) if import_name else ""
            )
            if not package or package in installed or len(installed) >= MAX_AUTO_DEPENDENCY_FIXES:
                raise OdooError(
                    f"La base {db_name} est restaurée, crons métier, serveurs de messagerie et synchronisation "
                    "bancaire désactivés, mais la neutralisation complète par Odoo a échoué : "
                    f"{exc} Relance « Neutraliser » sur cette base "
                    "une fois la cause corrigée."
                ) from exc
            installed.append(package)
            job.add(f"Paquet Python manquant pour ouvrir la base : {package}. Installation puis nouvel essai...")
            service.install_python_package(project, package, log=job.add, import_name=import_name)


def restored_neutralization_status(neutralize, mode):
    """État affichable après contrôles, fondé sur le chemin réellement exécuté."""
    if not neutralize:
        return "disabled"
    return {"native": "verified", "partial": "partial"}.get(mode, "unknown")


def restore_database_job(job, project, backup_path, filename, db_name, copy=True, neutralize=True):
    """Restaure une sauvegarde ZIP Odoo en envoyant dump.sql directement à PostgreSQL.

    Voir odoo_manager_core/database_restore.py : la restauration par Odoo lui-même échoue sur les
    grosses bases (limite de durée des requêtes, décompression dans le conteneur, paquets manquants).
    """
    project = validate_project(project)
    db_name = validate_new_db(db_name)
    backup_path = Path(backup_path)
    service = project_service()
    odoo_stopped = False
    try:
        validation_started = time.monotonic()
        details = validate_odoo_backup_archive(backup_path)
        job.add(f"Mesure - validation de l'archive : {time.monotonic() - validation_started:.2f} s.")
        size_mb = backup_path.stat().st_size / (1024 * 1024)
        job.add(f"Restauration de {db_name} dans {project}")
        job.add(f"Sauvegarde: {filename} ({size_mb:.1f} Mo)")
        if details["odoo_version"]:
            job.add(f"Version Odoo de la sauvegarde: {details['odoo_version']}")
        ensure_backup_matches_project_version(project, details)
        with zipfile.ZipFile(backup_path) as archive:
            dump, filestore = database_restore.backup_contents(archive)
            filestore_bytes = sum(entry.file_size for entry in filestore)
            job.add(f"Données de la base : {database_restore.format_bytes(dump.file_size)} une fois décompressées")
            job.add(
                f"Filestore inclus : oui ({len(filestore)} fichier(s), {database_restore.format_bytes(filestore_bytes)})"
                if filestore
                else "Filestore inclus : non"
            )
            job.add("Base déclarée comme copie: " + ("oui" if copy else "non"))
            job.add("Neutralisation: " + ("activée" if neutralize else "désactivée"))

            job_progress.span("Démarrage du projet", end=6, expected=20)
            service.start_project_containers(project, log=job.add)
            if db_name in set(list_databases_for(project)):
                raise RuntimeError(f"La base existe déjà: {db_name}")
            check_restore_space(job, service, project, dump.file_size, filestore_bytes)
            # Odoo n'ouvre la base qu'une fois complète, et sa mémoire revient au chargement.
            job.add("Arrêt du serveur Odoo pendant la restauration...")
            service.stop_odoo_server(project, log=job.add)
            odoo_stopped = True
            try:
                # Serveur Odoo arrêté : un nouveau cache PostgreSQL resté en attente s'applique maintenant.
                service.tune_postgres(project, log=job.add)
            except RuntimeError as exc:
                job.add(f"Réglages PostgreSQL non appliqués : {exc}")

            job_control.on_cancel(
                f"suppression de la base partiellement restaurée {db_name}",
                lambda: drop_partial_database(job, project, db_name),
            )
            job_progress.span("Création de la base", end=8, expected=15)
            service.create_restore_database(
                project, db_name, database_restore.dump_extensions(archive, dump), log=job.add
            )
            memory, cpus = service.docker_resources()
            server_version = service.postgres_server_version(project)
            options = database_restore.restore_session_options(server_version, memory, cpus)
            sessions = database_restore.post_data_sessions(cpus, shared_folder=docker_shares_project_files())
            post_data_options = database_restore.restore_session_options(server_version, memory, cpus, sessions)
            load_end = 70 if filestore else 85
            job_progress.span("Chargement des données", end=load_end, expected=60 + dump.file_size / (25 * 1024 * 1024))
            job.add("Chargement des données dans PostgreSQL (sans passer par Odoo)...")
            started = time.monotonic()
            index_started = None

            def post_data():
                nonlocal index_started
                index_started = time.monotonic()
                job.add(f"Mesure - chargement SQL avant index : {index_started - started:.2f} s.")
                job.add(
                    "Données chargées. Création des index et des contraintes : étape la plus longue pour une grosse base."
                )
                job_progress.span("Création des index", end=load_end, expected=60 + dump.file_size / (60 * 1024 * 1024))

            try:
                errors = service.load_database_dump(
                    project,
                    db_name,
                    archive,
                    dump,
                    options=options,
                    log=job.add,
                    on_post_data=post_data,
                    post_data_sessions=sessions,
                    post_data_options=post_data_options,
                    freeze=True,
                )
                loaded_at = time.monotonic()
                if index_started is not None:
                    job.add(f"Mesure - index et contraintes : {loaded_at - index_started:.2f} s.")
                else:
                    job.add(f"Mesure - chargement SQL et index : {loaded_at - started:.2f} s (phases non séparées).")
                if filestore:
                    job_progress.span("Copie du filestore", end=85, expected=30 + filestore_bytes / (40 * 1024 * 1024))
                    filestore_started = time.monotonic()
                    service.restore_filestore(project, db_name, archive, filestore, log=job.add)
                    job.add(
                        f"Mesure - copie du filestore : {time.monotonic() - filestore_started:.2f} s, {filestore_bytes} octets décompressés."
                    )
            except Exception:
                job.add(f"Restauration incomplète : suppression de la base {db_name}...")
                try:
                    drop_partial_database(job, project, db_name)
                except Exception as exc:
                    job.add(f"Suppression impossible ({exc}) : supprime la base {db_name} depuis l'onglet Bases.")
                raise
            elapsed = int(time.monotonic() - started)
            job.add(f"Base chargée en {elapsed // 60} min {elapsed % 60:02d} s.")
            if errors:
                job.add(
                    f"Attention : psql a signalé {errors} instruction(s) refusée(s), affichées ci-dessus. "
                    "Odoo les ignore aussi pendant ses propres restaurations."
                )

        job_progress.span("Finalisation de la restauration", end=99, expected=90 if neutralize else 40)
        if not service.run_postgres_sql(project, db_name, "SELECT count(*) FROM ir_module_module;")[0].isdigit():
            raise RuntimeError("La base chargée ne contient pas les modules Odoo : la sauvegarde est incomplète.")
        # Les sauvegardes sans manifest.json (Sudokeys) n'ont pas pu être vérifiées avant l'envoi :
        # ouverte par une autre version, la base casse la neutralisation et tout le serveur Odoo.
        base_version = service.run_postgres_sql(project, db_name, database_restore.BASE_VERSION_SQL)
        loaded_version = database_restore.odoo_series(base_version[0] if base_version else "")
        if loaded_version and not details["odoo_version"]:
            job.add(f"Version Odoo de la base chargée : {loaded_version}")
        try:
            ensure_backup_matches_project_version(project, {"odoo_version": loaded_version})
        except ValueError:
            job.add(f"Version incompatible : suppression de la base {db_name}...")
            try:
                drop_partial_database(job, project, db_name)
            except Exception as exc:
                job.add(f"Suppression impossible ({exc}) : supprime la base {db_name} depuis l'onglet Bases.")
            raise
        if copy:
            job.add("Nouvel identifiant de base (copie)...")
            service.run_postgres_sql(project, db_name, database_restore.copy_parameters_sql())
        base_url = service.project_url(project).rstrip("/")
        job.add(f"Liens des e-mails et du portail dirigés vers {base_url}")
        service.run_postgres_sql(project, db_name, database_restore.restored_urls_sql(base_url))
        if neutralize:
            # Avant qu'Odoo n'ouvre la base, même si la neutralisation complète échoue ensuite.
            job.add("Désactivation des crons métier, des serveurs de messagerie et de la synchronisation bancaire...")
            service.run_postgres_sql(project, db_name, database_restore.NEUTRALIZATION_SAFETY_SQL)
        remember_database_arrival(job, project, db_name, "restored")
        clear_project_module_cache(project)
        invalidate_overview_databases(project)
        try:
            service.ensure_python_dependencies(project, db_name, module_dependency_graph(project), log=job.add)
        except (RuntimeError, ValueError) as exc:
            job.add(f"Paquets Python des modules non vérifiés : {exc}")

        odoo_stopped = False
        if neutralize:
            job.add("Neutralisation complète par Odoo et contrôles de sécurité...")
            job_progress.span("Neutralisation et contrôles", end=99, expected=90)
            neutralization_started = time.monotonic()
            try:
                neutralization_mode = neutralize_restored_database(job, service, project, db_name)
            except NeutralizationRestartError as exc:
                job.result = {
                    "kind": "database_restore",
                    "database": db_name,
                    "neutralization": restored_neutralization_status(True, exc.mode),
                    "restart": "failed",
                }
                raise
            except Exception:
                job.result = {"kind": "database_restore", "database": db_name, "neutralization": "failed"}
                raise
            finally:
                job.add(f"Mesure - neutralisation et contrôles : {time.monotonic() - neutralization_started:.2f} s.")
        else:
            job_progress.span("Redémarrage et vérifications", end=99, expected=40)
            service.start_odoo_server(project, log=job.add)
            service.wait_project_http(project, log=job.add)
        job.result = {
            "kind": "database_restore",
            "database": db_name,
            "neutralization": restored_neutralization_status(neutralize, neutralization_mode if neutralize else None),
        }
        job.add(f"Base restaurée: {db_name}")
    finally:
        try:
            if odoo_stopped:
                job.add("Redémarrage du serveur Odoo...")
                try:
                    service.start_odoo_server(project, log=job.add)
                except Exception as exc:
                    job.add(f"Erreur pendant le redémarrage du serveur Odoo: {exc}")
            backup_path.unlink(missing_ok=True)
            job.add("Fichier temporaire de restauration supprimé.")
        finally:
            parent = backup_path.parent
            try:
                parent.rmdir()
            except OSError:
                pass


# Marge laissée sur le disque une fois la sauvegarde téléchargée, comme pour un ZIP envoyé depuis l'interface.
REMOTE_BACKUP_FREE_SPACE_MARGIN_BYTES = 512 * 1024 * 1024
# Débit supposé du téléchargement tant que rien n'est mesuré.
REMOTE_BACKUP_EXPECTED_BYTES_PER_SECOND = 20 * 1024 * 1024


def restore_remote_backup_job(job, project, backup, db_name, neutralize=True):
    """Télécharge une sauvegarde Sudokeys dans la zone de préparation, puis la restaure comme un ZIP envoyé."""
    project = validate_project(project)
    db_name = validate_new_db(db_name)
    staging_root = database_restore_staging_root(project)
    staging_root.mkdir(parents=True, exist_ok=True)
    size_label = database_restore.format_bytes(backup.size)
    if shutil.disk_usage(staging_root).free < backup.size + REMOTE_BACKUP_FREE_SPACE_MARGIN_BYTES:
        raise ValueError(
            f"Pas assez de place sur le disque pour télécharger cette sauvegarde ({size_label}). "
            "Libère de la place depuis Paramètres › Espace disque, puis relance."
        )
    filename = SAFE_IMPORT_NAME_RE.sub("_", backup.filename) or "backup.zip"
    destination = staging_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns()}_{filename}"
    job.add(f"Sauvegarde Sudokeys : {backup.project} › {backup.branch} › {backup.database}")
    job.add(f"Téléchargement de {filename} ({size_label})...")
    job_progress.span(
        "Téléchargement de la sauvegarde",
        end=40,
        expected=30 + backup.size / REMOTE_BACKUP_EXPECTED_BYTES_PER_SECOND,
    )
    started = time.monotonic()
    try:
        remote_backups.download_backup(
            backup,
            destination,
            on_progress=job_progress.measure,
            checkpoint=job_control.checkpoint,
            log=job.add,
        )
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    elapsed = time.monotonic() - started
    job.add(f"Mesure - téléchargement : {elapsed:.2f} s, {backup.size} octets annoncés.")
    # La restauration devient propriétaire du fichier et le supprime à la fin, réussie ou non.
    restore_database_job(job, project, destination, filename, db_name, copy=True, neutralize=neutralize)


def create_database_job(job, project, db_name, master_pwd, login, password, lang, country, demo):
    project = validate_project(project)
    db_name = validate_new_db(db_name)
    master_pwd = validate_required_text(master_pwd, "Master password")
    login = validate_required_text(login, "Login administrateur")
    password = validate_required_text(password, "Mot de passe administrateur")
    lang = validate_lang(lang)
    country = validate_country(country)
    demo = bool(demo)

    job.add(f"Creation de la base {db_name} dans {project}")
    job.add("Demarrage du projet avant creation de base...")
    job_progress.span("Démarrage du projet", end=20, expected=20)
    project_service().start_project(project, log=job.add)

    existing = set(list_databases_for(project))
    if db_name in existing:
        raise RuntimeError(f"La base existe deja: {db_name}")
    service = project_service()
    job_control.on_cancel(
        f"suppression de la base partiellement créée {db_name}",
        lambda: drop_partial_database(job, project, db_name),
    )
    job_control.on_cancel(
        "redémarrage d'Odoo pour interrompre la création côté serveur",
        lambda: restart_odoo_server(job, service, project),
    )

    url = urllib.parse.urljoin(project_url(project), "web/database/create")
    form = {
        "master_pwd": master_pwd,
        "name": db_name,
        "login": login,
        "password": password,
        "lang": lang,
        "phone": "",
    }
    # Comme une case à cocher du navigateur : absente si décochée. Odoo 20 lit la valeur avec
    # str2bool, qui refuse une chaîne vide (HTTP 422).
    if demo:
        form["demo"] = "on"
    if country:
        form["country_code"] = country

    # Odoo crée la base pendant la requête, sans rien écrire : la barre avance avec le temps.
    job_progress.span("Création de la base", end=99, expected=150 if demo else 60)
    job.add(f"Appel Odoo: {url}")
    job.add(f"Langue: {lang}" + (f" · Pays: {country}" if country else ""))
    job.add("Donnees de demonstration: " + ("oui" if demo else "non"))
    status, content = post_form_no_redirect(url, form)
    job.add(f"Reponse Odoo: HTTP {status}")
    odoo_error = extract_odoo_page_error(content) if status == 200 else ""
    if odoo_error:
        raise RuntimeError(f"Odoo a refusé la création de la base : {odoo_error}")
    if status == 200 and content:
        job.add("Odoo a renvoyé une page sans confirmation explicite ; vérification dans PostgreSQL...")

    max_wait = 120
    for waited in range(0, max_wait + 2, 2):
        databases = set(list_databases_for(project))
        if db_name in databases:
            job.add(f"Base créée : {db_name}")
            # Avant la première édition : Odoo garde ces paramètres en mémoire une fois lus.
            service.run_postgres_sql(
                project, db_name, database_restore.restored_urls_sql(service.project_url(project).rstrip("/"))
            )
            remember_database_arrival(job, project, db_name, "created")
            clear_project_module_cache(project)
            job.result = {"kind": "database_creation", "database": db_name}
            return
        if waited == 0 or waited % 10 == 0:
            job.add(f"Initialisation de la base... {waited}s/{max_wait}s")
        job_control.sleep(2)

    raise RuntimeError("La création a été envoyée, mais la base n'apparaît pas dans PostgreSQL après 120 secondes.")


def odoo_has_native_neutralization(version):
    """Odoo 16 a introduit le moteur de neutralisation et l'option correspondante des formulaires."""
    try:
        return float(version) >= 16
    except (TypeError, ValueError):
        return True


def duplicate_database_job(job, project, db_name, new_name, master_pwd, neutralize=True):
    project, db_name = existing_odoo_database(project, db_name)
    new_name = validate_new_db(new_name)
    master_pwd = validate_required_text(master_pwd, "Master password")
    if new_name == db_name:
        raise ValueError("Choisis un nom différent de la base d'origine.")
    service = project_service()
    cron_safe_server_started = False

    job.add(f"Duplication de {db_name} vers {new_name} dans {project}")
    job.add("Neutralisation: " + ("activée" if neutralize else "désactivée"))
    job.add("Démarrage du projet avant duplication...")
    job_progress.span("Démarrage du projet", end=15, expected=20)
    service.start_project(project, log=job.add)
    if new_name in set(list_databases_for(project)):
        raise RuntimeError(f"La base existe déjà: {new_name}")
    job_control.on_cancel(
        f"suppression de la base partiellement dupliquée {new_name}",
        lambda: drop_partial_database(job, project, new_name),
    )
    try:
        if neutralize:
            # La copie ne doit exécuter aucun cron avant d'être neutralisée.
            job.add("Passage temporaire d'Odoo en mode sans cron pendant la duplication...")
            service.stop_odoo_server(project, log=job.add)
            cron_safe_server_started = True
            service.start_odoo_server(project, log=job.add, disable_cron=True)
            service.wait_project_http(project, log=job.add)
        else:
            # Odoo poursuit la copie dans son serveur même si la connexion est coupée.
            job_control.on_cancel(
                "redémarrage d'Odoo pour interrompre la duplication côté serveur",
                lambda: restart_odoo_server(job, service, project),
            )

        url = urllib.parse.urljoin(project_url(project), "web/database/duplicate")
        form = {"master_pwd": master_pwd, "name": db_name, "new_name": new_name}
        if neutralize and odoo_has_native_neutralization(project_odoo_version(project)):
            form["neutralize_database"] = "on"
        job.add(f"Appel Odoo: {url}")
        job.add("Les connexions ouvertes sur la base d'origine sont fermées par Odoo pendant la copie.")
        # Odoo copie la base pendant la requête, sans rien écrire : la barre avance avec le temps.
        job_progress.span("Copie de la base", end=85, expected=90)
        status, content = post_form_no_redirect(url, form, timeout=2 * 60 * 60)
        job_progress.span("Finalisation de la copie", end=99, expected=60 if neutralize else 15)
        job.add(f"Réponse Odoo: HTTP {status}")
        odoo_error = extract_odoo_page_error(content) if status == 200 else ""
        if odoo_error:
            raise RuntimeError(f"Odoo a refusé la duplication de la base : {odoo_error}")

        for waited in range(0, 122, 2):
            if new_name in set(list_databases_for(project)):
                job.add(f"Base dupliquée (filestore inclus) : {new_name}")
                remember_database_arrival(job, project, new_name, "duplicated", source=db_name)
                if neutralize:
                    job.add("Seconde passe de neutralisation et contrôles de sécurité...")
                    # Cette méthode arrête le serveur sans cron et redémarre le serveur normal,
                    # y compris si la neutralisation échoue.
                    cron_safe_server_started = False
                    service.run_odoo_neutralize_command(project, new_name, log=job.add)
                invalidate_overview_databases(project)
                clear_project_module_cache(project)
                job.result = {"kind": "database_creation", "database": new_name}
                return
            job.add(f"Attente apparition base... {waited}s/120s")
            job_control.sleep(2)
        raise RuntimeError("Odoo a accepté la duplication, mais la base n'apparaît pas dans PostgreSQL.")
    finally:
        if cron_safe_server_started:
            job.add("Rétablissement du serveur Odoo normal...")
            try:
                restart_odoo_server(job, service, project)
                service.wait_project_http(project, log=job.add)
            except Exception as exc:
                job.add(f"Erreur pendant le rétablissement du serveur Odoo: {exc}")


def drop_database_job(job, project, db_name, master_pwd=""):
    """Supprime une base et son filestore directement dans PostgreSQL.

    Le gestionnaire de bases d'Odoo exigeait Odoo démarré, joignable via Traefik et capable d'ouvrir
    la base : une base cassée (restauration interrompue, module manquant) ou un Traefik qui ne voit
    plus le projet (HTTP 404) la rendaient impossible à supprimer. Le master password, protection
    de ce gestionnaire de bases, n'a plus d'usage ; il reste accepté pour les anciennes interfaces.
    """
    project, db_name = existing_odoo_database(project, db_name)
    job.add(f"Suppression de la base {db_name} dans {project}")
    with job_control.protected(f"suppression de la base {db_name}", irreversible=True):
        drop_partial_database(job, project, db_name)
    DATABASE_RETENTION.forget(str(WORKSPACE), project, db_name)
    filestore = project_filestore_path(project, db_name)
    if filestore and safe_path_exists(filestore):
        # Projet arrêté : le conteneur Odoo n'a pas pu retirer le filestore, le dossier est supprimé ici.
        shutil.rmtree(filestore, ignore_errors=True)
    if filestore and safe_path_exists(filestore):
        job.add(f"Attention : le filestore n'a pas pu être supprimé, retire-le à la main : {filestore}")


# Après un arrêt brutal, PostgreSQL se remet en état tout seul (2 à 3 min) et refuse les connexions d'ici là.
POSTGRES_RECOVERING_RE = re.compile(r"in recovery mode|not yet accepting connections|is starting up")
POSTGRES_RECOVERY_WAIT = 600


def drop_partial_database(job, project, db_name):
    """Supprime une base laissée incomplète par une restauration ou une création interrompue."""
    if container_status(f"postgresql-{project}") != "running":
        job.add(f"PostgreSQL arrêté : rien à supprimer pour {db_name}.")
        return
    refusals = 0
    recovery_deadline = time.monotonic() + POSTGRES_RECOVERY_WAIT
    recovering = False
    while True:
        # Deux -c : DROP DATABASE refuse de s'exécuter dans le bloc de transaction d'un -c unique.
        code, output = run_capture(
            docker_command(
                SETTINGS,
                "exec",
                f"postgresql-{project}",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                "postgres",
                "-c",
                f"select pg_terminate_backend(pid) from pg_stat_activity where datname = {database_restore.sql_literal(db_name)} and pid <> pg_backend_pid();",
                "-c",
                f"drop database if exists {database_restore.sql_identifier(db_name)};",
            ),
            timeout=120,
        )
        if code == 0:
            break
        if POSTGRES_RECOVERING_RE.search(output or "") and time.monotonic() < recovery_deadline:
            if not recovering:
                job.add(
                    "Le serveur de bases de données redémarre après un arrêt brutal : attente avant la suppression..."
                )
                recovering = True
            job_control.sleep(5)  # interruptible, sauf dans une étape protégée ou un retour arrière
            continue
        job.add(output[-600:] if output else f"Suppression de {db_name} refusée par PostgreSQL.")
        refusals += 1
        if refusals >= 3:
            raise RuntimeError(f"la base {db_name} n'a pas pu être supprimée")
        time.sleep(2)
    if not project_filestore_path(project, db_name):
        invalidate_overview_databases(project)
        clear_project_module_cache(project)
        job.add(f"Base {db_name} supprimée. Ses fichiers ne sont pas touchés : son nom désigne un autre dossier.")
        return
    if container_status(f"odoo-{project}") == "running":
        run_capture(
            docker_command(
                SETTINGS, "exec", f"odoo-{project}", "rm", "-rf", "--", f"/home/odoo/srv/data/filestore/{db_name}"
            ),
            timeout=120,
        )
    invalidate_overview_databases(project)
    clear_project_module_cache(project)
    job.add(f"Base {db_name} et son filestore supprimés.")


def restart_odoo_server(job, service, project):
    service.stop_odoo_server(project, log=job.add)
    service.start_odoo_server(project, log=job.add)


# --- Durée de conservation des bases ------------------------------------------------
# Règle et registre : odoo_manager_core/database_retention.py. Ici, le relevé dans PostgreSQL,
# la suppression et la planification des actions qui s'en chargent.

RETENTION_CHECK_SECONDS = 60 * 60
# Premier passage peu après le lancement : l'application et Docker ont le temps de démarrer.
RETENTION_FIRST_CHECK_SECONDS = 90
# Un projet dont le contrôle échoue (image introuvable, projet cassé) n'est retenté qu'une fois par
# jour : sinon chaque heure ajouterait une erreur au journal.
RETENTION_FAILURE_BACKOFF_SECONDS = 24 * 60 * 60
RETENTION_FAILURES = {}
# Les contrôles passent un par un : au premier lancement, chaque projet arrêté démarre ses
# conteneurs le temps d'être relevé.
RETENTION_RESOURCE = "database-retention"
RETENTION_DECISION_LOCK = threading.Lock()
# Après une suppression échouée, son résultat peut être partiel : ne pas promettre de
# conserver la base avant une vérification par l'utilisateur, même si sa fiche existe encore.
RETENTION_DELETION_UNCERTAIN = set()
RETENTION_LIST_ATTEMPTS = 15
RETENTION_RULE_MESSAGE = (
    "Pour protéger les données des clients, une base est supprimée 30 jours après son arrivée sur "
    "cet ordinateur. Une base vide créée ici est conservée."
)


def project_filestore_path(project, db_name):
    """Dossier des fichiers d'une base ; None quand son nom en sortirait.

    Une base créée à la main peut s'appeler « ../filestore/autre » : supprimer « son » dossier
    effacerait les fichiers d'une autre base.
    """
    try:
        validate_new_db(db_name)
    except ValueError:
        return None
    return WORKSPACE / project / "odoo_data" / "filestore" / db_name


def drop_expired_database(job, project, db_name):
    if container_status(f"postgresql-{project}") != "running":
        raise RuntimeError(f"PostgreSQL n'est pas démarré : la base {db_name} n'a pas été supprimée.")
    job.add(f"Suppression de la base {db_name} et de son filestore...")
    with job_control.protected(f"suppression de la base {db_name}", irreversible=True):
        drop_partial_database(job, project, db_name)
    filestore = project_filestore_path(project, db_name)
    if filestore and safe_path_exists(filestore):
        raise RuntimeError(f"La base {db_name} est supprimée, mais pas son filestore : {filestore}")
    DATABASE_RETENTION.forget(str(WORKSPACE), project, db_name)


def drop_retention_database_job(job, project, db_name):
    """Suppression demandée depuis l'avertissement, y compris pour un projet arrêté."""
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    service = project_service()
    containers = (f"postgresql-{project}", f"odoo-{project}")
    running_before = {name for name in containers if container_status(name) == "running"}
    try:
        if f"postgresql-{project}" not in running_before:
            service.start_traefik(log=job.add)
            service.compose_up_project(project, WORKSPACE / project, log=job.add)
            service.wait_for_postgres(project, log=job.add)
        drop_database_job(job, project, db_name)
    finally:
        if not running_before:
            service.stop_project(project, log=job.add)
        elif f"postgresql-{project}" not in running_before:
            code, output = run_capture(docker_command(SETTINGS, "stop", f"postgresql-{project}"), timeout=120)
            if code:
                job.add(f"Arrêt de PostgreSQL impossible : {output}")


def database_retention_job(job, project):
    """Relève les bases du projet, puis supprime celles arrivées à échéance.

    Un projet arrêté démarre ses conteneurs sans lancer Odoo, le temps du contrôle, puis
    s'arrête de nouveau.
    """
    project = validate_project(project)
    service = project_service()
    containers = (f"postgresql-{project}", f"odoo-{project}")
    running_before = {name for name in containers if container_status(name) == "running"}
    job.add(RETENTION_RULE_MESSAGE)
    try:
        try:
            if len(running_before) < len(containers):
                job.add("Démarrage des conteneurs du projet, sans lancer Odoo...")
                job_progress.span("Démarrage des conteneurs", end=40, expected=20)
                service.start_traefik(log=job.add)
                service.compose_up_project(project, WORKSPACE / project, log=job.add)
                service.wait_for_postgres(project, log=job.add)
            job_progress.span("Relevé des bases", end=50, expected=5)
            # Juste après son démarrage, PostgreSQL peut refuser les connexions quelques secondes.
            live = database_oids_for(project)
            for _ in range(RETENTION_LIST_ATTEMPTS - 1):
                if live is not None:
                    break
                job_control.sleep(2)
                live = database_oids_for(project)
            if live is None:
                raise RuntimeError("PostgreSQL ne donne pas la liste des bases du projet.")
            state = DATABASE_RETENTION.reconcile(str(WORKSPACE), project, live)
            due = expired_databases(state, time.time())
            job.add(f"{len(state['databases'])} base(s) relevée(s).")
            if not due:
                job.add("Aucune base n'est arrivée à échéance.")
            deleted = []
            for index, db_name in enumerate(due, start=1):
                job_progress.span(f"Suppression de {db_name}", end=50 + 45 * index / len(due), expected=15)
                # La prolongation et la suppression se départagent sous le même verrou : une
                # prolongation acceptée ne peut jamais être suivie d'une suppression périmée.
                with RETENTION_DECISION_LOCK:
                    current = DATABASE_RETENTION.project_state(str(WORKSPACE), project)
                    record = current["databases"].get(db_name)
                    if db_name not in expired_databases(current, time.time()) or record.get("oid") != state[
                        "databases"
                    ][db_name].get("oid"):
                        job.add(f"Base {db_name} conservée : son échéance a changé.")
                        continue
                    live_now = database_oids_for(project)
                    if live_now is None:
                        raise RuntimeError("Impossible de vérifier l'identité de la base avant sa suppression.")
                    if live_now.get(db_name) != record.get("oid"):
                        job.add(f"Base {db_name} conservée : elle a changé depuis le relevé.")
                        continue
                    key = (str(WORKSPACE), project, db_name)
                    RETENTION_DELETION_UNCERTAIN.add(key)
                    drop_expired_database(job, project, db_name)
                    RETENTION_DELETION_UNCERTAIN.discard(key)
                    deleted.append(db_name)
            if deleted:
                invalidate_overview_databases(project)
                clear_project_module_cache(project)
                job.add(f"{len(deleted)} base(s) supprimée(s) : {', '.join(deleted)}.")
            job.result = {"kind": "database_retention", "deleted": deleted}
        finally:
            # Projet arrêté avant le contrôle : il le redevient, même si le contrôle a échoué.
            if not running_before:
                job.add("Arrêt des conteneurs démarrés pour ce contrôle...")
                try:
                    service.stop_project(project, log=job.add)
                except RuntimeError as exc:
                    job.add(f"Arrêt des conteneurs impossible : {exc}")
            elif len(running_before) < len(containers):
                for name in containers:
                    if name not in running_before:
                        try:
                            code, output = run_capture(docker_command(SETTINGS, "stop", name), timeout=120)
                            if code:
                                job.add(f"Arrêt de {name} impossible : {output}")
                        except (OSError, RuntimeError) as exc:
                            job.add(f"Arrêt de {name} impossible : {exc}")
    except Exception:
        RETENTION_FAILURES[project] = time.monotonic()
        raise
    RETENTION_FAILURES.pop(project, None)


def schedule_database_retention(now=None):
    """Relève les bases des projets démarrés et confie le reste à des actions.

    Le relevé d'un projet démarré ne coûte qu'une requête psql. Ce qui demande de démarrer un
    projet ou de supprimer une base passe par la file des actions : il attend la fin des actions
    en cours sur le projet et apparaît dans l'historique.
    """
    now = time.time() if now is None else now
    if not docker_available()[0]:
        return []
    workspace = str(WORKSPACE)
    projects = project_dirs()
    trash = trash_entries()
    DATABASE_RETENTION.prune_projects(workspace, set(projects) | {entry["project"] for entry in trash})
    statuses = container_statuses([f"postgresql-{project}" for project in projects])
    with JOBS_LOCK:
        unfinished = [job for job in JOBS.values() if job.status in JOB_UNFINISHED_STATUSES]
    pending = {job.project for job in unfinished if job.target is database_retention_job}
    trash_pending = any(job.target is purge_deleted_projects_job for job in unfinished)

    created = []
    for project in projects:
        state = None
        if statuses.get(f"postgresql-{project}") == "running":
            live = database_oids_for(project, check_container=False)
            if live is not None:
                state = DATABASE_RETENTION.reconcile(workspace, project, live)
        if state is None:
            state = DATABASE_RETENTION.project_state(workspace, project)
        failed_at = RETENTION_FAILURES.get(project)
        if project in pending or (
            failed_at is not None and time.monotonic() - failed_at < RETENTION_FAILURE_BACKOFF_SECONDS
        ):
            continue
        if expired_databases(state, now):
            title = f"Supprimer les bases arrivées à échéance dans {project}"
        elif needs_inventory(state, now):
            title = f"Relever les bases de {project}"
        else:
            continue
        resources = {f"project:{project}", RETENTION_RESOURCE}
        created.append(Job(title, database_retention_job, (project,), project=project, resources=resources))

    due_trash = expired_trash_entries(trash, now)
    if due_trash and not trash_pending:
        names = [entry["name"] for entry in due_trash]
        created.append(
            Job(
                "Vider la corbeille des projets supprimés il y a plus de 30 jours",
                purge_deleted_projects_job,
                (names,),
                resources={"disk"},
            )
        )
    return created


def database_retention_loop():
    time.sleep(RETENTION_FIRST_CHECK_SECONDS)
    while True:
        try:
            schedule_database_retention()
        except Exception:
            traceback.print_exc()
        time.sleep(RETENTION_CHECK_SECONDS)


def extend_database_retention_view(request):
    """« Garder 30 jours de plus » : repousse l'échéance d'une base, autant de fois que voulu."""
    project = validate_project(request.param("project"))
    db_name = validate_odoo_db(request.handler.read_json().get("db"))
    with RETENTION_DECISION_LOCK:
        if (str(WORKSPACE), project, db_name) in RETENTION_DELETION_UNCERTAIN:
            raise ValueError(
                "La suppression de cette base a échoué. Vérifie son état avant de la garder plus longtemps."
            )
        expires_at = DATABASE_RETENTION.extend(str(WORKSPACE), project, db_name)
    # L'aperçu des projets porte les échéances : l'interface la voit sans attendre.
    EVENT_WAKE.set()
    return {"database": db_name, "expires_at": expires_at}


# --- Espace disque ------------------------------------------------------------

# Dossiers techniques du gestionnaire que l'utilisateur peut vider. Les imports en cours y
# déposent leurs fichiers : ce dossier n'est vidé que sans autre action en cours.
MANAGER_FOLDERS = {
    "deleted_modules": (".odoo_manager_deleted_modules", "Modules retirés des projets"),
    "backups": (".odoo_manager_backups", "Versions de modules et de dépôts remplacées lors des imports"),
    "failures": (".odoo_manager_failures", "Journaux des commandes Odoo en échec"),
    "imports": (".odoo_manager_imports", "Fichiers temporaires d'imports et de restaurations"),
}
DISK_USAGE_LOCK = threading.Lock()
DISK_USAGE = {"report": None}
DU_TIMEOUT_SECONDS = 1800


def directory_sizes(path, depth=0):
    """{chemin: octets} de `path` et, avec depth=1, de ses sous-dossiers directs.

    `du` mesure l'espace réellement occupé et reste rapide sur des centaines de milliers de
    fichiers ; Windows sans `du` additionne les tailles en Python.
    """
    path = Path(path)
    if platform_id() != "windows":
        code, output = run_capture(
            ["du", "-k", "-d", str(depth), str(path)], cwd=path.parent, timeout=DU_TIMEOUT_SECONDS
        )
        # Code 1 : un fichier illisible (données PostgreSQL d'un autre utilisateur), le reste est mesuré.
        sizes = parse_du_output(output) if code in (0, 1) else {}
        if str(path) in sizes:
            return sizes
    sizes = {}
    targets = [path]
    if depth:
        targets += [child for child in path.iterdir() if child.is_dir() and not child.is_symlink()]
    for target in targets:
        total = 0
        for directory, _subdirectories, names in os.walk(target, followlinks=False):
            job_control.checkpoint()
            for name in names:
                try:
                    entry = Path(directory) / name
                    if not entry.is_symlink():
                        total += entry.stat().st_size
                except OSError:
                    continue
        sizes[str(target)] = total
    return sizes


def directory_size(path):
    return directory_sizes(path).get(str(Path(path)), 0)


# Dossiers écrits par les conteneurs : sous Linux, ils appartiennent aux comptes PostgreSQL et Odoo
# du conteneur et `du` ne peut pas y entrer (une base de plusieurs Go s'affichait à 4 Ko).
CONTAINER_DATA_FOLDERS = ("postgresql_data", "odoo_data")


def container_measurement_needed():
    return platform_id() == "linux" and os.geteuid() != 0


def postgres_image_of(directory):
    compose = compose_file_in(directory)
    try:
        text = compose.read_text(encoding="utf-8", errors="ignore") if compose else ""
    except OSError:
        return None
    return next((ref for ref in sorted(compose_image_references(text)) if "postgres" in ref or "pgvector" in ref), None)


def container_directory_size(path, image):
    """Taille de `path` mesurée par `du` dans `image` (déjà présente), ou None si Docker ne la donne pas."""
    code, output = run_capture(
        docker_command(
            SETTINGS,
            *("run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "du"),
            *("-v", f"{path}:/measured:ro", image, "-sk", "/measured"),
        ),
        timeout=DU_TIMEOUT_SECONDS,
    )
    return parse_du_output(output).get("/measured") if code == 0 else None


def project_folder_sizes(path):
    """({chemin: octets} d'un projet et de ses dossiers, vrai si un dossier a été mesuré dans un conteneur)."""
    sizes = directory_sizes(path, depth=1)
    image = postgres_image_of(path) if container_measurement_needed() else None
    return sizes, bool(image) and measure_container_folders(path, sizes, image)


def measure_container_folders(path, sizes, image, measure=None):
    """Remplace dans `sizes` la taille des dossiers des conteneurs par celle mesurée dans un conteneur.

    Vrai si au moins un dossier a été mesuré ainsi.
    """
    measure = measure or container_directory_size
    replaced = False
    for name in CONTAINER_DATA_FOLDERS:
        folder = path / name
        measured = measure(folder, image) if folder.is_dir() else None
        if measured is None:
            continue
        sizes[str(path)] = sizes.get(str(path), 0) - sizes.get(str(folder), 0) + measured
        sizes[str(folder)] = measured
        replaced = True
    return replaced


def apparent_directory_size(path):
    """Taille des fichiers, stockés ou non sur ce disque : iCloud peut n'en garder qu'une partie.

    `du` compte l'espace occupé, nul pour un fichier dont seul iCloud garde le contenu.
    """
    if platform_id() == "windows":
        return directory_size(path)
    option = "-A" if platform_id() == "macos" else "--apparent-size"
    code, output = run_capture(
        ["du", "-k", option, "-d", "0", str(path)], cwd=Path(path).parent, timeout=DU_TIMEOUT_SECONDS
    )
    return parse_du_output(output).get(str(Path(path)), 0) if code in (0, 1) else 0


def workspace_synced_by_icloud():
    """Vrai quand le dossier des projets est dans iCloud Drive (Bureau et Documents inclus)."""
    if platform_id() != "macos":
        return False
    home = Path.home()
    try:
        workspace = WORKSPACE.resolve()
        cloud = home / "Library" / "Mobile Documents"
        if path_is_relative_to(workspace, cloud.resolve()):
            return True
        # « Bureau et Documents » : iCloud Drive les expose par un lien vers le dossier local.
        for folder in ("Documents", "Desktop"):
            link = cloud / "com~apple~CloudDocs" / folder
            if link.is_symlink() and path_is_relative_to(workspace, (home / folder).resolve()):
                return True
    except OSError:
        return False
    return False


def trash_entries():
    try:
        children = sorted(DELETED_PROJECTS.iterdir()) if DELETED_PROJECTS.is_dir() else []
    except OSError:
        return []
    return [entry for child in children if child.is_dir() and (entry := trash_entry(child.name))]


def docker_images_snapshot():
    """Images présentes, et celles qu'aucun conteneur n'utilise ni aucun projet ne déclare."""
    image_format = "{{.ID}}\t{{.Repository}}\t{{.Tag}}\t{{.Size}}\t{{.CreatedSince}}"
    code, output = run_capture(docker_command(SETTINGS, "images", "--no-trunc", "--format", image_format), timeout=60)
    if code != 0:
        raise RuntimeError(output or "Docker ne liste pas ses images.")
    images = []
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) == 5:
            image_id, repository, tag, size, created = parts
            images.append(
                {
                    "id": image_id,
                    "repository": repository,
                    "tag": tag,
                    "bytes": parse_docker_size(size),
                    "created": created,
                }
            )
    code, containers = run_capture(docker_command(SETTINGS, "ps", "-aq", "--no-trunc"), timeout=30)
    used = set()
    if code == 0 and containers.split():
        code, output = run_capture(
            docker_command(SETTINGS, "inspect", "--format", "{{.Image}}", *containers.split()), timeout=60
        )
        if code != 0:
            raise RuntimeError(output or "Docker n'indique pas les images de ses conteneurs.")
        used = {line.strip() for line in output.splitlines() if line.strip()}
    referenced = {mailpit.MAILPIT_IMAGE}
    compose_files = [compose_file(project) for project in project_dirs()]
    compose_files.append(local_traefik_directory() / "docker-compose.yml")
    for compose in compose_files:
        if compose is None or not safe_path_exists(compose):
            continue
        try:
            referenced |= compose_image_references(compose.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue
    return images, unused_images(images, used, referenced)


def docker_build_cache_bytes():
    code, output = run_capture(
        docker_command(SETTINGS, "system", "df", "--format", "{{.Type}}\t{{.Reclaimable}}"), timeout=60
    )
    if code != 0:
        return 0
    for line in output.splitlines():
        kind, _, reclaimable = line.partition("\t")
        if kind.strip().lower() == "build cache":
            return parse_docker_size(reclaimable)
    return 0


def scan_disk_usage_job(job):
    projects = project_dirs()
    trash = trash_entries()
    folders = [key for key, (name, _label) in MANAGER_FOLDERS.items() if (WORKSPACE / name).is_dir()]
    total = len(projects) + len(trash) + len(folders) + 1
    step = 0

    def advance(label):
        # Chaque élément mesuré occupe une part égale de la barre.
        nonlocal step
        step += 1
        job_progress.span(label, end=step * job_progress.MAX_RUNNING_PERCENT / total, expected=5)

    project_rows = []
    for project in projects:
        advance(f"Projet {project}")
        path = WORKSPACE / project
        sizes, _measured = project_folder_sizes(path)
        project_rows.append(
            {
                "name": project,
                "bytes": sizes.get(str(path), 0),
                "databases_bytes": sizes.get(str(path / "postgresql_data"), 0),
                "filestore_bytes": sizes.get(str(path / "odoo_data"), 0),
                "code_bytes": sizes.get(str(path / "odoo"), 0),
            }
        )
    trash_rows = []
    for entry in trash:
        advance(f"Corbeille : {entry['name']}")
        path = DELETED_PROJECTS / entry["name"]
        sizes, measured = project_folder_sizes(path)
        size = sizes.get(str(path), 0)
        # Pas d'iCloud sous Linux : la taille apparente ne ferait que sous-compter les données des conteneurs.
        apparent = size if measured else apparent_directory_size(path)
        trash_rows.append({**entry, "bytes": size, "apparent_bytes": apparent})
    folder_rows = []
    for key in folders:
        name, label = MANAGER_FOLDERS[key]
        advance(label)
        folder_rows.append({"key": key, "name": name, "label": label, "bytes": directory_size(WORKSPACE / name)})
    advance("Images Docker")
    docker = {"available": False, "images_bytes": 0, "unused_images": [], "build_cache_bytes": 0}
    if docker_available()[0]:
        try:
            images, unused = docker_images_snapshot()
            docker = {
                "available": True,
                "images_bytes": sum(image["bytes"] for image in images),
                "unused_images": unused,
                "build_cache_bytes": docker_build_cache_bytes(),
            }
        except RuntimeError as exc:
            job.add(f"Images Docker non analysées : {exc}")
    report = {
        "scanned_at": time.time(),
        "workspace": str(WORKSPACE),
        "icloud_synced": workspace_synced_by_icloud(),
        "projects": sorted(project_rows, key=lambda row: row["bytes"], reverse=True),
        "trash": sorted(trash_rows, key=lambda row: row["name"], reverse=True),
        "folders": folder_rows,
        "docker": docker,
    }
    with DISK_USAGE_LOCK:
        DISK_USAGE["report"] = report
    freeable = (
        sum(row["bytes"] for row in trash_rows)
        + sum(row["bytes"] for row in folder_rows)
        + sum(image["bytes"] for image in docker["unused_images"])
        + docker["build_cache_bytes"]
    )
    job.add(f"Projets : {sum(row['bytes'] for row in project_rows) / 1024**3:.1f} Go")
    job.add(f"Espace libérable : {freeable / 1024**3:.1f} Go")
    job.result = {"kind": "disk_usage"}


def update_disk_usage_report(update):
    with DISK_USAGE_LOCK:
        if DISK_USAGE["report"] is not None:
            update(DISK_USAGE["report"])


def remove_tree_in_container(path):
    """Vide `path` depuis un conteneur, qui peut effacer les fichiers des comptes PostgreSQL et Odoo, puis le retire.

    Sous Linux seulement, avec une image PostgreSQL déjà présente. Faux si Docker n'a pas pu.
    """
    if platform_id() != "linux":
        return False
    image = postgres_image_of(path) or next(
        (found for project in project_dirs() if (found := postgres_image_of(WORKSPACE / project))), None
    )
    if not image:
        return False
    code, _output = run_capture(
        docker_command(
            SETTINGS,
            *("run", "--rm", "--pull", "never", "--network", "none", "--entrypoint", "find"),
            *("-v", f"{path}:/removed", image, "/removed", "-mindepth", "1", "-delete"),
        ),
        timeout=DU_TIMEOUT_SECONDS,
    )
    if code != 0:
        return False
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def remove_tree(job, path):
    """Supprime un dossier ; les données des conteneurs passent par un conteneur, sinon par sudo -n."""
    try:
        shutil.rmtree(path)
        return
    except FileNotFoundError:
        return
    except PermissionError:
        pass
    if remove_tree_in_container(path):
        job.add(f"Données des bases supprimées sans droits administrateur : {path}")
        return
    prefix = privileged_prefix()
    if not prefix:
        raise RuntimeError(
            f"Droits insuffisants pour supprimer {path} (données PostgreSQL d'un autre utilisateur). "
            f"Supprime-le à la main : sudo rm -rf '{path}'"
        )
    job.add(f"Suppression avec droits administrateur : {path}")
    code, output = run_capture([*prefix, "rm", "-rf", "--", str(path)], timeout=DU_TIMEOUT_SECONDS)
    if code != 0:
        raise RuntimeError(output or f"Suppression impossible : {path}")


def validated_trash_entry(name):
    name = str(name or "")
    entry = trash_entry(name)
    path = DELETED_PROJECTS / name
    if entry is None or path.parent != DELETED_PROJECTS or not path.is_dir():
        raise ValueError(f"Projet introuvable dans la corbeille : {name}")
    return entry, path


def purge_deleted_projects_job(job, names):
    entries = [validated_trash_entry(name) for name in names]
    for entry, path in entries:
        job.add(f"Suppression définitive de {entry['name']}...")
        with job_control.protected(f"suppression de {entry['name']}", irreversible=True):
            remove_tree(job, path)
    removed = {entry["name"] for entry, _path in entries}
    update_disk_usage_report(
        lambda report: report.update(trash=[row for row in report["trash"] if row["name"] not in removed])
    )
    job.add(f"{len(removed)} projet(s) supprimé(s) définitivement.")


def restore_deleted_project_job(job, name):
    entry, path = validated_trash_entry(name)
    # Nom déjà filtré par TRASH_ENTRY_RE : les projets existants gardent leurs majuscules.
    project = entry["project"]
    destination = WORKSPACE / project
    if destination.parent != WORKSPACE:
        raise ValueError(f"Nom de projet invalide : {project}")
    if destination.exists():
        raise RuntimeError(f"Un projet {project} existe déjà : renomme-le ou supprime-le avant de restaurer celui-ci.")
    with job_control.protected(f"restauration de {project}", irreversible=True):
        shutil.move(str(path), str(destination))
    clear_project_module_cache(project)
    update_disk_usage_report(
        lambda report: report.update(trash=[row for row in report["trash"] if row["name"] != entry["name"]])
    )
    job.add(f"Projet {project} restauré dans {destination}. Démarre-le pour recréer ses conteneurs.")


def purge_manager_folder_job(job, key):
    if key not in MANAGER_FOLDERS:
        raise ValueError(f"Dossier inconnu : {key}")
    name, label = MANAGER_FOLDERS[key]
    with JOBS_LOCK:
        busy = any(other is not job and other.status in JOB_UNFINISHED_STATUSES for other in JOBS.values())
    if key == "imports" and busy:
        raise RuntimeError("Une action est en cours : ses fichiers temporaires sont peut-être dans ce dossier.")
    folder = WORKSPACE / name
    job.add(f"Vidage de {folder} ({label.lower()})...")
    with job_control.protected(f"vidage de {name}", irreversible=True):
        for child in sorted(folder.iterdir()) if folder.is_dir() else []:
            if child.is_dir() and not child.is_symlink():
                remove_tree(job, child)
            else:
                child.unlink(missing_ok=True)
    update_disk_usage_report(
        lambda report: report.update(folders=[row for row in report["folders"] if row["key"] != key])
    )
    job.add("Dossier vidé.")


def remove_docker_images_job(job, image_ids):
    requested = set(image_ids)
    _images, unused = docker_images_snapshot()
    # Relu au moment de supprimer : une image utilisée depuis l'analyse n'est jamais retirée.
    targets = [image for image in unused if image["id"] in requested]
    skipped = requested - {image["id"] for image in targets}
    if skipped:
        job.add(f"{len(skipped)} image(s) désormais utilisée(s) ou déjà supprimée(s) : conservée(s).")
    failures = []
    for image in targets:
        # Une image nommée est retirée par son nom : ses autres noms éventuels restent.
        reference = image["id"] if image["reference"] == "image orpheline" else image["reference"]
        job.add(f"Suppression de l'image {reference}...")
        if run_stream(job, docker_command(SETTINGS, "rmi", reference)) != 0:
            failures.append(reference)
    removed = {image["id"] for image in targets}
    update_disk_usage_report(
        lambda report: report["docker"].update(
            unused_images=[image for image in report["docker"]["unused_images"] if image["id"] not in removed]
        )
    )
    if failures:
        raise RuntimeError("Images non supprimées : " + ", ".join(failures))


def prune_docker_build_cache_job(job):
    if run_stream(job, docker_command(SETTINGS, "builder", "prune", "--force")) != 0:
        raise RuntimeError("Docker n'a pas vidé son cache de construction.")
    update_disk_usage_report(lambda report: report["docker"].update(build_cache_bytes=0))


# --- Désinstallation ------------------------------------------------------------------
# Le backend retire ce qui exige Docker ou des droits sur les données des conteneurs ;
# l'application de bureau efface ensuite la configuration et se retire elle-même.
MANAGER_CONTAINERS = (mailpit.MAILPIT_CONTAINER, iot_box.IOTBOX_CONTAINER)


def uninstall_job(job, delete_projects):
    projects = project_dirs()  # Job exclusif (ressource « * ») : plus aucune action ne tourne.
    if docker_available()[0]:
        for project in projects:
            job.add(f"Arrêt et retrait des conteneurs de {project}...")
            if run_stream(job, docker_command(SETTINGS, "compose", "down"), cwd=WORKSPACE / project) != 0:
                raise RuntimeError(f"Les conteneurs de {project} ne se sont pas arrêtés : rien d'autre n'a été retiré.")
        instance = project_service().traefik_instance(refresh=True)
        if instance and project_service().is_managed_traefik(instance):
            job.add("Arrêt de Traefik...")
            run_stream(job, docker_command(SETTINGS, "compose", "down"), cwd=local_traefik_directory())
        present = [name for name, state in container_statuses(MANAGER_CONTAINERS).items() if state != "absent"]
        if present:
            run_stream(job, docker_command(SETTINGS, "rm", "-f", *present))
    elif projects:
        raise RuntimeError("Démarre Docker avant de désinstaller : les projets tournent encore dans Docker.")
    with job_control.protected("désinstallation", irreversible=True):
        targets = [WORKSPACE / project for project in projects] if delete_projects else []
        targets += sorted(WORKSPACE.glob(".odoo_manager_*")) if WORKSPACE.is_dir() else []
        for path in targets:
            job.add(f"Suppression de {path}...")
            if path.is_dir() and not path.is_symlink():
                remove_tree(job, path)
            else:
                path.unlink(missing_ok=True)
        if delete_projects:
            try:
                WORKSPACE.rmdir()  # Seulement s'il ne reste rien d'autre dedans.
            except OSError:
                pass
    job.add(
        "Conteneurs et données du gestionnaire retirés."
        + ("" if delete_projects else f" Projets conservés dans {WORKSPACE}.")
    )


# --- Performances : ressources de Docker et réglages PostgreSQL -----------------------
# Calculs : odoo_manager_core/performance.py. Ici, la lecture de l'état et le redémarrage de
# Docker Desktop qui applique la recommandation (macOS : Docker Desktop relit ses réglages au démarrage).

DOCKER_DESKTOP_STOP_SECONDS = 180
DOCKER_DESKTOP_START_SECONDS = 300


def docker_environment():
    """macos, windows, wsl, linux (Docker natif) ou linux-desktop (Docker Desktop : VM et partage de fichiers)."""
    system = platform_id()
    if system != "linux":
        return system
    if performance.running_in_wsl():
        return "wsl"
    return "linux-desktop" if uses_docker_desktop_on_linux() else "linux"


def docker_shares_project_files():
    """Les dossiers des projets passent par le partage de fichiers d'une VM Docker Desktop."""
    return docker_environment() in {"macos", "linux-desktop"}


def performance_payload():
    environment = docker_environment()
    host = performance.host_resources()
    memory, cpus = project_service().docker_resources(refresh=True)
    # Sous Linux sans Docker Desktop, Docker utilise directement toute la machine : rien à lui allouer.
    recommended = (
        performance.recommended_docker_resources(host["memory"], host["cpus"]) if environment != "linux" else None
    )
    status = performance.resources_status(memory, cpus, recommended)
    if environment == "linux" and memory:
        status = "ok"
    return {
        "environment": environment,
        "host": host,
        "docker": {"available": bool(memory), "memory": memory, "cpus": cpus},
        "recommended": recommended,
        "status": status,
        # Le fichier de Docker Desktop n'est lu qu'au moment d'appliquer : macOS demande alors l'autorisation.
        # Sous Windows, c'est l'application qui écrit .wslconfig et redémarre WSL.
        "can_apply": bool(environment == "macos" and recommended and memory),
        "postgres": performance.postgres_settings(memory, cpus) if memory else None,
        "tune_postgres": SETTINGS.tune_postgres,
    }


def docker_desktop_cli_available():
    code, _output = run_capture(docker_command(SETTINGS, "desktop", "version"), timeout=15)
    return code == 0


def docker_engine_answers():
    code, _output = run_capture(docker_command(SETTINGS, "version", "--format", "{{.Server.Version}}"), timeout=10)
    return code == 0


def docker_desktop_backend_running():
    code, _output = run_capture(["pgrep", "-f", "com.docker.backend"], timeout=5)
    return code == 0


def wait_for(condition, seconds, step=3):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        job_control.sleep(step)
    return condition()


def apply_docker_resources_job(job):
    """Donne à Docker Desktop (macOS) la mémoire et les processeurs recommandés pour cet ordinateur."""
    if platform_id() != "macos":
        raise RuntimeError("Le réglage automatique de Docker Desktop n'est disponible que sous macOS.")
    host = performance.host_resources()
    recommended = performance.recommended_docker_resources(host["memory"], host["cpus"])
    if not recommended:
        raise RuntimeError("Mémoire de l'ordinateur illisible : réglage impossible.")
    service = project_service()
    before_memory, before_cpus = service.docker_resources(refresh=True)
    job.add(f"Ordinateur : {performance.format_gib(host['memory'])} de mémoire, {host['cpus']} processeurs.")
    job.add(
        f"Docker Desktop disposait de {performance.format_gib(before_memory)} et {before_cpus} processeurs ; "
        f"il recevra {performance.format_gib(recommended['memory'])}, {recommended['cpus']} processeurs et "
        f"{performance.format_gib(recommended['swap'])} de swap."
    )
    code, output = run_capture(docker_command(SETTINGS, "ps", "--format", "{{.Names}}"), timeout=20)
    running = sorted(
        (name[len("odoo-") :] for name in output.split() if code == 0 and name.startswith("odoo-")), key=str.lower
    )
    if running:
        job.add("Ces projets s'arrêtent avec Docker : " + ", ".join(running) + ". Redémarre-les ensuite.")
    use_cli = docker_desktop_cli_available()
    # Avant tout arrêt : un refus de macOS ne doit pas laisser Docker Desktop arrêté.
    performance.check_docker_desktop_settings()

    with job_control.protected("redémarrage de Docker Desktop", irreversible=True):
        job_progress.span("Arrêt de Docker Desktop", end=35, expected=40)
        job.add("Arrêt de Docker Desktop...")
        if use_cli:
            service.stream(
                docker_command(SETTINGS, "desktop", "stop", "--timeout", str(DOCKER_DESKTOP_STOP_SECONDS)), log=job.add
            )
        else:
            run_capture(["osascript", "-e", 'quit app "Docker"'], timeout=30)
        # Docker Desktop réécrit ses réglages en s'arrêtant : ils ne sont modifiés qu'une fois arrêté.
        stopped = wait_for(lambda: not docker_desktop_backend_running(), DOCKER_DESKTOP_STOP_SECONDS)
        try:
            if not stopped:
                raise RuntimeError("Docker Desktop ne s'est pas arrêté : ses réglages n'ont pas été modifiés.")
            path = performance.write_docker_desktop_resources(
                recommended["memory"], recommended["cpus"], recommended["swap"]
            )
            job.add(f"Réglages enregistrés dans {path} (copie de l'original à côté, en .odoo-manager.bak).")
        finally:
            # Réglages écrits ou non, Docker Desktop ne reste pas arrêté.
            job_progress.span("Démarrage de Docker Desktop", end=95, expected=60)
            job.add("Démarrage de Docker Desktop...")
            if use_cli:
                service.stream(docker_command(SETTINGS, "desktop", "start", "--detach"), log=job.add)
            else:
                run_capture(["open", "-a", "Docker"], timeout=30)
        if not wait_for(docker_engine_answers, DOCKER_DESKTOP_START_SECONDS):
            raise RuntimeError("Docker Desktop ne répond pas après son redémarrage. Ouvre-le pour voir son état.")
    reset_docker_backend_cache()

    memory, cpus = service.docker_resources(refresh=True)
    job.add(f"Docker dispose maintenant de {performance.format_gib(memory)} et {cpus} processeurs.")
    if memory < recommended["memory"] * 0.85:
        raise RuntimeError(
            "Docker Desktop n'a pas pris la nouvelle mémoire en compte : ses réglages sont peut-être imposés par "
            "un administrateur. Règle-la dans Docker Desktop › Settings › Resources."
        )
    job.add("Les réglages PostgreSQL des projets suivront au prochain démarrage de chacun.")


def disk_usage_payload():
    with DISK_USAGE_LOCK:
        report = DISK_USAGE["report"]
    with JOBS_LOCK:
        scanning = any(
            job.status in JOB_UNFINISHED_STATUSES and job.target is scan_disk_usage_job for job in JOBS.values()
        )
    return {"report": report, "scanning": scanning}


def delete_project_job(job, project):
    project = validate_project(project)
    path = (WORKSPACE / project).resolve()
    if path.parent != WORKSPACE:
        raise RuntimeError("Chemin projet refuse.")

    job.add(f"Suppression du projet {project}")
    docker_ok, docker_message = docker_available()
    if docker_ok:
        job.add("Arret des conteneurs Docker Compose...")
        code = run_stream(job, docker_command(SETTINGS, "compose", "down"), cwd=path)
        if code != 0:
            raise RuntimeError("Impossible d'arreter Docker Compose proprement.")
    else:
        job.add("Docker ne repond pas, deplacement du dossier sans arret Compose.")
        if docker_message:
            job.add(docker_message[:800])

    DELETED_PROJECTS.mkdir(parents=True, exist_ok=True)
    base_name = f"{time.strftime('%Y%m%d_%H%M%S')}_{project}"
    destination = DELETED_PROJECTS / base_name
    suffix = 1
    while destination.exists():
        suffix += 1
        destination = DELETED_PROJECTS / f"{base_name}_{suffix}"

    with job_control.protected(f"déplacement de {project} dans la corbeille", irreversible=True):
        shutil.move(str(path), str(destination))
    clear_project_module_cache(project)
    job.add(f"Projet deplace dans: {destination}")
    job.add("Suppression terminée. Le dossier reste récupérable à cet emplacement pendant 30 jours.")


def prune_empty_dirs(path, stop_at):
    current = path
    while current != stop_at and path_is_relative_to(current, stop_at):
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def move_deleted_module_path(job, project, module_name, path, label):
    destination_root = DELETED_MODULES / project
    destination_root.mkdir(parents=True, exist_ok=True)
    destination = unique_child(destination_root, module_name)
    shutil.move(str(path), str(destination))
    job.add(f"{label} déplacé: {path} -> {destination}")
    return destination


def delete_module_file_entry(job, project, module_name):
    primary_addons = project_addons_link_parent(project).resolve()
    storage_parent = project_addons_storage_parent(project).resolve()
    legacy_storage_parent = project_legacy_addons_storage_parent(project).resolve()
    imports_roots = module_import_roots(project)
    entry = primary_addons / module_name

    if is_wsl_symlink(entry):
        # Windows ne peut ni lire ni vérifier la cible (WinError 1920) : rien n'est supprimé à l'aveugle.
        raise RuntimeError(
            f"Suppression refusée pour {module_name} : son lien a été créé par WSL et Windows ne peut pas le vérifier. "
            "Convertis d'abord les liens du projet depuis le bandeau affiché dans le projet."
        )
    if not entry.exists() and not entry.is_symlink():
        job.add(f"Module introuvable dans odoo/addons: {module_name}")
        return False

    info = module_removal_info(project, entry)
    if not info["removable"]:
        raise RuntimeError(f"Suppression refusée pour {module_name}: {info['removal_note']}")

    if entry.is_symlink():
        target = entry.resolve(strict=False)
        entry.unlink()
        job.add(f"Lien supprimé: {entry}")
        if path_is_direct_child_of(target, storage_parent) or path_is_direct_child_of(target, legacy_storage_parent):
            if target.exists() or target.is_symlink():
                move_deleted_module_path(job, project, module_name, target, "Dossier addons-store")
            else:
                job.add(f"Dossier addons-store déjà absent: {target}")
        else:
            imports_root = next((root for root in imports_roots if path_is_relative_to(target, root)), None)
            if imports_root is not None:
                if target.exists() or target.is_symlink():
                    move_deleted_module_path(job, project, module_name, target, "Dossier importé")
                    prune_empty_dirs(target.parent, imports_root)
                else:
                    job.add(f"Cible importée déjà absente: {target}")
            else:
                job.add(f"Source externe conservée: {target}")
    elif entry.is_dir():
        move_deleted_module_path(job, project, module_name, entry, "Dossier addon")
    else:
        move_deleted_module_path(job, project, module_name, entry, "Fichier addon")

    try:
        forget_imported_sources(project, [module_name])
    except OSError:
        pass
    return True


def stop_project_job(job, project):
    project = validate_project(project)
    # Une annexe ne vit pas sans le PostgreSQL du projet : elle s'arrête avant lui.
    running = [annex["container"] for annex in project_ticket_annexes(project) if annex["state"] == "running"]
    if running:
        job.add(f"Arrêt des travaux en cours : {', '.join(running)}")
        run_stream(job, docker_command(SETTINGS, "stop", *running))
    project_service().stop_project(project, log=job.add)


def inspected_container(item):
    """Conteneur lu par `docker inspect`, sous la forme de DockerEngineClient.containers()."""
    config = item.get("Config") or {}
    return {
        "name": str(item.get("Name") or "").lstrip("/"),
        "state": str((item.get("State") or {}).get("Status") or "absent"),
        "labels": config.get("Labels") or {},
        "mounts": [
            {"type": mount.get("Type"), "source": mount.get("Source"), "destination": mount.get("Destination")}
            for mount in item.get("Mounts") or []
        ],
        "command": shlex.join([str(item.get("Path") or ""), *map(str, item.get("Args") or [])]),
        "image": str(config.get("Image") or ""),
    }


def inspect_containers(*names):
    code, output = run_capture(docker_command(SETTINGS, "inspect", *names), timeout=15, stdout_only=True)
    try:
        items = json.loads(output) if code == 0 else []
    except ValueError:
        return []
    return [inspected_container(item) for item in items if isinstance(item, dict)]


def traefik_containers():
    """Conteneurs routés par Traefik, avec labels et montages ; [] si Docker ne répond pas."""
    client = active_engine_client(SETTINGS)
    if client is not None:
        try:
            return client.containers()
        except EngineUnavailable:
            pass
    code, output = run_capture(
        docker_command(SETTINGS, "ps", "-aq", "--filter", "label=traefik.enable=true"), timeout=8, stdout_only=True
    )
    return inspect_containers(*output.split()) if code == 0 and output.split() else []


def ticket_annexes_by_project(projects, traefik_port=None):
    found = ticket_annexes.project_annexes(traefik_containers(), projects)
    for annexes in found.values():
        for annex in annexes:
            if not annex["branch"] and annex["source"]:
                try:
                    annex["branch"] = (git_checkouts.read_checkout(Path(annex["source"])) or {}).get("branch", "")
                except OSError:
                    pass
            annex["url"] = url_with_port(f"http://{annex['host']}/", traefik_port)
    return found


def project_ticket_annexes(project):
    return ticket_annexes_by_project([project]).get(project, [])


def project_ticket_annex(project, container):
    for annex in project_ticket_annexes(project):
        if annex["container"] == container:
            return annex
    raise ValueError("Travail introuvable : actualise la page.")


def ticket_annexes_root(project):
    return project_odoo_root(project) / "annexes"


def add_annex_worktree(job, creator, root, worktree, branch, base):
    """Worktree de `branch` : reprise de la branche locale ou du serveur, sinon créée depuis `base`."""

    def git(*arguments, timeout=60):
        return checkout_git(creator, root, *arguments, timeout=timeout)

    git_dir = git_checkouts.git_directory(root)
    shallow = bool(git_dir) and (git_checkouts.common_directory(git_dir) / "shallow").exists()

    def fetch(name, depth):
        return git(
            "fetch",
            *(("--depth", "1") if depth else ()),
            "--no-tags",
            "origin",
            f"+refs/heads/{name}:refs/remotes/origin/{name}",
            timeout=300,
        )

    local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    job.add(f"Recherche de la branche {branch} sur le serveur…")
    remote = fetch(branch, shallow and not local)[0] == 0
    path = creator.command_path(worktree)
    if local:
        arguments = ("worktree", "add", path, branch)
        job.add(f"Branche locale {branch} reprise.")
    elif remote:
        # Clone d'une seule branche : la branche du ticket doit être ajoutée au suivi pour --track.
        code, refspecs = git("config", "--get-all", "remote.origin.fetch")
        if code or "refs/heads/*" not in refspecs:
            git("remote", "set-branches", "--add", "origin", branch)
        arguments = ("worktree", "add", "--track", "-b", branch, path, f"origin/{branch}")
        job.add(f"Branche {branch} reprise du serveur.")
    else:
        if not base:
            raise RuntimeError(f"{root.name} n'est sur aucune branche : impossible de savoir d'où partir.")
        code, output = fetch(base, shallow)
        if code:
            raise repository_clone_error(output)
        arguments = ("worktree", "add", "--no-track", "-b", branch, path, f"origin/{base}")
        job.add(f"Nouvelle branche {branch} créée depuis {base}.")
        if base == "dev":
            job.add(
                "Attention : dev porte des tâches non livrées ; une branche de ticket ou de tâche part normalement de la production."
            )
    worktree.parent.mkdir(parents=True, exist_ok=True)
    code, output = git(*arguments, timeout=120)
    if code:
        raise RuntimeError(f"Git refuse de préparer le dossier du travail : {output.strip()[-400:]}")


def ticket_branch_repositories(project):
    """Clones Git d'addons-store où la branche d'un ticket peut vivre (ni Odoo ni Enterprise)."""
    storage = project_addons_storage_parent(project)
    try:
        children = sorted(storage.iterdir(), key=lambda item: item.name.lower())
    except OSError:
        return []
    return [
        child
        for child in children
        if child.name not in ENTERPRISE_REPOSITORY_NAMES and git_checkouts.git_directory(child) is not None
    ]


def repository_ticket_branches(creator, root, ref):
    code, remote = repository_ls_remote(creator, {"kind": "git", "root": root}, "refs/heads/*", timeout=20)
    _code, local = checkout_git(creator, root, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    return code == 0, ticket_annexes.ticket_branches(remote if code == 0 else "", local.split(), ref)


def ticket_branches(project, ref):
    """Branches du ticket `ref` dans tous les dépôts du projet, lues sur GitLab et sur le poste."""
    project = validate_project(project)
    ref = ticket_annexes.normalize_ref(ref)
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    roots = ticket_branch_repositories(project)
    matches, unreachable = [], []
    with ThreadPoolExecutor(max_workers=REPOSITORY_UPDATE_WORKERS, thread_name_prefix="ticket-branches") as executor:
        results = executor.map(lambda root: repository_ticket_branches(creator, root, ref), roots)
        for root, (reached, found) in zip(roots, results, strict=True):
            if not reached:
                unreachable.append(root.name)
            matches += [{"repository": str(safe_resolve(root)), "name": root.name, **item} for item in found]
    return {"ref": ref, "matches": matches, "unreachable": unreachable}


def ticket_branches_view(request):
    return ticket_branches(request.param("project"), request.handler.read_json().get("ref", ""))


def annex_changed_modules(job, creator, root, worktree, base):
    """Modules que la branche du ticket modifie par rapport à `base`, comparés fichier par fichier.

    Une comparaison des deux versions, pas de l'historique : les clones partiels n'en ont pas.
    Les changements arrivés sur `base` depuis le départ de la branche comptent aussi.
    """
    if not base:
        return []
    git_dir = git_checkouts.git_directory(root)
    shallow = bool(git_dir) and (git_checkouts.common_directory(git_dir) / "shallow").exists()
    checkout_git(
        creator,
        root,
        "fetch",
        *(("--depth", "1") if shallow else ()),
        "--no-tags",
        "origin",
        f"+refs/heads/{base}:refs/remotes/origin/{base}",
        timeout=300,
    )
    code, output = checkout_git(creator, worktree, "diff", "--name-only", f"origin/{base}", "HEAD")
    if code:
        job.add(f"Modules modifiés introuvables (comparaison avec {base} impossible) : à mettre à jour à la main.")
        return []
    return ticket_annexes.changed_modules(
        output.splitlines(), lambda name: (worktree / name / "__manifest__.py").is_file()
    )


def clone_annex_repository(job, creator, url, branch, checkout):
    """Clone de `url` sur `branch`, pour une branche trouvée dans un dépôt GitLab hors du projet."""
    checkout.parent.mkdir(parents=True, exist_ok=True)
    job.add(f"Téléchargement de la branche {branch}…")
    clone = creator.git(
        *REPOSITORY_GIT_OPTIONS, "clone", "--no-tags", "--branch", branch, "--", url, creator.command_path(checkout)
    )
    code, output = creator.project_service.capture(clone, cwd=creator.command_cwd, timeout=600)
    if code:
        raise repository_clone_error(output)


def create_ticket_annex_job(
    job, project, ref, subject, repository, database, copy, master_pwd, branch="", repository_url="", base=""
):
    project = validate_project(project)
    ref = ticket_annexes.normalize_ref(ref)
    if branch:
        # Branche trouvée par la recherche : son nom est repris tel quel.
        if not ticket_annexes.ref_matches(branch, ref):
            raise ValueError(f"La branche {branch} ne correspond pas à {ref}.")
        branch = validate_git_ref(branch)
    else:
        branch = ticket_annexes.branch_name(ref, subject)
    container = ticket_annexes.annex_container(project, ref)
    if container_status(container) != "absent":
        raise RuntimeError(f"Le travail {ref} existe déjà dans {project}.")
    if repository_url:
        # Branche trouvée sur GitLab dans un dépôt que le projet n'a pas : il est cloné dans le dossier du travail.
        if not branch:
            raise ValueError("Branche attendue pour un dépôt hors du projet.")
        repository_url = validate_gitlab_repository(repository_url)
        base = validate_git_ref(base) if base else ""
    else:
        target = switchable_repository(project, repository)
        if target["kind"] != "git" or target["core"]:
            raise ValueError("Choisis un dépôt de modules suivi par Git (ni Odoo ni Enterprise).")
        base = target["branch"]
    service = project_service()
    service.start_project(project, log=job.add)
    if copy:
        copy_name = f"{database}_{ref.lower()}"
        if copy_name in set(list_databases_for(project)):
            job.add(f"Base {copy_name} déjà présente : elle est reprise.")
        else:
            duplicate_database_job(job, project, database, copy_name, master_pwd)
        database = copy_name
    else:
        project, database = existing_odoo_database(project, database)

    creator = ProjectCreator(SETTINGS, WORKSPACE, service)
    name = repository_url.rsplit("/", 1)[-1].removesuffix(".git") if repository_url else target["root"].name
    relative = Path("odoo") / "annexes" / ref.lower() / name
    worktree = WORKSPACE / project / relative
    # Dépôt hors du projet : le clone est à la fois le dépôt et le dossier du travail.
    root = worktree if repository_url else target["root"]
    if worktree.exists():
        job.add(f"Dossier du travail déjà présent, repris tel quel : {worktree}")
    elif repository_url:
        clone_annex_repository(job, creator, repository_url, branch, worktree)
    else:
        add_annex_worktree(job, creator, root, worktree, branch, base)
    modules = annex_changed_modules(job, creator, root, worktree, base)
    if modules:
        job.add(f"Modules modifiés par {branch} : {', '.join(modules)}.")
    else:
        job.add(f"Aucun module modifié par {branch} par rapport à {base or '?'} pour l'instant.")

    main = next(iter(inspect_containers(f"odoo-{project}")), None)
    if not main:
        raise RuntimeError("Conteneur Odoo du projet introuvable : démarre le projet puis relance.")
    main["addons_path"] = service.odoo_addons_paths(project)
    common = (
        project,
        ref,
        branch,
        database,
        worktree,
        f"./{relative.as_posix()}",
        str(root),
        main,
        TRAEFIK_NETWORK,
        ODOO_CLI_FUNCTION,
        modules,
    )
    if modules:
        # Avant le serveur : la base porte déjà le code du ticket quand la recette commence.
        job.add(f"Mise à jour de {', '.join(modules)} sur {database}…")
        update = ticket_annexes.annex_run_arguments(*common, update_only=True)
        if run_stream(job, docker_command(SETTINGS, *update), cwd=WORKSPACE / project) != 0:
            job.add(
                "Attention : la mise à jour des modules a échoué (voir ci-dessus). Le serveur démarre quand même "
                "pour que tu puisses regarder ; relance la mise à jour depuis l'onglet Travaux une fois corrigé."
            )
        else:
            job.add(
                "Un module nouveau sur cette branche et jamais installé dans la base s'installe depuis "
                "les Applications d'Odoo."
            )
    arguments = ticket_annexes.annex_run_arguments(*common)
    job.add(f"Démarrage du serveur de {ref}…")
    if run_stream(job, docker_command(SETTINGS, *arguments), cwd=WORKSPACE / project) != 0:
        raise RuntimeError("Docker n'a pas pu démarrer le serveur du travail.")
    invalidate_traefik_detection()
    url = url_with_port(f"http://{ticket_annexes.annex_host(project, ref)}/", detected_traefik()["http_port"])
    job.add(f"Serveur prêt dans quelques secondes : {url} (branche {branch}, base {database}).")
    job.result = {
        "kind": "ticket_annex",
        "container": container,
        "url": url,
        "branch": branch,
        "database": database,
        "modules": modules,
    }


def remove_annex_clone(job, creator, worktree, branch):
    """Clone d'un dépôt hors du projet : retiré seulement si rien n'y est perdu (ni modifié ni à envoyer)."""
    code, changes = checkout_git(creator, worktree, "status", "--porcelain")
    unsent_code, unsent = checkout_git(creator, worktree, "log", "--branches", "--not", "--remotes", "--oneline")
    if code or unsent_code or changes.strip() or unsent.strip():
        job.add(f"Dossier du travail gardé ({worktree}) : il porte des changements pas encore envoyés sur GitLab.")
        return
    shutil.rmtree(worktree)
    job.add(f"Dossier du travail retiré. La branche {branch} reste sur GitLab.")
    try:
        worktree.parent.rmdir()
    except OSError:
        pass


def remove_annex_worktree(job, project, annex):
    worktree, repository = Path(annex["source"]), annex["repository"]
    if not repository or not worktree.resolve().is_relative_to(ticket_annexes_root(project).resolve()):
        return
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    if Path(repository).resolve() == worktree.resolve():
        remove_annex_clone(job, creator, worktree, annex["branch"])
        return
    # Sans --force : Git refuse s'il reste des fichiers modifiés, qui restent alors sur le disque.
    code, output = checkout_git(creator, Path(repository), "worktree", "remove", creator.command_path(worktree))
    if code:
        job.add(f"Dossier du travail gardé ({worktree}) : {output.strip()[-300:]}")
        return
    job.add(f"Dossier du travail retiré. La branche {annex['branch']} reste dans le dépôt {Path(repository).name}.")
    try:
        worktree.parent.rmdir()
    except OSError:
        pass


def ticket_annex_job(job, project, container, operation, modules=""):
    project = validate_project(project)
    annex = project_ticket_annex(project, container)
    service = project_service()
    if operation == "start":
        service.start_project(project, log=job.add)
        code = run_stream(job, docker_command(SETTINGS, "start", container))
    elif operation == "stop":
        code = run_stream(job, docker_command(SETTINGS, "stop", container))
    elif operation == "update":
        if not annex["managed"]:
            raise ValueError("Serveur lancé hors du gestionnaire : ses modules se mettent à jour à la main.")
        if annex["state"] != "running":
            raise RuntimeError("Démarre le serveur du travail avant de mettre ses modules à jour.")
        arguments = [
            *ticket_annexes.annex_odoo_arguments(service.odoo_addons_paths(project), annex["database"]),
            "-u",
            modules,
            "--stop-after-init",
            "--no-http",
        ]
        job.add(f"Mise à jour de {modules} sur {annex['database']}…")
        code = run_stream(
            job,
            docker_command(
                SETTINGS, "exec", container, "sh", "-c", ODOO_CLI_FUNCTION + "odoo_cli " + shlex.join(arguments)
            ),
        )
        if code == 0:
            # Le serveur en marche garde l'ancien état des modules jusqu'à son redémarrage.
            code = run_stream(job, docker_command(SETTINGS, "restart", container))
    elif operation == "delete":
        code = run_stream(job, docker_command(SETTINGS, "rm", "-f", container))
        if code == 0 and annex["managed"]:
            remove_annex_worktree(job, project, annex)
        if code == 0 and annex["database"]:
            job.add(f"La base {annex['database']} est gardée ; elle se supprime depuis l'onglet Bases.")
    else:
        raise ValueError("Opération inconnue.")
    invalidate_traefik_detection()
    if code:
        raise RuntimeError(f"Docker a refusé l'opération sur {container}.")


AUTO_STOP_CHECK_SECONDS = 10 * 60


def running_projects_started_at(projects):
    """Heure du dernier démarrage de chaque projet allumé ; vide si Docker ne répond pas."""
    names = [name for project in projects for name in (f"odoo-{project}", f"postgresql-{project}")]
    running = [name for name, state in container_statuses(names).items() if state == "running"]
    if not running:
        return {}
    code, output = run_capture(
        docker_command(SETTINGS, "inspect", "-f", "{{.Name}}|{{.State.StartedAt}}", *running), timeout=15
    )
    return performance.projects_started_at(output, projects) if code == 0 else {}


def auto_stop_after_seconds():
    return SETTINGS.auto_stop_hours * 60 * 60


def auto_stop_projects(now=None):
    """Arrête les projets allumés depuis plus de la durée choisie, sauf ceux qu'une action occupe."""
    if not SETTINGS.auto_stop_projects or not docker_available()[0]:
        return []
    now = time.time() if now is None else now
    started = running_projects_started_at(project_dirs())
    with JOBS_LOCK:
        busy = {job.project for job in JOBS.values() if job.status in JOB_UNFINISHED_STATUSES}
    created = []
    for project, started_at in started.items():
        if project in busy or now - started_at < auto_stop_after_seconds():
            continue
        job = Job(f"Arrêter {project}", stop_project_job, (project,), project=project)
        job.add(
            f"Arrêt automatique : projet allumé depuis plus de {SETTINGS.auto_stop_hours} heures"
            " (réglable dans les paramètres)."
        )
        created.append(job)
    return created


def auto_stop_loop():
    while True:
        time.sleep(AUTO_STOP_CHECK_SECONDS)
        try:
            auto_stop_projects()
        except Exception:
            traceback.print_exc()


def project_resources_payload():
    """Processeur et mémoire pris par chaque projet allumé, comme l'onglet Conteneurs de Docker Desktop."""
    # `docker stats` attend deux mesures (1 à 2 s) pour calculer le processeur : le reste se lit pendant ce temps.
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="docker-stats") as executor:
        stats = executor.submit(
            run_capture,
            docker_command(SETTINGS, "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}"),
            timeout=20,
        )
        docker_memory, docker_cpus = project_service().docker_resources()
        host = performance.host_resources()
        projects = project_dirs()
        started = running_projects_started_at(projects)
        code, output = stats.result()
    if code != 0:
        raise RuntimeError("Docker ne répond pas : impossible de lire ce que prennent les projets.")
    # Parts de l'ordinateur entier ; à défaut de pouvoir le lire, celles de Docker.
    memory, cpus = host["memory"] or docker_memory, host["cpus"] or docker_cpus
    rows = performance.project_resources(output, projects, cpus, memory)
    for row in rows:
        row["started_at"] = started.get(row["name"])
    docker_cpu, docker_used = performance.stats_totals(output)
    return {
        "host": {"memory": memory, "cpus": cpus},
        "docker": {
            "memory": docker_memory,
            "cpus": docker_cpus,
            "memory_used": docker_used,
            "cpu_percent": round(docker_cpu / cpus, 1) if cpus else 0.0,
            "memory_percent": round(docker_used * 100 / memory, 1) if memory else 0.0,
        },
        "auto_stop_after": auto_stop_after_seconds() if SETTINGS.auto_stop_projects else None,
        "projects": rows,
    }


def addon_links_wsl_distribution(*directories, creating=False):
    """Distribution WSL qui porte les liens d'addons de ces dossiers, sinon None.

    Windows ne voit pas les liens créés par WSL : `exists()` et `is_symlink()`
    renvoient False, puis `symlink_to` échoue (WinError 183). Un lien Windows
    relatif est en revanche suivi par Docker Desktop : WSL ne sert que pour un
    workspace WSL, un dossier qui contient encore des liens WSL, ou une création
    que Windows refuse (mode développeur désactivé). Même règle que ProjectCreator.
    """
    if platform_id() != "windows":
        return None
    if active_workspace_wsl_context() or SETTINGS.execution_mode == "wsl":
        return active_wsl_distribution()
    needs_wsl = any(contains_wsl_symlink(directory) for directory in directories) or (
        creating and not all(native_symlinks_supported(directory) for directory in directories)
    )
    if not needs_wsl:
        return None
    return SETTINGS.wsl_distribution if wsl_shell_available(SETTINGS.wsl_distribution) else None


def wsl_entry_path(path, distribution):
    # Seul le parent est traduit : résoudre l'entrée suivrait le lien vers sa cible.
    path = Path(path)
    return wsl_execution_path(path.parent, distribution).rstrip("/") + "/" + path.name


def run_wsl_script(distribution, script, arguments, error):
    code, output = run_capture(
        [*wsl_command_prefix(distribution), "sh", "-c", script, "odoo-manager", *arguments],
        cwd=workspace_tool_cwd(),
        timeout=30,
    )
    if code != 0:
        raise RuntimeError(f"{error} : {output.strip()[:300] or f'code {code}'}")
    return output


ADDON_LINK_STATUS_CHUNK = 100  # Paires par appel WSL : reste sous la limite de ligne de commande Windows.


def addon_link_statuses(pairs):
    """États de plusieurs liens en un appel WSL par lot ; voir addon_link_status."""
    pairs = list(pairs)
    distribution = addon_links_wsl_distribution(*{Path(link).parent for link, _target in pairs})
    if distribution is None:
        return [addon_link_status_native(link, target) for link, target in pairs]
    script = (
        'while [ "$#" -gt 1 ]; do link=$1; target=$2; shift 2; '
        'if [ -L "$link" ]; then '
        'if [ "$(readlink -f -- "$link")" = "$(readlink -f -- "$target")" ]; then state=matching; else state=different; fi; '
        'printf "%s\\t%s\\n" "$state" "$(readlink -- "$link")"; '
        'elif [ -e "$link" ]; then printf "other\\t\\n"; else printf "missing\\t\\n"; fi; done'
    )
    statuses = []
    for index in range(0, len(pairs), ADDON_LINK_STATUS_CHUNK):
        chunk = pairs[index : index + ADDON_LINK_STATUS_CHUNK]
        arguments = [
            value
            for link, target in chunk
            for value in (wsl_entry_path(link, distribution), wsl_entry_path(target, distribution))
        ]
        output = run_wsl_script(distribution, script, arguments, "Lecture des liens d'addons impossible depuis WSL")
        lines = output.strip("\n").split("\n") if output.strip() else []
        if len(lines) != len(chunk):
            raise RuntimeError("Réponse incomplète de WSL pendant la lecture des liens d'addons.")
        for line in lines:
            state, _, value = line.partition("\t")
            if state not in {"missing", "matching", "different", "other"}:
                raise RuntimeError(f"Réponse inattendue de WSL pour les liens d'addons : {line[:200]}")
            statuses.append((state, value))
    return statuses


def addon_link_status(link_path, expected_target):
    """Retourne (état, valeur du lien) ; état : missing, matching, different ou other."""
    return addon_link_statuses([(link_path, expected_target)])[0]


def addon_link_status_native(link_path, expected_target):
    if link_path.is_symlink():
        matching = link_path.resolve(strict=False) == Path(expected_target).resolve(strict=False)
        return ("matching" if matching else "different"), os.readlink(link_path)
    return ("other" if link_path.exists() else "missing"), ""


def create_addon_link(link_path, link_value):
    distribution = addon_links_wsl_distribution(link_path.parent, creating=True)
    if distribution is None:
        link_path.symlink_to(link_value, target_is_directory=True)
        return
    # Lien Linux relatif : c'est Odoo, dans Docker, qui le suit.
    run_wsl_script(
        distribution,
        'ln -s -- "$1" "$2"',
        [str(link_value).replace("\\", "/"), wsl_entry_path(link_path, distribution)],
        f"Création du lien {link_path.name} impossible via WSL",
    )


def remove_module_entry(path):
    distribution = addon_links_wsl_distribution(path.parent)
    if distribution is not None:
        run_wsl_script(
            distribution,
            'rm -rf -- "$1"',
            [wsl_entry_path(path, distribution)],
            f"Suppression de {path.name} impossible via WSL",
        )
    elif path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def move_module_entry(source, destination):
    distribution = addon_links_wsl_distribution(source.parent, destination.parent)
    if distribution is None:
        shutil.move(str(source), str(destination))
        return
    run_wsl_script(
        distribution,
        'mv -- "$1" "$2"',
        [wsl_entry_path(source, distribution), wsl_entry_path(destination, distribution)],
        f"Déplacement de {source.name} impossible via WSL",
    )


def managed_module_copy_ready(project, module_name, storage_path):
    expected_path = project_addons_storage_parent(project) / module_name
    if storage_path.absolute() != expected_path.absolute():
        return False
    if storage_path.is_symlink() or not storage_path.is_dir():
        return False
    return (storage_path / "__manifest__.py").is_file() or (storage_path / "__openerp__.py").is_file()


class ModuleChangeJournal:
    """Ce qu'un import de modules a créé ou remplacé, pour le défaire s'il est arrêté."""

    def __init__(self):
        self.created = []
        self.backups = []

    def rollback(self, job):
        for path in reversed(self.created):
            remove_module_entry(path)
        for target, backup in reversed(self.backups):
            move_module_entry(backup, target)
        job.add("Import arrêté : modules copiés retirés, versions précédentes restaurées.")


def copy_module_to_storage(job, project, module_path, replace_existing=False, journal=None):
    module_name = module_path.name
    validate_modules(module_name)
    storage_parent = project_addons_storage_parent(project)
    link_path = project_addons_link_parent(project) / module_name
    storage_path = storage_parent / module_name
    storage_parent.mkdir(parents=True, exist_ok=True)

    source_path = module_path.resolve()
    if storage_path.exists() or storage_path.is_symlink():
        if storage_path.resolve(strict=False) == source_path:
            job.add(f"Module déjà dans addons-store: {storage_path}")
            return storage_path
        if not replace_existing:
            raise RuntimeError(f"Le module existe déjà dans addons-store du projet: {storage_path}")
        if addon_link_status(link_path, storage_path)[0] == "missing":
            raise RuntimeError(
                f"Remplacement refusé pour {module_name}: un dossier existe déjà dans odoo/addons-store sans lien géré."
            )
        backup = backup_existing_module(job, project, storage_path)
        if journal is not None:
            journal.backups.append((storage_path, backup))

    ignore = shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".DS_Store")
    if journal is not None:
        journal.created.append(storage_path)
    shutil.copytree(source_path, storage_path, symlinks=True, ignore=ignore)
    job.add(f"Module copié dans addons-store: {source_path} -> {storage_path}")
    return storage_path


def ensure_relative_module_link(job, project, module_name, storage_path, replace_existing=False, journal=None):
    link_parent = project_addons_link_parent(project)
    link_parent.mkdir(parents=True, exist_ok=True)
    link_path = link_parent / module_name
    link_value = Path(os.path.relpath(storage_path, start=link_parent))

    link_state, current = addon_link_status(link_path, storage_path)
    if link_state != "missing":
        if link_state == "matching":
            if current.startswith("/") or Path(current).is_absolute():
                remove_module_entry(link_path)
                create_addon_link(link_path, link_value)
                job.add(f"Lien converti en relatif: {link_path} -> {link_value}")
                return True
            job.add(f"Déjà lié en relatif: {module_name}")
            return False
        info = module_removal_info(project, link_path)
        if not replace_existing:
            raise RuntimeError(f"Le module existe déjà dans le projet: {link_path}")
        if not info["removable"]:
            can_replace_store_link = (
                link_state == "different"
                and info.get("removal_mode") == "protected_store"
                and managed_module_copy_ready(project, module_name, storage_path)
            )
            if not can_replace_store_link:
                raise RuntimeError(f"Remplacement refusé pour {module_name}: {info['removal_note']}")
            job.add(
                f"Lien fourni par un dépôt remplacé par la copie gérée: {link_path} -> {link_value}. "
                "La source du dépôt est conservée."
            )
        backup = backup_existing_module(job, project, link_path)
        if journal is not None:
            journal.backups.append((link_path, backup))

    if journal is not None:
        journal.created.append(link_path)
    create_addon_link(link_path, link_value)
    job.add(f"Lien relatif créé: {link_path} -> {link_value}")
    return True


def incompatible_module_candidates(candidates, odoo_version):
    """Modules prévus pour une autre série d'Odoo que le projet : {nom: série}."""
    incompatible = {}
    for candidate in candidates:
        series = manifest_series_mismatch(read_repository_manifest(candidate), odoo_version)
        if series:
            incompatible[Path(candidate).name] = series
    return incompatible


def install_module_candidates(job, project, candidates, replace_existing=False):
    storage_parent = project_addons_storage_parent(project)
    link_parent = project_addons_link_parent(project)

    if not candidates:
        raise RuntimeError("Aucun module Odoo trouve dans ce dossier.")
    odoo_version = project_odoo_version(project)
    incompatible = incompatible_module_candidates(candidates, odoo_version)
    if incompatible:
        raise RuntimeError(
            f"Import annulé avant toute modification : le projet {project} est en Odoo {odoo_version}.\n"
            + "\n".join(f"• {name} : prévu pour Odoo {series}." for name, series in incompatible.items())
            + "\nVérifie le projet choisi, ou prends la version du module faite pour Odoo "
            + f"{odoo_version}."
        )

    job.add(f"Dossier addons-store modules: {storage_parent}")
    job.add(f"Dossier liens Odoo: {link_parent}")

    linked = 0
    skipped = 0
    journal = ModuleChangeJournal()
    try:
        for module_path in candidates:
            module_path = module_path.resolve()
            storage_path = copy_module_to_storage(
                job,
                project,
                module_path,
                replace_existing=replace_existing,
                journal=journal,
            )
            changed = ensure_relative_module_link(
                job,
                project,
                storage_path.name,
                storage_path,
                replace_existing=replace_existing,
                journal=journal,
            )
            if changed:
                linked += 1
            else:
                skipped += 1
    except job_control.JobCancelled:
        journal.rollback(job)
        clear_project_module_cache(project)
        raise

    clear_project_module_cache(project)
    try:
        forget_imported_sources(project, [Path(module_path).name for module_path in candidates])
    except OSError:
        pass
    job.add(f"Terminé. Modules préparés: {linked}. Déjà présents: {skipped}.")
    job.add("Installe ou mets à jour le module depuis l'interface.")


def link_module_candidates(job, project, candidates, replace_existing=False):
    install_module_candidates(job, project, candidates, replace_existing=replace_existing)


def wsl_addon_link_targets(project, module_names):
    """Resolve odoo/addons links from WSL, which Windows Python cannot read (WinError 1920)."""
    context = active_workspace_wsl_context()
    distribution = context.distribution if context else SETTINGS.wsl_distribution
    link_parent = wsl_execution_path(project_addons_link_parent(project), distribution).rstrip("/")
    script = (
        'parent=$1; shift; for name do child="$parent/$name"; '
        '[ -L "$child" ] || continue; '
        'target=$(readlink -f -- "$child" 2>/dev/null) || continue; '
        'printf "%s\\t%s\\n" "$name" "$(wslpath -w "$target" 2>/dev/null || printf "%s" "$target")"; '
        "done"
    )
    code, output = run_capture(
        [*wsl_command_prefix(distribution), "sh", "-c", script, "odoo-manager", link_parent, *module_names],
        cwd=workspace_tool_cwd(),
        timeout=30,
    )
    if code != 0:
        raise RuntimeError(output.strip() or "Lecture des liens d'addons impossible depuis WSL.")
    return {
        name: Path(target) for name, target in (line.split("\t", 1) for line in output.splitlines() if "\t" in line)
    }


def normalize_module_layout_for_action(job, project, module_names):
    link_parent = project_addons_link_parent(project)
    storage_parent = project_addons_storage_parent(project)
    legacy_storage_parent = project_legacy_addons_storage_parent(project)
    unreadable = []

    for module_name in module_names:
        link_path = link_parent / module_name
        storage_path = storage_parent / module_name
        try:
            present = link_path.exists() or link_path.is_symlink()
        except OSError:
            unreadable.append(module_name)
            continue
        if not present:
            continue

        if link_path.is_symlink():
            target = link_path.resolve(strict=False)
            if path_is_relative_to(target, storage_parent.resolve()):
                continue
            if path_is_direct_child_of(target, legacy_storage_parent):
                copied = copy_module_to_storage(job, project, target, replace_existing=False)
                ensure_relative_module_link(job, project, module_name, copied, replace_existing=True)
                job.add(f"Layout module migré vers addons-store avant action Odoo: {module_name}")
                continue
            if not target.exists():
                job.add(f"Layout non normalisé pour {module_name}: cible absente {target}")
                continue
            if storage_path.exists() or storage_path.is_symlink():
                if not (storage_path / "__manifest__.py").exists() and not (storage_path / "__openerp__.py").exists():
                    job.add(
                        f"Layout non normalisé pour {module_name}: dossier addons-store existant sans manifest {storage_path}"
                    )
                    continue
                ensure_relative_module_link(job, project, module_name, storage_path, replace_existing=True)
                job.add(f"Lien migré vers le dossier addons-store existant: {module_name}")
                continue
            copied = copy_module_to_storage(job, project, target, replace_existing=False)
            ensure_relative_module_link(job, project, module_name, copied, replace_existing=True)
            job.add(f"Layout module normalisé avant action Odoo: {module_name}")
            continue

        if link_path.is_dir():
            if storage_path.exists() or storage_path.is_symlink():
                job.add(f"Layout non normalisé pour {module_name}: dossier addons-store déjà présent {storage_path}")
                continue
            storage_parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(link_path), str(storage_path))
            job.add(f"Dossier addon déplacé vers addons-store: {link_path} -> {storage_path}")
            ensure_relative_module_link(job, project, module_name, storage_path, replace_existing=True)

    if not unreadable:
        return
    # Links written by WSL work for Odoo in Docker; only their layout check needs
    # WSL. Never move or replace what Windows cannot inspect.
    targets = {}
    if platform_id() == "windows":
        try:
            targets = wsl_addon_link_targets(project, unreadable)
        except RuntimeError as exc:
            job.add(f"Liens WSL non vérifiés : {exc}")
    storage_prefix = os.path.normcase(str(storage_parent.resolve())) + os.sep
    for module_name in unreadable:
        target = targets.get(module_name)
        if target is not None and os.path.normcase(str(target)).startswith(storage_prefix):
            continue
        job.add(f"Layout non normalisé pour {module_name}: entrée illisible depuis Windows, laissée inchangée.")


def enterprise_addons_roots(project):
    storage = project_addons_storage_parent(project)
    return tuple(path for path in (storage / "odoo_entreprise", storage / "odoo_enterprise") if path.is_dir())


def ensure_enterprise_module_links(job, project):
    project = validate_project(project)
    roots = enterprise_addons_roots(project)
    if not roots:
        raise RuntimeError(
            "Aucun dossier Odoo Enterprise trouvé dans addons-store/odoo_entreprise ou addons-store/odoo_enterprise."
        )

    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    candidates = {}
    for root in roots:
        for module_path in creator.module_directories(root):
            previous = candidates.get(module_path.name)
            if previous is not None and previous.resolve() != module_path.resolve():
                raise RuntimeError(
                    f"Module Enterprise dupliqué dans plusieurs dossiers : {module_path.name} ({previous} et {module_path})."
                )
            candidates[module_path.name] = module_path
    if not candidates:
        raise RuntimeError("Le dossier Odoo Enterprise ne contient aucun module reconnaissable.")

    link_parent = project_addons_link_parent(project)
    link_parent.mkdir(parents=True, exist_ok=True)
    states = creator.module_link_states(candidates, link_parent)
    conflicts = [name for name, state in states.items() if state == "conflict"]
    provided = sorted(name for name, state in states.items() if state == "provided")
    missing_before = sum(state == "missing" for state in states.values())
    if conflicts:
        raise RuntimeError(
            "Liens Enterprise non modifiés car des dossiers ou liens cassés d'une autre source "
            f"occupent odoo/addons ({len(conflicts)}) : " + ", ".join(sorted(conflicts))
        )
    if provided:
        job.add(
            f"{len(provided)} module(s) Enterprise déjà fourni(s) par une autre source dans odoo/addons, conservé(s) : "
            + ", ".join(provided[:20])
            + (" …" if len(provided) > 20 else "")
        )

    for root in roots:
        creator.link_modules(root, link_parent, log=job.add, replace=False)

    states = creator.module_link_states(candidates, link_parent)
    missing_after = [name for name, state in states.items() if state not in {"correct", "provided"}]
    if missing_after:
        raise RuntimeError("Création des liens Enterprise incomplète : " + ", ".join(sorted(missing_after)))
    clear_project_module_cache(project)
    job.add(
        f"Liens Enterprise vérifiés : {len(candidates)} module(s), {missing_before} lien(s) créé(s), aucun conflit."
    )
    return set(candidates)


def repair_enterprise_links_job(job, project):
    ensure_enterprise_module_links(job, project)
    job.add("Vérification des liens symboliques Enterprise terminée.")


def wsl_link_parents(project):
    """Dossiers d'addons qui contiennent des liens WSL ou une conversion interrompue."""
    return [
        parent
        for parent in module_parent_candidates(project)
        if contains_wsl_symlink(parent) or (parent / MIGRATION_JOURNAL_NAME).is_file()
    ]


def addon_links_snapshot(project):
    """État des liens d'addons hérités de WSL, pour proposer leur conversion."""
    project = validate_project(project)
    if platform_id() != "windows" or active_workspace_wsl_context():
        return {"supported": False, "wsl_links": 0, "interrupted": False, "native_symlinks": True}
    parents = wsl_link_parents(project)
    return {
        "supported": True,
        "wsl_links": sum(len(wsl_symlinks(parent)) for parent in parents),
        "interrupted": any((parent / MIGRATION_JOURNAL_NAME).is_file() for parent in parents),
        "native_symlinks": all(native_symlinks_supported(parent) for parent in parents),
    }


def convert_wsl_addon_links_job(job, project):
    project = validate_project(project)
    if platform_id() != "windows":
        raise RuntimeError("La conversion des liens WSL ne concerne que Windows.")
    if active_workspace_wsl_context():
        raise RuntimeError("Le dossier des projets est dans WSL : ses liens Linux sont attendus et restent inchangés.")
    parents = wsl_link_parents(project)
    if not parents:
        job.add("Aucun lien WSL à convertir : les modules sont déjà lus directement par Windows.")
        return
    if container_status(f"odoo-{project}") == "running":
        raise RuntimeError(
            "Arrête le projet avant de convertir ses liens : Odoo lit ces dossiers pendant son exécution."
        )
    if not all(native_symlinks_supported(parent) for parent in parents):
        raise RuntimeError(
            "Windows refuse la création de liens symboliques. Active le mode développeur "
            "(Paramètres > Système > Espace développeurs), puis relance la conversion."
        )

    converted = 0
    problems = []
    for parent in parents:
        job.add(f"Conversion des liens WSL de {parent}...")
        result = convert_wsl_symlinks(parent, log=job.add)
        converted += result["converted"]
        problems.extend(f"{name} : {reason}" for name, reason in (*result["skipped"], *result["failures"]))
    clear_project_module_cache(project)
    job.add(f"{converted} lien(s) converti(s) en liens Windows relatifs, lisibles par Windows et par Docker.")
    if problems:
        raise RuntimeError(
            f"{len(problems)} lien(s) non converti(s), relance la conversion après vérification : "
            + " ; ".join(problems[:10])
            + (" …" if len(problems) > 10 else "")
        )
    job.add("La liste des modules est désormais lue directement par Windows, sans WSL.")


def wsl_module_graph(project):
    """Lit tous les manifestes depuis WSL en une commande.

    Windows ne traverse pas les liens symboliques créés par WSL dans odoo/addons
    (WinError 1920) : lus depuis Windows, ces manifestes semblaient vides et le
    graphe perdait toutes ses dépendances.
    """
    distribution = active_wsl_distribution()
    linux_candidates = [wsl_execution_path(path, distribution) for path in module_parent_candidates(project)]
    script = (
        'found_parent=0; for parent do [ -d "$parent" ] && found_parent=1; done; '
        '[ "$found_parent" -eq 1 ] || { echo "Aucun dossier addons lisible depuis WSL." >&2; exit 3; }; '
        'for parent do [ -d "$parent" ] || continue; '
        'find "$parent" -mindepth 1 -maxdepth 1 \\( -type d -o -type l \\) -print 2>/dev/null | '
        "while IFS= read -r child; do "
        'for manifest in "$child/__manifest__.py" "$child/__openerp__.py"; do '
        '[ -f "$manifest" ] || continue; '
        'printf "\\n%s%s\\n" "$marker" "${child##*/}"; cat -- "$manifest" 2>/dev/null; break; '
        "done; done; done"
    )
    code, output = run_capture(
        [
            *wsl_command_prefix(distribution),
            "sh",
            "-c",
            "marker=$1; shift; " + script,
            "odoo-manager",
            MANIFEST_RECORD_MARKER,
            *linux_candidates,
        ],
        cwd=workspace_tool_cwd(),
        timeout=60,
    )
    if code != 0:
        detail = "délai dépassé" if code == 124 else (output.strip()[:300] or f"code {code}")
        raise RuntimeError(f"Impossible de lire les manifestes des modules depuis WSL : {detail}")
    return module_graph_from_records(output, SAFE_MODULE_RE)


def project_module_graph(project):
    if active_workspace_wsl_context():
        return wsl_module_graph(project)
    if project_reads_modules_through_wsl(project):
        try:
            return wsl_module_graph(project)
        except RuntimeError:
            pass  # Même repli que module_dirs lorsque WSL est momentanément indisponible.
    return module_graph_from_paths(module_dirs(project))


def module_dependency_graph(project):
    now = time.time()
    with MODULE_CACHE_LOCK:
        cached = MODULE_GRAPH_CACHE.get(project)
        if cached and now - cached["created_at"] < MODULE_GRAPH_TTL_SECONDS:
            return cached["graph"]
    graph = project_module_graph(project)
    with MODULE_CACHE_LOCK:
        MODULE_GRAPH_CACHE[project] = {"created_at": now, "graph": graph}
    return graph


def socle_preset_modules(preset_ids):
    return list(dict.fromkeys(module_name for preset_id in preset_ids for module_name in SOCLE_PRESETS[preset_id][1]))


def socle_catalog(project, db_name):
    graph = module_dependency_graph(project)
    states = installed_modules(project, db_name) if db_name else {}
    apps = []
    for app_id, label, section, modules in SOCLE_APPS:
        missing = [name for name in modules if name not in graph]
        installed = [name for name in modules if states.get(name, {}).get("state") == "installed"]
        extra = 0
        if not missing and len(installed) < len(modules):
            plan = module_install_plan(graph, states, modules)
            extra = len(plan["dependencies"]) + len(plan["auto_installed"])
        apps.append(
            {
                "id": app_id,
                "label": label,
                "section": section,
                "modules": list(modules),
                "missing": missing,
                "installed_modules": installed,
                "extra_count": extra,
            }
        )
    return {
        "sections": [{"id": section_id, "label": label} for section_id, label in SOCLE_SECTIONS],
        "apps": apps,
        "states_available": bool(states),
    }


def socle_install_plan(project, db_name, presets):
    graph = module_dependency_graph(project)
    states = installed_modules(project, db_name)
    return module_install_plan(graph, states, socle_preset_modules(validate_socle_presets(presets)))


def log_module_install_plan(job, plan):
    if plan["dependencies"]:
        job.add(
            f"Dépendances installées en plus ({len(plan['dependencies'])}) : "
            + ", ".join(item["name"] for item in plan["dependencies"])
        )
    if plan["auto_installed"]:
        job.add(
            f"Modules installés automatiquement par Odoo ({len(plan['auto_installed'])}) : "
            + ", ".join(item["name"] for item in plan["auto_installed"])
        )


def install_socle_job(job, project, db_name, presets):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    preset_ids = validate_socle_presets(presets)
    requested_modules = socle_preset_modules(preset_ids)

    job.add("Vérification et création des liens symboliques Odoo Enterprise...")
    ensure_enterprise_module_links(job, project)
    graph = project_module_graph(project)
    missing = [name for name in requested_modules if name not in graph]
    if missing:
        raise RuntimeError("Modules requis absents du projet : " + ", ".join(missing))

    states = installed_modules(project, db_name)
    pending = [name for name in requested_modules if states.get(name, {}).get("state") != "installed"]
    already_installed = [name for name in requested_modules if name not in pending]
    if already_installed:
        job.add("Modules déjà installés : " + ", ".join(already_installed))
    if not pending:
        job.add("Le socle sélectionné est déjà entièrement installé.")
        return
    plan = module_install_plan(graph, states, pending)
    blocking = plan["missing"] + plan["uninstallable"]
    if blocking:
        raise RuntimeError(
            "Dépendances introuvables ou non installables dans le projet : "
            + ", ".join(f"{item['name']} (requis par {item['required_by']})" for item in blocking)
        )
    job.add("Installation du socle: " + ", ".join(pending))
    log_module_install_plan(job, plan)
    module_command_job(job, "--install-module", project, db_name, ",".join(pending))


def refuse_install_with_missing_dependencies(project, db_name, module_names, job=None):
    """Refuse avant d'arrêter Odoo : un seul module sans sa dépendance fait échouer toute l'installation.

    Le résultat de l'action garde les autres modules : l'interface propose de les installer sans les modules bloqués.
    """
    try:
        graph = project_module_graph(project)
    except (OSError, RuntimeError):
        return  # Lecture impossible : Odoo tranchera lui-même.
    if not graph:
        return
    plan = module_install_plan(graph, installed_modules(project, db_name), module_names)
    blocking = plan["missing"] + plan["uninstallable"]
    if not blocking:
        return
    lines = [
        f"{item['required_by']} a besoin de {item['name']}, absent du projet ou non installable."
        if item["required_by"]
        else f"{item['name']} est absent du projet ou non installable."
        for item in blocking
    ]
    blocked = sorted({item["required_by"] or item["name"] for item in blocking} & set(module_names))
    advice = f"Décoche {', '.join(blocked)} ou ajoute d'abord le module manquant au projet." if blocked else ""
    remaining = [name for name in module_names if name not in blocked]
    if job is not None and blocked and remaining:
        job.result = {"kind": "install_without", "database": db_name, "modules": remaining, "skipped": blocked}
    raise RuntimeError("Installation non lancée : " + " ".join(lines) + (f" {advice}" if advice else ""))


def module_command_job(job, flag, project, db_name, modules, overwrite_translations=False, restart=True):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    module_names = [name.strip() for name in validate_modules(modules).split(",") if name.strip()]
    if not module_names:
        raise RuntimeError("Aucun module fourni.")
    if len(module_names) > 3:
        job.add("Modules demandés : " + ", ".join(module_names))

    if flag in ("--install-module", "--update-module"):
        normalize_module_layout_for_action(job, project, module_names)

    if flag == "--uninstall-module":
        project_service().run_odoo_uninstall_command(
            project,
            db_name,
            ",".join(module_names),
            log=job.add,
        )
        return
    if flag not in ("--install-module", "--update-module"):
        raise ValueError("Action module Odoo inconnue.")
    if flag == "--install-module":
        refuse_install_with_missing_dependencies(project, db_name, module_names, job)

    attempted_fixes = set()
    adopted_files = set()
    # Le message d'erreur ne garde que la dernière ligne d'Odoo : la collision de données se lit
    # dans le journal complet de la commande (fichier chargé, table, clé en double).
    command_lines = collections.deque(maxlen=MODULE_COMMAND_LOG_LINES)

    def log(line):
        command_lines.append(str(line))
        job.add(line)

    while True:
        command_lines.clear()
        try:
            project_service().run_odoo_module_command(
                project,
                db_name,
                ",".join(module_names),
                option="-i" if flag == "--install-module" else "-u",
                log=log,
                overwrite_translations=overwrite_translations,
                restart=restart,
            )
            # Un lien au nom refusé par Odoo a pu être renommé : la liste des modules est relue.
            clear_project_module_cache(project)
            return
        except RuntimeError as exc:
            clear_project_module_cache(project)
            message = str(exc)
            command_log = "\n".join(command_lines)
            conflict = data_conflicts.find_data_conflict(command_log)
            if conflict and conflict.key not in adopted_files and len(adopted_files) < MAX_DATA_ADOPTIONS:
                adopted_files.add(conflict.key)
                job.add(
                    f"Le module {conflict.module} veut créer des données qui existent déjà dans la base, sans lien "
                    f"avec lui ({conflict.describe()}), souvent créées à la main. Rattachement au module puis "
                    "nouvelle tentative..."
                )
                if project_service().adopt_conflicting_records(
                    project, db_name, conflict, data_conflicts.addons_paths(command_log), log=job.add
                ):
                    continue
            # Le message n'a que la dernière ligne ; la ligne d'import, utile pour « google », est dans le journal.
            import_name = missing_python_import(f"{message}\n{command_log}")
            # Version refusée : la contrainte du manifeste, notée telle quelle, fait remplacer le paquet par pip.
            package = python_version_requirement(message) or (
                python_package_for_import(import_name) if import_name else ""
            )
            extension = missing_postgres_extension(message)

            if package and f"pip:{package}" not in attempted_fixes and len(attempted_fixes) < MAX_AUTO_DEPENDENCY_FIXES:
                attempted_fixes.add(f"pip:{package}")
                job.add(
                    f"Dépendance Python manquante détectée automatiquement : {package}. "
                    "Ajout à requirements_pip.txt et nouvelle tentative..."
                )
                project_service().record_python_requirement(project, package, log=job.add)
                continue
            if (
                extension
                and f"ext:{extension}" not in attempted_fixes
                and len(attempted_fixes) < MAX_AUTO_DEPENDENCY_FIXES
            ):
                attempted_fixes.add(f"ext:{extension}")
                job.add(f"Extension PostgreSQL manquante détectée automatiquement : {extension}. Installation...")
                project_service().create_postgres_extension(project, db_name, extension, log=job.add)
                continue
            report_module = report_expression_duplicate_module(message)
            if (
                report_module
                and f"report:{report_module}" not in attempted_fixes
                and len(attempted_fixes) < MAX_AUTO_DEPENDENCY_FIXES
            ):
                attempted_fixes.add(f"report:{report_module}")
                job.add(
                    f"Rapports comptables de {report_module} créés par une autre version du module dans cette base : "
                    "nettoyage des expressions en doublon et nouvelle tentative..."
                )
                if project_service().remove_orphan_report_expressions(project, db_name, report_module, log=job.add):
                    continue

            # « type "vector" does not exist » ressemble à un modèle sans code : ne pas accuser les
            # modules absents d'un échec qui vient de l'extension.
            hint = "" if extension else missing_code_failure_hint(project, db_name, message)
            hint = hint or external_dependency_failure_hint(f"{message}\n{command_log}")
            if hint:
                job.add(hint)
                raise (OdooError if isinstance(exc, OdooError) else RuntimeError)(f"{exc} {hint}") from exc
            raise


def missing_code_failure_hint(project, db_name, message):
    """Désigne les modules installés sans code quand l'échec Odoo porte sur un champ ou modèle absent."""
    if not MISSING_CODE_ERROR_RE.search(message):
        return ""
    try:
        states = installed_modules(project, db_name)
        available = {path.name for path in module_dirs(project)}
    except (OSError, RuntimeError):
        return ""
    missing = sorted(
        set(modules_missing_from_code(states, available, ACTIVE_MODULE_STATES))
        - ignored_missing_modules(project, db_name)
    )
    if not missing:
        return ""
    shown = ", ".join(missing[:8]) + (f" et {len(missing) - 8} autre(s)" if len(missing) > 8 else "")
    return (
        f"Cause probable : la base {db_name} référence des modules installés dont le code est absent du projet "
        f"({shown}). Restaure leur code dans le projet (liste complète dans l'onglet Diagnostic), puis relance."
    )


# Filet de sécurité contre une boucle infinie si l'erreur est mal interprétée en rafale : chaque
# réessai refait tourner la commande Odoo en entier, le plafond doit donc rester bas.
MAX_AUTO_DEPENDENCY_FIXES = 3
# Un fichier de données en conflit par essai : -u all peut en rencontrer plusieurs, base en tête.
MAX_DATA_ADOPTIONS = 8
MODULE_COMMAND_LOG_LINES = 6000


def update_imported_modules_job(job, project, db_name, modules):
    project = validate_project(project)
    db_name = validate_odoo_db(db_name)
    requested = module_name_list(modules)
    available = {path.name for path in module_dirs(project)}
    missing = sorted(set(requested) - available)
    if missing:
        raise RuntimeError("Modules importés introuvables dans le projet : " + ", ".join(missing))

    restored_exclusions = sorted(set(requested) & ignored_missing_modules(project, db_name))
    if restored_exclusions:
        forget_ignored_missing_modules(project, db_name, restored_exclusions)
        job.add("Code restauré, exclusions locales retirées : " + ", ".join(restored_exclusions))

    states = installed_modules(project, db_name)
    to_update = [name for name in requested if states.get(name, {}).get("state") in {"installed", "to upgrade"}]
    to_install = [name for name in requested if name not in to_update]
    if to_install:
        job.add("Nouveaux modules à installer : " + ", ".join(to_install))
        # Une mise à jour suit : Odoo ne redémarre qu'après elle (un échec d'installation l'arrête là, sans la suite).
        try:
            module_command_job(job, "--install-module", project, db_name, ",".join(to_install), restart=not to_update)
        except BaseException:
            if to_update:
                project_service().restart_odoo_server_after_failure(project, log=job.add)
            raise
    if to_update:
        job.add("Modules existants à mettre à jour : " + ", ".join(to_update))
        module_command_job(job, "--update-module", project, db_name, ",".join(to_update))
    job.result = {"kind": "module_update", "scope": "imported", "modules": requested}


def update_all_modules_job(job, project, db_name, modules):
    module_command_job(job, "--update-module", project, db_name, modules)
    job.result = {"kind": "module_update", "scope": "all", "modules": []}


def delete_module_code_job(job, project, modules, db_name="", uninstall_first=False):
    project = validate_project(project)
    module_names = [name.strip() for name in validate_modules(modules).split(",") if name.strip()]
    module_names = list(dict.fromkeys(module_names))
    if not module_names:
        raise RuntimeError("Aucun module fourni.")

    db_name = str(db_name or "").strip()
    uninstall_first = bool(uninstall_first and db_name)

    job.add(f"Suppression réelle de modules dans {project}")
    job.add("Modules: " + ", ".join(module_names))

    if uninstall_first:
        db_name = validate_odoo_db(db_name)
        states = installed_modules(project, db_name)
        installed = [name for name in module_names if states.get(name, {}).get("state") == "installed"]
        if installed:
            job.add(f"Désinstallation Odoo avant suppression: {', '.join(installed)}")
            module_command_job(job, "--uninstall-module", project, db_name, ",".join(installed))
        else:
            job.add(f"Aucun module sélectionné n'est installé dans {db_name}; suppression du code uniquement.")
    else:
        job.add("Désinstallation Odoo non demandée; suppression du code uniquement.")

    removed = 0
    with job_control.protected("suppression du code des modules", irreversible=True):
        for module_name in module_names:
            if delete_module_file_entry(job, project, module_name):
                removed += 1

    clear_project_module_cache(project)
    job.add(f"Suppression terminée. Entrées retirées de odoo/addons: {removed}.")
    job.add(f"Emplacement de récupération: {DELETED_MODULES / project}")


def create_project_job(
    job,
    name,
    version,
    source_type,
    repository_url,
    repository_branch,
    rika_instance,
    rika_login,
    rika_password,
    start_after_creation,
):
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    job_control.on_cancel(f"retrait du projet {name} créé par cette action", lambda: discard_created_project(job, name))
    creator.create(
        name,
        version,
        source_type=source_type,
        repository_url=repository_url,
        repository_branch=repository_branch,
        rika_instance=rika_instance,
        rika_login=rika_login,
        rika_password=rika_password,
        log=job.add,
    )

    if not start_after_creation:
        job.add("Le projet est prêt. Tu peux le démarrer depuis le gestionnaire.")
        return

    docker = docker_status(SETTINGS)
    if not docker["running"]:
        job.add("Docker n'est pas disponible: le projet a été créé mais n'a pas été démarré.")
        return

    # Le premier démarrage télécharge et prépare les images du projet : c'est souvent le plus long.
    job_progress.span("Démarrage du projet", end=99, expected=150)
    current_traefik = traefik_status(docker)
    if not current_traefik["installed"] and not current_traefik["running"]:
        job.add("Traefik est absent. Installation automatique avant le premier démarrage...")
        install_traefik_job(job)
    project_service().start_project(name, log=job.add)


def discard_created_project(job, name):
    path = WORKSPACE / name
    if not (path.exists() or path.is_symlink()):
        job.add(f"Aucun dossier {name} créé : rien à retirer.")
        return
    if any(
        (path / compose).is_file()
        for compose in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
    ):
        docker_ok, _message = docker_available()
        if docker_ok:
            run_stream(job, docker_command(SETTINGS, "compose", "down"), cwd=path)
    DELETED_PROJECTS.mkdir(parents=True, exist_ok=True)
    destination = unique_child(DELETED_PROJECTS, f"{time.strftime('%Y%m%d_%H%M%S')}_{name}_creation_interrompue")
    shutil.move(str(path), str(destination))
    clear_project_module_cache(name)
    job.add(f"Projet partiellement créé déplacé dans : {destination}")


def find_module_candidates(source_path):
    candidates = []
    if (source_path / "__manifest__.py").exists() or (source_path / "__openerp__.py").exists():
        candidates.append(source_path)
    else:
        for root, dirs, files in os.walk(source_path):
            root_path = Path(root)
            if "__manifest__.py" in files or "__openerp__.py" in files:
                candidates.append(root_path)
                dirs[:] = []
                continue
            if root_path != source_path and root_path.name in {".git", "__pycache__", "node_modules"}:
                dirs[:] = []
    return sorted(candidates, key=lambda p: p.name.lower())


def backup_existing_module(job, project, target):
    backup_root = WORKSPACE / ".odoo_manager_backups" / "modules" / project
    backup_root.mkdir(parents=True, exist_ok=True)
    backup = backup_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{target.name}"
    suffix = 1
    while backup.exists() or backup.is_symlink():
        backup = backup_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{target.name}_{suffix}"
        suffix += 1
    move_module_entry(target, backup)
    job.add(f"Module existant sauvegardé: {target} -> {backup}")
    return backup


def link_modules_job(job, project, source):
    project = validate_project(project)
    source_path = Path(source).expanduser().resolve()
    if not source_path.exists() or not source_path.is_dir():
        raise RuntimeError(f"Dossier introuvable: {source_path}")
    link_module_candidates(job, project, find_module_candidates(source_path))


def validate_module_repository(url, branch, modules, commit=""):
    url = validate_module_repository_url(url)
    branch = validate_git_ref(branch)
    names = module_name_list(modules) if modules else []
    if not names:
        raise ValueError("Sélectionne au moins un module à importer.")
    commit = str(commit or "").strip()
    if commit and not REPOSITORY_COMMIT_RE.fullmatch(commit):
        raise ValueError("Commit d’analyse invalide.")
    return url, branch, names, commit


def module_provided_by_project(project, name):
    """Module standard, Enterprise ou ancien stockage portant ce nom, sans scanner le projet.

    module_dirs() lance la détection et le scan WSL sous Windows : trop coûteux pour
    vérifier quelques noms, et source de processus inattendus pendant un import.
    """
    base = project_odoo_root(project)
    parents = (
        project_legacy_addons_storage_parent(project),
        base / "odoo" / "odoo" / "addons",
        base / "addons-store" / "odoo_entreprise",
        base / "addons-store" / "odoo_enterprise",
    )
    for parent in parents:
        for manifest in MANIFEST_FILENAMES:
            try:
                if (parent / name / manifest).is_file():
                    return True
            except OSError:
                # Lien créé par WSL illisible depuis Windows : on le considère présent par prudence.
                return True
    return False


def repository_module_plans(project, modules, states, odoo_version):
    """Décide, module par module, ce qu'un import ferait : add, update ou blocked.

    Même règle pour l'aperçu et pour l'import, qui la réapplique sur le commit
    réellement récupéré avant toute modification du projet.
    `modules` : dicts name, path, manifest, has_symlink, duplicate.
    """
    storage_parent = project_addons_storage_parent(project)
    link_parent = project_addons_link_parent(project)
    valid = [module for module in modules if SAFE_MODULE_RE.fullmatch(module["name"]) and "," not in module["name"]]
    link_states = dict(
        zip(
            (module["name"] for module in valid),
            addon_link_statuses((link_parent / module["name"], storage_parent / module["name"]) for module in valid),
            # Une sortie WSL tronquée laisse ces modules sans état connu, au lieu d'interrompre l'import.
            strict=False,
        )
    )
    plans = []
    for module in modules:
        name = module["name"]
        manifest = module.get("manifest") or {}
        version = str(manifest.get("version") or "")
        state = states.get(name, {})
        plan = {
            "name": name,
            "path": module.get("path") or ".",
            "title": str(manifest.get("name") or ""),
            "version": version,
            "current_version": "",
            "installed_version": state.get("installed_version", ""),
            "state": state.get("state", ""),
            "action": "blocked",
            "reason": "",
            "warning": "",
        }
        plans.append(plan)
        if name not in link_states:
            plan["reason"] = "Nom de module invalide."
            continue
        if module.get("duplicate"):
            plan["reason"] = "Présent plusieurs fois dans le dépôt."
            continue
        if module.get("has_symlink"):
            plan["reason"] = "Contient des liens symboliques."
            continue
        if manifest and not manifest.get("installable", True):
            plan["reason"] = "Marqué non installable dans son manifeste."
            continue
        series = manifest_series_mismatch(manifest, odoo_version)
        if series:
            plan["reason"] = f"Prévu pour Odoo {series}, le projet est en Odoo {odoo_version}."
            continue

        storage = storage_parent / name
        link_state, link_value = link_states[name]
        current = None
        if link_state == "matching" and managed_module_copy_ready(project, name, storage):
            current = storage
        elif link_state == "other":
            local = link_parent / name
            if safe_path_exists(storage) or storage.is_symlink() or not local_module_copy(local):
                plan["reason"] = "Un dossier non géré occupe odoo/addons."
            else:
                # Copie posée à la main dans odoo/addons : mise de côté comme une version précédente.
                current = local
                plan["local_copy"] = True
                plan["warning"] = "Remplace la copie locale du module, gardée dans les sauvegardes du projet."
        elif link_state == "different":
            original = replaced_module_path(project, link_value)
            if original is None:
                source = posixpath.dirname(posixpath.normpath(link_value.replace("\\", "/"))).lstrip("./")
                plan["reason"] = (
                    f"Déjà fourni par {source}, hors du projet." if source else "Déjà fourni par un autre dossier."
                )
            elif module_origin(original) == "enterprise" or "/odoo/odoo/" in original.as_posix():
                plan["reason"] = "Fourni par Odoo standard ou Enterprise : une copie le masquerait."
            else:
                # Le dépôt d'origine n'est pas modifié : seul le lien d'odoo/addons change, et il est noté.
                label = module_source_label(project, original)
                plan["action"] = "replace"
                plan["replaces"] = label
                plan["replaced_link"] = link_value
                plan["current_version"] = str(read_manifest_dict(original).get("version") or "")
                plan["warning"] = (
                    f"Remplace la version du dépôt {label}, qui n'est pas modifié. "
                    "« Revenir à la version du dépôt », dans la liste des modules, la rétablit."
                )
        elif safe_path_exists(storage) or storage.is_symlink():
            plan["reason"] = "Présent dans addons-store sans lien géré par le manager."
        elif module_provided_by_project(project, name):
            plan["reason"] = "Fourni par Odoo standard ou Enterprise : une copie le masquerait."
        else:
            plan["action"] = "add"
            if plan["state"] in ACTIVE_MODULE_STATES:
                plan["warning"] = "Installé en base mais code absent : l’import le rétablit."
        if current is not None:
            plan["action"] = "update"
            plan["current_version"] = str(read_manifest_dict(current).get("version") or "")
            current_key, new_key = manifest_version_key(plan["current_version"]), manifest_version_key(version)
            if current_key and new_key and new_key < current_key:
                older = f"Version plus ancienne que celle du projet ({plan['current_version']})."
                plan["warning"] = f"{plan['warning']} {older}".strip()
    return plans


def local_module_copy(path):
    """Vrai pour un vrai dossier de module (pas un lien) dans odoo/addons."""
    try:
        return (
            not path.is_symlink()
            and path.is_dir()
            and any((path / manifest).is_file() for manifest in MANIFEST_FILENAMES)
        )
    except OSError:
        return False


def inspect_repository_modules(project, url, branch, db_name=""):
    project = validate_project(project)
    url = validate_module_repository_url(url)
    branch = validate_git_ref(branch)
    commit, modules, manifests_read = read_repository_modules(project, url, branch)
    states = installed_modules(project, db_name) if db_name else {}
    odoo_version = project_odoo_version(project)
    return {
        "commit": commit,
        "odoo_version": odoo_version,
        "manifests_read": manifests_read,
        "modules": repository_module_plans(project, modules, states, odoo_version),
    }


def read_repository_modules(project, url, branch, wanted=None):
    """Commit d'une branche et ses modules, lus sans télécharger leur code ; URL et branche déjà validées.

    `wanted` limite la liste aux modules de ces noms : seuls leurs manifestes sont alors téléchargés.
    """
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    staging = project_staging_imports_root(project)
    staging.mkdir(parents=True, exist_ok=True)
    repository_name = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
    with tempfile.TemporaryDirectory(prefix="repository-inspect-", dir=staging) as temporary:
        checkout = Path(temporary) / (repository_name or "repository")
        # Clone sans contenu : seuls les manifestes sont téléchargés ensuite.
        clone = creator.git(
            *REPOSITORY_GIT_OPTIONS,
            "clone",
            "--depth",
            "1",
            "--filter=blob:none",
            "--no-checkout",
            "--single-branch",
            "--branch",
            branch,
            "--",
            url,
            creator.command_path(checkout),
        )
        code, output = creator.project_service.capture(clone, cwd=creator.command_cwd, timeout=180)
        if code:
            raise repository_clone_error(output)
        git_dir = creator.command_path(checkout)
        code, commit = creator.project_service.capture(
            creator.git("-C", git_dir, "rev-parse", "HEAD"), cwd=creator.command_cwd, timeout=30
        )
        commit = commit.strip()
        if code or not REPOSITORY_COMMIT_RE.fullmatch(commit):
            raise RuntimeError("Lecture du commit de la branche impossible.")
        code, tree = creator.project_service.capture(
            creator.git("-C", git_dir, "ls-tree", "-r", "--full-tree", "HEAD"),
            cwd=creator.command_cwd,
            timeout=60,
        )
        if code:
            raise RuntimeError("Lecture de l’arborescence du dépôt impossible.")
        found, symlink_paths = repository_tree_modules(tree, repository_name)
        if wanted is not None:
            found = [item for item in found if item[1] in wanted]
        manifests = {}
        if found:
            # Checkout clairsemé limité aux manifestes : Git récupère ces fichiers en un seul
            # échange, là où `checkout -- chemins` les téléchargeait un par un (50 s pour 20 modules).
            sparse = checkout / ".git" / "info" / "sparse-checkout"
            sparse.parent.mkdir(parents=True, exist_ok=True)
            sparse.write_text(
                "".join(
                    sparse_checkout_pattern(posixpath.join(path, filename) if path else filename)
                    for path, _name, filename in found
                ),
                encoding="utf-8",
            )
            fetch = creator.git(
                *REPOSITORY_GIT_OPTIONS, "-c", "core.sparseCheckout=true", "-C", git_dir, "checkout", "-q", "HEAD"
            )
            code, _ = creator.project_service.capture(fetch, cwd=creator.command_cwd, timeout=180)
            if code == 0:
                manifests = {
                    path: read_repository_manifest(checkout / path if path else checkout)
                    for path, _name, _file in found
                }
    names = [name for _path, name, _file in found]
    modules = [
        {
            "name": name,
            "path": path,
            "manifest": manifests.get(path, {}),
            "has_symlink": any(link == path or not path or link.startswith(path + "/") for link in symlink_paths),
            "duplicate": names.count(name) > 1,
        }
        for path, name, _file in sorted(found, key=lambda item: (item[1].lower(), item[0]))
    ]
    return commit, modules, bool(manifests)


MODULE_SOURCE_WORKERS = 6
MODULE_SOURCE_PLAN_FIELDS = ("name", "path", "title", "version", "action", "reason", "warning", "replaces")


def workspace_repository_entries():
    """(projet, version Odoo, URL, branche) des dépôts rangés ou importés dans chaque projet.

    Le code d'Odoo et d'Enterprise est laissé de côté : il est fourni avec le projet, pas module par module.
    """
    entries = []
    for name in project_service().list_projects():
        version = project_odoo_version(name)
        storage = project_addons_storage_parent(name)
        standard = {str(safe_resolve(storage / folder)) for folder in ("odoo_entreprise", "odoo_enterprise")}
        for root in storage_checkouts(name, project_layout_variants(name)):
            info = git_checkouts.read_checkout(root) or {}
            if root not in standard and info.get("remote"):
                entries.append((name, version, info["remote"], info.get("branch") or ""))
        for origin in read_imported_sources(name).values():
            if origin.get("url"):
                entries.append((name, version, str(origin["url"]), str(origin.get("branch") or "")))
    return entries


def module_search_sources(project, odoo_version):
    sources = []
    for source in repository_search_sources(workspace_repository_entries(), project, odoo_version):
        try:
            validate_gitlab_repository(source["url"])
        except ValueError:
            continue
        branches = []
        for branch in source["branches"]:
            try:
                branches.append(validate_git_ref(branch))
            except ValueError:
                continue
        if branches:
            sources.append({**source, "branches": branches})
    return sources


def read_source_modules(project, source, wanted):
    """Lit les branches du dépôt dans l'ordre, chacune pour les seuls modules absents des précédentes.

    Renvoie (branche, commit, modules) par branche lue ; RepositoryBranchMissing si aucune n'existe.
    """
    reads, remaining, missing = [], set(wanted), False
    for branch in source["branches"]:
        if not remaining:
            break
        try:
            commit, modules, _manifests_read = read_repository_modules(project, source["url"], branch, remaining)
        except RepositoryBranchMissing:
            missing = True
            continue
        reads.append((branch, commit, modules))
        remaining -= {module["name"] for module in modules}
    if missing and not reads:
        raise RepositoryBranchMissing("Aucune des branches cherchées n’existe dans ce dépôt.")
    return reads


def module_sources_job(job, project, names):
    """Cherche des modules dans les dépôts déjà utilisés par les projets, plusieurs dépôts à la fois."""
    odoo_version = project_odoo_version(project)
    wanted = set(names)
    # Posé dès le départ : l'interface reconnaît la recherche en cours parmi les actions du projet.
    job.result = {"kind": "module_sources", "searched": sorted(wanted), "odoo_version": odoo_version}
    sources = module_search_sources(project, odoo_version)
    if not sources:
        raise ValueError(
            "Aucun dépôt GitLab n’est utilisé par tes projets : importe ces modules depuis l’adresse de leur dépôt."
        )
    job.add(f"Recherche de {len(wanted)} module(s) dans {len(sources)} dépôt(s) déjà utilisés par tes projets…")
    job_progress.span(f"Lecture de {len(sources)} dépôts", end=99, expected=len(sources) * 2)
    repositories, failures, missing_branch = [], [], []
    executor = ThreadPoolExecutor(max_workers=MODULE_SOURCE_WORKERS)
    try:
        futures = {executor.submit(read_source_modules, project, source, wanted): source for source in sources}
        for done, future in enumerate(as_completed(futures), 1):
            source = futures[future]
            branches = ", ".join(source["branches"])
            job_progress.measure(done, len(sources))
            try:
                reads = future.result()
            except RepositoryBranchMissing:
                missing_branch.append(source["label"])
                job.add(f"· {source['label']} : pas de branche {branches}")
                continue
            except Exception as exc:
                failures.append({"label": source["label"], "branch": branches, "error": str(exc)})
                job.add(f"⚠ {source['label']} ({branches}) : {exc}")
                continue
            if not any(modules for _branch, _commit, modules in reads):
                job.add(f"· {source['label']} ({branches}) : aucun")
                continue
            for branch, commit, modules in reads:
                if not modules:
                    continue
                plans = repository_module_plans(project, modules, {}, odoo_version)
                repositories.append(
                    {
                        "url": source["url"],
                        "label": source["label"],
                        "branch": branch,
                        "in_project": source["in_project"],
                        "commit": commit,
                        "modules": [
                            {field: plan.get(field, "") for field in MODULE_SOURCE_PLAN_FIELDS} for plan in plans
                        ],
                    }
                )
                job.add(f"✓ {source['label']} ({branch}) : {', '.join(sorted({plan['name'] for plan in plans}))}")
    finally:
        # Un arrêt demandé n'attend pas les lectures en cours : leurs dossiers temporaires se nettoient seuls.
        executor.shutdown(wait=False, cancel_futures=True)
    if failures and len(failures) == len(sources):
        # Même refus partout (clé SSH, réseau) : une seule erreur claire plutôt qu'un dépôt après l'autre.
        raise RuntimeError(failures[0]["error"])
    found = {module["name"] for repository in repositories for module in repository["modules"]}
    job.result = {
        **job.result,
        "repositories": sorted(
            repositories, key=lambda repository: (repository["label"].casefold(), repository["branch"])
        ),
        "failures": sorted(failures, key=lambda failure: failure["label"].casefold()),
        "missing_branch": sorted(missing_branch, key=str.casefold),
        "scanned": len(sources),
    }
    job.add(f"{len(found)} module(s) sur {len(wanted)} trouvés dans {len(repositories)} dépôt(s).")


def repository_modules_job(job, project, url, branch, names, commit=""):
    """Import des modules choisis : ajout ou remplacement décidé par module, tout ou rien."""
    project = validate_project(project)
    if not names:
        raise ValueError("Sélectionne au moins un module à importer.")
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    staging = project_staging_imports_root(project)
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="repository-", dir=staging) as temporary:
        checkout = Path(temporary) / url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
        job.add(f"Récupération du dépôt {url}, branche {branch}…")
        command = creator.git(
            *REPOSITORY_GIT_OPTIONS,
            "clone",
            "--depth",
            "1",
            "--single-branch",
            "--branch",
            branch,
            "--",
            url,
            creator.command_path(checkout),
        )
        code, output = creator.project_service.capture(command, cwd=creator.command_cwd, timeout=300)
        if code:
            raise repository_clone_error(output)
        # Commit récupéré, noté avec les modules : la liste montre d'où vient chaque copie.
        code, head = creator.project_service.capture(
            creator.git("-C", creator.command_path(checkout), "rev-parse", "HEAD"),
            cwd=creator.command_cwd,
            timeout=30,
        )
        head = head.strip() if not code and REPOSITORY_COMMIT_RE.fullmatch(head.strip()) else ""
        if commit:
            if head != commit:
                raise ValueError(
                    f"La branche {branch} a reçu de nouveaux commits depuis l’analyse. "
                    "Rouvre l’import pour vérifier les modules avant de les copier."
                )
            job.add(f"Commit vérifié : {commit[:12]}")
        commit = head

        by_name = {}
        for candidate in find_module_candidates(checkout):
            by_name.setdefault(candidate.name, []).append(candidate)
        names = list(dict.fromkeys(names))
        missing = sorted(set(names) - by_name.keys())
        if missing:
            raise ValueError("Modules absents du dépôt : " + ", ".join(missing))
        selected = [by_name[name][0] for name in names]
        plans = repository_module_plans(
            project,
            [
                {
                    "name": candidate.name,
                    "path": str(candidate.relative_to(checkout)),
                    "manifest": read_repository_manifest(candidate),
                    # Liens refusés dans les modules copiés : ils pourraient pointer hors du dépôt.
                    "has_symlink": candidate.is_symlink() or any(path.is_symlink() for path in candidate.rglob("*")),
                    "duplicate": len(by_name[candidate.name]) > 1,
                }
                for candidate in selected
            ],
            {},
            project_odoo_version(project),
        )
        blocked = [plan for plan in plans if plan["action"] == "blocked"]
        if blocked:
            raise ValueError(
                "Import annulé avant toute modification :\n"
                + "\n".join(f"• {plan['name']} : {plan['reason']}" for plan in blocked)
            )
        for plan in plans:
            if plan["warning"]:
                job.add(f"Attention, {plan['name']} : {plan['warning']}")

        storage, links = project_addons_storage_parent(project), project_addons_link_parent(project)
        added = [plan["name"] for plan in plans if plan["action"] == "add"]
        updated = [plan["name"] for plan in plans if plan["action"] == "update"]
        replaced = {plan["name"]: plan["replaced_link"] for plan in plans if plan["action"] == "replace"}
        job.add(
            f"Modules à ajouter ({len(added)}) : {', '.join(added) or '-'} · "
            f"à mettre à jour ({len(updated)}) : {', '.join(updated) or '-'}"
            + (f" · remplaçant un autre dépôt ({len(replaced)}) : {', '.join(replaced)}" if replaced else "")
        )
        backups, created = [], []
        # Le lien remplacé est mis de côté comme une version précédente : un échec le remet en place.
        journal = ModuleChangeJournal()
        journal.created, journal.backups = created, backups
        try:
            for candidate, plan in zip(selected, plans, strict=True):
                target, link = storage / candidate.name, links / candidate.name
                if plan["action"] == "update" and not plan.get("local_copy"):
                    backups.append((target, backup_existing_module(job, project, target)))
                # Seul ce que l'import crée est retiré en cas d'échec, jamais un dossier déjà présent.
                if not (target.exists() or target.is_symlink()):
                    created.append(target)
                copy_module_to_storage(job, project, candidate)
                if plan["action"] == "add" and addon_link_status(link, target)[0] == "missing":
                    created.append(link)
                # La copie locale d'odoo/addons ou le lien vers un autre dépôt est mis de côté par le journal.
                if plan["action"] == "replace" or plan.get("local_copy"):
                    ensure_relative_module_link(
                        job, project, candidate.name, target, replace_existing=True, journal=journal
                    )
                else:
                    ensure_relative_module_link(job, project, candidate.name, target)
        except BaseException:
            for path in reversed(created):
                remove_module_entry(path)
            for target, backup in reversed(backups):
                move_module_entry(backup, target)
            job.add("Import annulé ; les versions précédentes ont été restaurées.")
            raise
        finally:
            clear_project_module_cache(project)
        try:
            record_imported_sources(project, [plan["name"] for plan in plans], url, branch, commit, replaced)
        except OSError as exc:
            job.add(f"Dépôt d'origine non mémorisé ({exc}) : ces modules apparaîtront sans dépôt.")
        job.add(f"Code préparé : {len(plans)} module(s), source {url}, branche {branch}.")
        job.add("Installe ou mets à jour ces modules dans la base Odoo depuis l’interface.")
        job.result = {
            "kind": "repository_modules",
            "modules": names,
            "added": added,
            "updated": updated,
            "replaced": sorted(replaced),
        }


def restore_module_source_job(job, project, module_names):
    """Rend aux modules (« a,b ») la version du dépôt qu'un import depuis Git avait remplacée.

    Chaque copie importée est mise de côté avec les autres versions remplacées, le lien d'origine
    d'odoo/addons est recréé tel qu'il était. Tous les modules sont vérifiés avant le premier
    changement ; chaque retour est ensuite complet ou annulé.
    """
    project = validate_project(project)
    names = module_name_list(module_names)
    sources = read_imported_sources(project)
    link_parent = project_addons_link_parent(project)
    plans = []
    for module_name in names:
        replaced_link = str((sources.get(module_name) or {}).get("replaced_link") or "")
        if not replaced_link:
            raise RuntimeError(f"{module_name} ne remplace la version d'aucun dépôt : rien à rétablir.")
        original = replaced_module_path(project, replaced_link)
        if original is None:
            raise RuntimeError(
                f"La version d'origine de {module_name} est introuvable ({replaced_link}) : "
                "son dépôt a été déplacé ou supprimé. La copie importée reste en place."
            )
        link = link_parent / module_name
        storage = project_addons_storage_parent(project) / module_name
        if addon_link_status(link, storage)[0] != "matching":
            raise RuntimeError(f"{module_name} n'utilise plus sa copie importée : rien n'est modifié.")
        plans.append((module_name, replaced_link, link, storage, module_source_label(project, original)))
    restored = []
    try:
        for module_name, replaced_link, link, storage, label in plans:
            with job_control.protected(f"retour de {module_name} à la version du dépôt"):
                backup = backup_existing_module(job, project, storage)
                try:
                    remove_module_entry(link)
                    create_addon_link(link, replaced_link)
                except BaseException:
                    move_module_entry(backup, storage)
                    if not (link.exists() or link.is_symlink()):
                        create_addon_link(link, Path(os.path.relpath(storage, link_parent)))
                    raise
            restored.append(module_name)
            job.add(f"{module_name} : version du dépôt {label} rétablie ({link} -> {replaced_link}).")
    finally:
        clear_project_module_cache(project)
        try:
            forget_imported_sources(project, restored)
        except OSError:
            pass
    job.add(
        "Mets à jour ce module dans la base Odoo pour qu'elle utilise cette version."
        if len(restored) == 1
        else f"Mets à jour ces {len(restored)} modules dans la base Odoo pour qu'elle utilise ces versions."
    )
    job.result = {
        "kind": "restore_module_source",
        "module": restored[0],
        "modules": restored,
        "repository": plans[0][4],
    }


# Clé SSH seule, sans saisie : un dépôt cloné à la main peut utiliser https ou un autre hôte.
CHECKOUT_GIT_OPTIONS = REPOSITORY_GIT_OPTIONS[:2]
ENTERPRISE_REPOSITORY_NAMES = ("odoo_entreprise", "odoo_enterprise")


def switchable_repository(project, repository_id):
    """Dépôt de la vue « Par dépôt » dont la branche peut changer, tel que l'interface le désigne.

    - clone Git rangé dans addons-store : changement de branche sur place ;
    - archive SDK rangée dans addons-store : remplacée par un clone de la branche choisie ;
    - copie importée (`import:<url>#<branch>`) : ses modules sont réimportés depuis l'autre branche.
    Odoo (odoo/odoo) et Enterprise (`core`) suivent la version du projet : leur branche ne change pas,
    seul son dernier commit est récupéré. Les dépôts hors d'addons-store ne sont jamais modifiés.
    """
    project = validate_project(project)
    repository_id = str(repository_id or "").strip()
    if repository_id.startswith("import:"):
        url, _, branch = repository_id.removeprefix("import:").rpartition("#")
        url = validate_module_repository_url(url)
        sources = {
            name: source
            for name, source in read_imported_sources(project).items()
            if str(source.get("url") or "") == url and str(source.get("branch") or "") == branch
        }
        if not sources:
            raise ValueError("Aucun module importé depuis ce dépôt : actualise la liste des modules.")
        # Modules importés à des moments différents : pas de commit unique à comparer au serveur.
        commits = {str(source.get("commit") or "") for source in sources.values()}
        return {
            "kind": "import",
            "name": repository_slug(url),
            "url": url,
            "branch": branch,
            "commit": commits.pop() if len(commits) == 1 else "",
            "modules": sorted(sources),
            "core": False,
        }
    root = Path(repository_id)
    if not repository_id or not root.is_absolute():
        raise ValueError("Dépôt invalide.")
    variants = project_layout_variants(project)
    finder = module_checkout_finder(variants)
    odoo_source = project_odoo_root(project) / "odoo"
    if not finder.is_checkout(root):
        core = None
    elif git_checkouts.normalized(root) in project_path_variants(odoo_source):
        root, core = odoo_source, True
    elif git_checkouts.normalized(root.parent) in variants["storage"]:
        # Chemin écrit depuis le projet, pas résolu : les liens d'odoo/addons en sont calculés en relatif.
        root, core = project_addons_storage_parent(project) / root.name, root.name in ENTERPRISE_REPOSITORY_NAMES
    else:
        core = None
    if core is None:
        raise ValueError(
            "Seuls Odoo, Enterprise et les dépôts rangés dans addons-store du projet se mettent à jour d'ici."
        )
    info = git_checkouts.read_checkout(root)
    if not info:
        raise RuntimeError(f"Lecture du dépôt {root.name} impossible.")
    if info["source"] == "sdk":
        try:
            url = validate_gitlab_repository(info["remote"])
        except ValueError:
            raise ValueError(
                f"L'archive {root.name} ne précise pas d'adresse sur le GitLab Sudokeys : "
                "impossible de récupérer une autre branche ou une mise à jour."
            ) from None
        return {
            "kind": "sdk",
            "name": root.name,
            "root": root,
            "url": url,
            "branch": info["branch"],
            "commit": info["commit"],
            "core": core,
        }
    return {
        "kind": "git",
        "name": root.name,
        "root": root,
        "url": "",
        "branch": info["branch"],
        "commit": info["commit"],
        "core": core,
    }


def enclosing_project_repository(project, root):
    """Dépôt Git du projet qui suit aussi les fichiers de `root` (dépôt de production rangé dans odoo/) ; "" sinon."""
    project_root = WORKSPACE / project
    for directory in Path(root).parents:
        if git_checkouts.git_directory(directory) is not None:
            info = git_checkouts.read_checkout(directory) or {}
            return info.get("remote_label") or directory.name
        if directory == project_root:
            break
    return ""


def checkout_git(creator, root, *arguments, timeout=60):
    """Commande Git lancée dans un clone du projet, avec la seule clé SSH."""
    return creator.project_service.capture(
        creator.git(*CHECKOUT_GIT_OPTIONS, "-C", creator.command_path(root), *arguments),
        cwd=creator.command_cwd,
        timeout=timeout,
    )


def repository_commit_status(creator, target, remote_commit):
    """Commit chargé du dépôt comparé au dernier commit de sa branche sur le serveur.

    same : le même ; behind : le serveur en a un autre, à récupérer ; ahead : le clone porte des
    commits que le serveur n'a pas encore ; missing : la branche n'existe plus sur le serveur ;
    unknown : commit chargé inconnu, ou dépôt sur une étiquette plutôt qu'une branche.
    """
    if not target["branch"]:
        return "unknown"
    if not remote_commit:
        return "missing"
    if not target["commit"]:
        return "unknown"
    if target["commit"] == remote_commit:
        return "same"
    # Commit du serveur déjà connu du clone et ancêtre du commit chargé : il ne reste rien à récupérer.
    if target["kind"] == "git":
        code, _output = checkout_git(creator, target["root"], "merge-base", "--is-ancestor", remote_commit, "HEAD")
        if code == 0:
            return "ahead"
    return "behind"


def checkout_commit_details(creator, root):
    """Date et titre du commit chargé d'un clone, lus sans réseau ; vides si Git ne les donne pas."""
    code, output = checkout_git(creator, root, "log", "-1", "--format=%cI%n%s", "HEAD", timeout=30)
    date, _, subject = output.strip().partition("\n")
    # Sortie sans date (erreur de Git rendue à sa place) : rien plutôt qu'un message d'erreur en titre.
    if code or not re.match(r"\d{4}-\d{2}-\d{2}T", date):
        return {"commit_date": "", "commit_subject": ""}
    return {"commit_date": date.strip(), "commit_subject": subject.strip()}


def repository_ls_remote(creator, target, *patterns, timeout=60):
    """`git ls-remote` vers le dépôt d'origine, avec la clé SSH qui servira au changement de branche."""
    if target["kind"] == "git":
        command = creator.git(
            *CHECKOUT_GIT_OPTIONS, "-C", creator.command_path(target["root"]), "ls-remote", "--symref", "origin"
        )
    else:
        command = creator.git(*REPOSITORY_GIT_OPTIONS, "ls-remote", "--symref", target["url"])
    return creator.project_service.capture([*command, *patterns], cwd=creator.command_cwd, timeout=timeout)


def repository_branches(project, repository_id):
    """Branches du dépôt d'origine, lues sur le serveur avec la clé SSH qui servira au changement.

    Le commit chargé est comparé au dernier commit de sa branche sur le serveur : l'interface sait
    ainsi s'il est à jour et propose de récupérer le plus récent.
    """
    target = switchable_repository(project, repository_id)
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    code, output = repository_ls_remote(creator, target, "HEAD", "refs/heads/*")
    if code:
        raise repository_clone_error(output)
    remote_commit = remote_branch_commit(output, target["branch"]) if target["branch"] else ""
    details = (
        checkout_commit_details(creator, target["root"])
        if target["kind"] == "git" and target["commit"]
        else {"commit_date": "", "commit_subject": ""}
    )
    try:
        local_changes = checkout_local_changes(creator, target["root"]) if target["kind"] == "git" else []
    except RuntimeError:
        local_changes = []
    return {
        "current": target["branch"],
        "kind": target["kind"],
        "branches": remote_branches(output),
        "commit": target["commit"],
        "remote_commit": remote_commit,
        "commit_status": repository_commit_status(creator, target, remote_commit),
        # Odoo et Enterprise : branche liée à la version du projet, seule sa mise à jour est proposée.
        "core": target["core"],
        "tracked_by": enclosing_project_repository(project, target["root"]) if target["core"] else "",
        # Fichiers modifiés non enregistrés : l'interface demande quoi en faire avant le changement.
        "local_changes": local_changes,
        **details,
    }


def repository_branches_view(request):
    payload = request.handler.read_json()
    return repository_branches(request.param("project"), payload.get("repository", ""))


# Contrôle des mises à jour de la vue « Par dépôt » : quelques connexions à GitLab à la fois, pas des
# dizaines. Il tourne derrière la liste : un serveur muet ne doit pas le faire durer, d'où une attente
# bornée pour chaque dépôt puis pour l'ensemble.
REPOSITORY_UPDATE_WORKERS = 4
MAX_REPOSITORY_UPDATE_CHECKS = 60
REPOSITORY_UPDATE_TIMEOUT = 20
REPOSITORY_UPDATE_DEADLINE = 45


def repository_update_check(creator, project, repository_id):
    """Commit chargé d'un dépôt comparé au dernier commit de sa branche, sans lire ses autres branches.

    Serveur injoignable ou clé refusée : état « unknown », sans erreur.
    """
    target = switchable_repository(project, repository_id)
    check = {"branch": target["branch"], "commit": target["commit"], "remote_commit": "", "commit_status": "unknown"}
    if not target["branch"]:
        return check
    branch = target["branch"]
    code, output = repository_ls_remote(creator, target, f"refs/heads/{branch}", timeout=REPOSITORY_UPDATE_TIMEOUT)
    if code:
        return check
    check["remote_commit"] = remote_branch_commit(output, branch)
    check["commit_status"] = repository_commit_status(creator, target, check["remote_commit"])
    return check


def repository_updates(project, repository_ids):
    """{dépôt: état face au serveur} pour les dépôts modifiables du projet, lus en parallèle.

    Contrôle discret, lancé à l'ouverture de la vue « Par dépôt » : un dépôt illisible, un serveur
    injoignable ou trop lent donnent « unknown » au lieu d'une erreur. Le sélecteur de branche, à son
    ouverture, dit ce qui bloque.
    """
    project = validate_project(project)
    ids = list(dict.fromkeys(str(item or "").strip() for item in repository_ids or []))
    ids = [repository_id for repository_id in ids if repository_id][:MAX_REPOSITORY_UPDATE_CHECKS]
    checks = {
        repository_id: {"branch": "", "commit": "", "remote_commit": "", "commit_status": "unknown"}
        for repository_id in ids
    }
    if not ids:
        return {"repositories": checks}
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    executor = ThreadPoolExecutor(
        max_workers=min(REPOSITORY_UPDATE_WORKERS, len(ids)), thread_name_prefix="repository-updates"
    )
    futures = {
        executor.submit(repository_update_check, creator, project, repository_id): repository_id
        for repository_id in ids
    }
    try:
        for future in as_completed(futures, timeout=REPOSITORY_UPDATE_DEADLINE):
            try:
                checks[futures[future]] = future.result()
            except Exception:
                continue
    except TimeoutError:
        pass
    finally:
        # Lectures encore en attente abandonnées : chacune s'arrête d'elle-même à son délai.
        executor.shutdown(wait=False, cancel_futures=True)
    return {"repositories": checks}


def repository_updates_view(request):
    payload = request.handler.read_json()
    repositories = payload.get("repositories")
    return repository_updates(request.param("project"), repositories if isinstance(repositories, list) else [])


def repository_target_modules(target):
    """Modules du dépôt présents dans le projet (ceux d'une copie importée, ou du dossier du dépôt)."""
    if target["kind"] == "import":
        return list(target["modules"])
    return sorted(repository_module_names(ProjectCreator(SETTINGS, WORKSPACE, project_service()), target["root"]))


def repository_installed_databases(project, modules):
    """{base: modules de `modules` à mettre à jour} pour chaque base Odoo du projet qui en utilise.

    Toutes les bases d'un projet partagent son code : un changement de branche les concerne toutes.
    Les modules exclus localement des mises à jour d'une base le restent.
    """
    names = set(modules)
    found = {}
    for db_name in list_databases_for(project):
        if db_name == "postgres":
            continue
        states = installed_modules(project, db_name)
        installed = available_update_modules(
            project,
            db_name,
            states=states,
            available_names=names,
            excluded_names=active_local_module_exceptions(project, db_name, states=states),
        )
        if installed:
            found[db_name] = installed
    return found


def repository_databases(project, repository_id):
    """Bases du projet qui utilisent des modules du dépôt ; illisibles tant que PostgreSQL est arrêté."""
    target = switchable_repository(project, repository_id)
    project = validate_project(project)
    running = container_status(f"postgresql-{project}") == "running"
    databases = repository_installed_databases(project, repository_target_modules(target)) if running else {}
    return {
        "running": running,
        "databases": [{"name": db_name, "modules": modules} for db_name, modules in databases.items()],
    }


def repository_databases_view(request):
    payload = request.handler.read_json()
    return repository_databases(request.param("project"), payload.get("repository", ""))


def repository_module_names(creator, root):
    try:
        return {path.name for path in creator.module_directories(root)}
    except OSError:
        return set()


def checkout_local_changes(creator, root):
    """Fichiers modifiés ou nouveaux (hors fichiers ignorés) du clone `root`, pas encore enregistrés (commit)."""
    # Les nouveaux fichiers comptent : présents aussi sur la branche visée, ils bloqueraient le changement.
    code, changes = checkout_git(creator, root, "status", "--porcelain", timeout=60)
    if code:
        raise RuntimeError(f"Lecture de l'état du dépôt {root.name} impossible.")
    # La capture retire l'espace de tête de la première ligne (« ␣M fichier » pour un fichier modifié non
    # indexé) : couper à l'espace suivant le code d'état, pas à la colonne 3, qui mangerait une lettre.
    # Git met entre guillemets les chemins contenant des espaces, le découpage ne les coupe donc pas.
    return [line.split(maxsplit=1)[-1] for line in changes.splitlines() if line.strip()]


# Que faire des modifications non enregistrées avant de changer de branche : choix de l'utilisateur.
LOCAL_CHANGES_CHOICES = ("stash", "discard")


def switch_checkout_branch(job, creator, root, branch, local_changes=""):
    """Passe un clone Git sur `branch`, ou y récupère les nouveaux commits.

    Une modification non enregistrée bloque, sauf choix explicite : `stash` la met de côté (git stash,
    récupérable), `discard` l'efface.
    """

    def git(*arguments, timeout=60):
        return checkout_git(creator, root, *arguments, timeout=timeout)

    changed = checkout_local_changes(creator, root)
    if changed and local_changes == "stash":
        code, output = git(
            "stash", "push", "--include-untracked", "--message", f"Odoo Manager : avant la branche {branch}"
        )
        if code:
            raise RuntimeError(f"Mise de côté des modifications de {root.name} impossible : {output.strip()[-400:]}")
        job.add(
            f"{len(changed)} fichier(s) modifié(s) de {root.name} mis de côté. "
            "Pour les retrouver plus tard dans ce dossier : git stash pop."
        )
    elif changed and local_changes == "discard":
        code, output = git("reset", "--hard", "-q")
        if not code:
            code, output = git("clean", "-f", "-d", "-q")
        if code:
            raise RuntimeError(f"Effacement des modifications de {root.name} impossible : {output.strip()[-400:]}")
        job.add(f"{len(changed)} fichier(s) modifié(s) de {root.name} remis comme au dernier commit.")
    elif changed:
        raise RuntimeError(
            f"{root.name} contient des fichiers modifiés et non enregistrés dans Git ({len(changed)}) : "
            + ", ".join(changed[:8])
            + (" …" if len(changed) > 8 else "")
            + ". Enregistre-les (commit) ou annule-les, puis relance l'opération."
        )
    git_dir = git_checkouts.git_directory(root)
    shallow = bool(git_dir) and (git_checkouts.common_directory(git_dir) / "shallow").exists()
    current = (git_checkouts.read_checkout(root) or {}).get("branch", "")
    local = git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")[0] == 0
    job.add(f"Récupération de la branche {branch} de {root.name}…")
    # Clone partiel : une branche déjà présente reçoit ses seuls nouveaux commits, rattachés à son
    # historique. Limités au dernier, ils en seraient coupés et ne pourraient jamais la faire avancer.
    code, output = git(
        "fetch",
        *(("--depth", "1") if shallow and not local else ()),
        "--no-tags",
        "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
        timeout=300,
    )
    if code:
        raise repository_clone_error(output)
    if current != branch:
        if local:
            code, output = git("checkout", "-q", branch)
        else:
            # Un clone d'une seule branche ne suit qu'elle : la nouvelle branche est ajoutée au suivi
            # pour qu'un `git pull` lancé à la main fonctionne ensuite.
            code, refspecs = git("config", "--get-all", "remote.origin.fetch")
            if code or "refs/heads/*" not in refspecs:
                git("remote", "set-branches", "--add", "origin", branch)
            code, output = git("checkout", "-q", "-b", branch, "--track", f"origin/{branch}")
        if code:
            raise RuntimeError(f"Changement de branche refusé par Git : {output.strip()[-400:]}")
    if local or current == branch:
        code, output = git("merge", "--ff-only", "-q", f"origin/{branch}")
        if code:
            job.add(
                f"Attention : la branche locale {branch} diffère de celle du serveur ; elle est gardée telle quelle."
            )


def replace_archive_with_clone(job, creator, project, root, url, branch):
    """Remplace une archive SDK par un clone de `branch` ; l'archive est mise de côté, rétablie en cas d'échec."""
    staging = project_staging_imports_root(project)
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="repository-branch-", dir=staging) as temporary:
        checkout = Path(temporary) / root.name
        creator.clone(url, branch, checkout, log=job.add)
        replace_with_staged_checkout(job, project, root, checkout)


def refresh_core_archive(job, creator, project, root, url, branch):
    """Remplace une archive SDK d'Odoo ou d'Enterprise par le dernier commit de `branch`, en archive.

    Pas de dossier .git ajouté : le dépôt de production rangé dans odoo/ peut suivre ces fichiers,
    il y verrait sinon un dépôt imbriqué. Le info.sdk garde ses autres champs et reçoit le nouveau commit.
    """
    staging = project_staging_imports_root(project)
    staging.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="core-refresh-", dir=staging) as temporary:
        checkout = Path(temporary) / root.name
        creator.clone(url, branch, checkout, log=job.add)
        code, output = checkout_git(creator, checkout, "rev-parse", "HEAD", timeout=30)
        commit = output.strip()
        if code or not git_checkouts.SHA_RE.match(commit):
            raise RuntimeError(f"Commit récupéré de {root.name} illisible.")
        remove_module_entry(checkout / ".git")
        try:
            info = json.loads((root / git_checkouts.SDK_INFO_FILE).read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            info = {}
        if not isinstance(info, dict):
            info = {}
        info.update(commit=commit, active_branch=branch)
        (checkout / git_checkouts.SDK_INFO_FILE).write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
        replace_with_staged_checkout(job, project, root, checkout)


def replace_with_staged_checkout(job, project, root, checkout):
    """Met `checkout` à la place de `root` ; l'ancien dossier est mis de côté, rétabli en cas d'échec."""
    backup_root = WORKSPACE / ".odoo_manager_backups" / "repositories" / project
    backup_root.mkdir(parents=True, exist_ok=True)
    backup = unique_child(backup_root, root.name)
    with job_control.protected(f"remplacement du dossier {root.name}"):
        move_module_entry(root, backup)
        try:
            move_module_entry(checkout, root)
        except BaseException:
            if not (root.exists() or root.is_symlink()):
                move_module_entry(backup, root)
            raise
    job.add(f"Ancien dossier mis de côté : {backup}")


def refresh_core_repository_job(job, project, target, branch, local_changes=""):
    """Récupère le dernier commit de la branche d'Odoo ou d'Enterprise, puis relance Odoo s'il tournait."""
    name, root = target["name"], target["root"]
    if branch != target["branch"]:
        raise ValueError(
            f"{name} suit la version d'Odoo du projet (branche {target['branch'] or '?'}) : "
            "seule sa mise à jour est possible, pas un changement de branche."
        )
    tracked_by = enclosing_project_repository(project, root)
    creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
    try:
        if target["kind"] == "git":
            switch_checkout_branch(job, creator, root, branch, local_changes)
        else:
            refresh_core_archive(job, creator, project, root, target["url"], branch)
        if name in ENTERPRISE_REPOSITORY_NAMES:
            # Modules Enterprise apparus avec ce commit : reliés comme à la création du projet.
            creator.link_modules(root, project_addons_link_parent(project), log=job.add, replace=False)
    finally:
        clear_project_module_cache(project)
    commit = (git_checkouts.read_checkout(root) or {}).get("commit", "")
    previous = target["commit"]
    if commit and commit == previous:
        job.add(f"{name} : aucun nouveau commit sur la branche {branch} (commit {commit[:7]}).")
    else:
        job.add(f"{name} : branche {branch} mise à jour, commit {previous[:7] or '?'} → {commit[:7] or '?'}.")
    if tracked_by:
        job.add(
            f"Attention : ces fichiers sont aussi suivis par le dépôt {tracked_by}, qui les voit maintenant "
            "modifiés. Ne les enregistre pas (commit) dans ce dépôt sans le vouloir."
        )
    job.result = {"kind": "repository_branch", "repository": name, "branch": branch, "commit": commit, "modules": []}
    service = project_service()
    if service.odoo_server_state(f"odoo-{project}") != "running":
        job.add("Odoo est arrêté : il utilisera ce code à son prochain démarrage.")
        return
    job.add("Redémarrage d'Odoo pour charger ce code…")
    restart_odoo_server(job, service, project)
    service.wait_project_http(project, log=job.add)
    job.add("Odoo a redémarré avec ce code.")


def switch_repository_branch_job(job, project, repository_id, branch, update_databases=False, local_changes=""):
    """Change la branche d'un dépôt de modules du projet, selon sa nature (voir switchable_repository).

    La branche déjà chargée est mise à jour : son dernier commit est récupéré du serveur.
    Le code vaut pour toutes les bases du projet : avec `update_databases`, chaque base qui utilise
    des modules du dépôt est ensuite mise à jour, pour que ses vues et données suivent ce code.
    """
    target = switchable_repository(project, repository_id)
    project = validate_project(project)
    if target["core"]:
        refresh_core_repository_job(job, project, target, branch, local_changes)
        return
    name, previous, previous_commit = target["name"], target["branch"], target["commit"]
    if target["kind"] == "import":
        job.add(
            f"Réimport de {len(target['modules'])} module(s) de {name} depuis "
            + (f"le dernier commit de la branche {branch}…" if branch == previous else f"la branche {branch}…")
        )
        repository_modules_job(job, project, target["url"], branch, target["modules"])
        modules = target["modules"]
        commit = str((read_imported_sources(project).get(modules[0]) or {}).get("commit") or "")
    else:
        creator = ProjectCreator(SETTINGS, WORKSPACE, project_service())
        root = target["root"]
        before = repository_module_names(creator, root)
        try:
            if target["kind"] == "git":
                switch_checkout_branch(job, creator, root, branch, local_changes)
            else:
                replace_archive_with_clone(job, creator, project, root, target["url"], branch)
            # Les modules apparus sur la nouvelle branche sont reliés comme à la création du projet ;
            # un lien déjà occupé (copie importée, autre dépôt) est laissé tel quel.
            creator.link_modules(root, project_addons_link_parent(project), log=job.add, replace=False)
        finally:
            clear_project_module_cache(project)
        after = repository_module_names(creator, root)
        missing = sorted(before - after)
        if missing:
            job.add(
                f"Absents de la branche {branch} ({len(missing)}) : {', '.join(missing)}. "
                f"Odoo ne les trouvera plus tant que {name} reste sur cette branche."
            )
        modules = sorted(after)
        commit = (git_checkouts.read_checkout(root) or {}).get("commit", "")
    short = commit[:7] or "?"
    if branch != previous:
        job.add(f"{name} : branche {previous or '?'} → {branch} (commit {short}).")
    elif commit and commit == previous_commit:
        job.add(f"{name} : aucun nouveau commit récupéré sur la branche {branch} (commit {short}).")
    else:
        job.add(f"{name} : branche {branch} mise à jour, commit {previous_commit[:7] or '?'} → {short}.")
    job.result = {
        "kind": "repository_branch",
        "repository": name,
        "branch": branch,
        "commit": commit,
        "modules": modules,
    }
    if not update_databases:
        job.add(
            "Toutes les bases du projet utilisent maintenant ce code : mets à jour les modules de ce dépôt "
            "dans chaque base qui les utilise, sinon ses écrans et ses données restent ceux de l'ancienne branche."
        )
        return
    job.result["databases"] = update_repository_databases(job, project, modules)


def update_repository_databases(job, project, modules):
    """Met à jour, base par base, les modules de `modules` installés ; une base en échec n'arrête pas les autres."""
    project_service().ensure_odoo_containers_ready(project, log=job.add)
    databases = repository_installed_databases(project, modules)
    if not databases:
        job.add("Aucune base du projet n'utilise les modules de ce dépôt : rien à mettre à jour.")
        return []
    failures = []
    service = project_service()
    # Odoo reste arrêté d'une base à l'autre : le relancer puis l'attendre entre deux bases coûtait
    # 15 à 50 s chacune, pour l'arrêter aussitôt. Il redémarre une fois, même après un échec ou un arrêt.
    try:
        for index, (db_name, names) in enumerate(databases.items(), start=1):
            job.add("")
            job.add(f"Base {index}/{len(databases)} : mise à jour de {db_name} ({', '.join(names)})")
            try:
                module_command_job(job, "--update-module", project, db_name, ",".join(names), restart=False)
            except Exception as exc:
                failures.append(f"{db_name} ({exc})")
                job.add(f"Mise à jour de {db_name} impossible : {exc}")
    except BaseException:
        service.restart_odoo_server_after_failure(project, log=job.add)
        raise
    job.add("Redémarrage du serveur Odoo...")
    service.start_odoo_server(project, log=job.add)
    service.wait_project_http(project, log=job.add)
    if failures:
        raise RuntimeError(
            f"Branche changée, mais {len(failures)} base(s) sur {len(databases)} n'ont pas pu être mises à jour : "
            + " ; ".join(failures)
        )
    job.add(f"{len(databases)} base(s) mise(s) à jour avec le code de la nouvelle branche.")
    return list(databases)


def extract_zip_module_candidates(project, filename, upload):
    """Extrait un ZIP de modules dans la zone de préparation ; `upload` est son contenu ou son chemin.

    Un chemin est déplacé, pas copié : l'extraction devient propriétaire du fichier reçu.
    """
    project = validate_project(project)
    if not filename.lower().endswith(".zip"):
        raise RuntimeError("Le fichier doit etre un ZIP.")
    if isinstance(upload, Path):
        if not upload.is_file() or upload.stat().st_size == 0:
            raise RuntimeError("Fichier ZIP vide.")
    elif not upload:
        raise RuntimeError("Fichier ZIP vide.")

    imports_root = project_staging_imports_root(project)
    imports_root.mkdir(parents=True, exist_ok=True)
    while True:
        import_dir = unique_child(imports_root, safe_import_name(filename))
        try:
            import_dir.mkdir()
            break
        except FileExistsError:
            continue
    zip_path = import_dir.with_suffix(".zip")

    try:
        if isinstance(upload, Path):
            shutil.move(str(upload), str(zip_path))
        else:
            zip_path.write_bytes(upload)
        skipped_links = safe_extract_zip(zip_path, import_dir)
        candidates = find_module_candidates(import_dir)
        names = [candidate.name for candidate in candidates]
        seen = set()
        duplicates = set()
        for name in names:
            if name in seen:
                duplicates.add(name)
            seen.add(name)
        duplicates = sorted(duplicates)
        if duplicates:
            raise RuntimeError("Modules en double dans le ZIP: " + ", ".join(duplicates))
        return import_dir, candidates, skipped_links
    except Exception:
        shutil.rmtree(import_dir, ignore_errors=True)
        raise
    finally:
        try:
            zip_path.unlink()
        except OSError:
            pass


def inspect_zip_modules(project, filename, upload):
    import_dir, candidates, skipped_links = extract_zip_module_candidates(project, filename, upload)
    try:
        odoo_version = project_odoo_version(project)
        return {
            "modules": [candidate.name for candidate in candidates],
            "ignored_symlinks": len(skipped_links),
            "odoo_version": odoo_version,
            "incompatible": incompatible_module_candidates(candidates, odoo_version),
        }
    finally:
        shutil.rmtree(import_dir, ignore_errors=True)


def import_zip_modules_job(job, project, filename, upload, replace_existing=False, selected_modules=None):
    project = validate_project(project)
    job.add(f"Import ZIP: {filename}")
    job.add(f"Projet cible: {project}")
    if replace_existing:
        job.add("Mode remplacement: actif. Les modules existants seront sauvegardés avant remplacement.")

    import_dir = None
    try:
        import_dir, candidates, skipped_links = extract_zip_module_candidates(project, filename, upload)
        if skipped_links:
            job.add(f"Liens symboliques internes ignores pendant l'extraction securisee: {len(skipped_links)}")
            for name in skipped_links[:10]:
                job.add(f" - {name}")
            if len(skipped_links) > 10:
                job.add(f" - ... {len(skipped_links) - 10} autre(s) lien(s)")

        job.add(f"Modules detectes dans le ZIP: {len(candidates)}")
        for candidate in candidates:
            job.add(f" - {candidate.name}")

        if selected_modules is not None:
            requested = module_name_list(selected_modules)
            by_name = {candidate.name: candidate for candidate in candidates}
            unknown = [name for name in requested if name not in by_name]
            if unknown:
                raise RuntimeError("Modules sélectionnés absents du ZIP: " + ", ".join(unknown))
            candidates = [by_name[name] for name in requested]
            job.add(f"Modules sélectionnés pour l'import: {len(candidates)}")
            for candidate in candidates:
                job.add(f" - {candidate.name}")

        link_module_candidates(job, project, candidates, replace_existing=replace_existing)
    except Exception:
        if import_dir is None:
            job.add("Archive temporaire nettoyée après erreur d'analyse.")
        raise
    finally:
        if import_dir is not None:
            shutil.rmtree(import_dir, ignore_errors=True)
            job.add(f"Archive temporaire nettoyée: {import_dir}")
        # ZIP reçu que l'extraction n'a pas pris en charge (nom refusé, fichier vide) : retiré.
        if isinstance(upload, Path):
            upload.unlink(missing_ok=True)


def compose_service_for(project, pattern="odoo"):
    path = WORKSPACE / project
    code, output = run_capture(docker_command(SETTINGS, "compose", "config", "--services"), cwd=path, timeout=8)
    if code != 0:
        return ""
    for line in output.splitlines():
        service = line.strip()
        if pattern in service.lower():
            return service
    return ""


def event_watch_loop():
    last_overview_json = None
    last_system_json = None
    docker = None
    docker_checked_at = 0.0
    while True:
        try:
            with EVENT_SUBSCRIBERS_LOCK:
                has_subscribers = bool(EVENT_SUBSCRIBERS)
            if has_subscribers:
                # `docker info` et l'état système suivent l'intervalle configuré ; seul
                # `docker ps`, peu coûteux, garde le rythme court des voyants ON/OFF.
                now = time.monotonic()
                refresh_docker = (
                    docker is None or now - docker_checked_at >= docker_poll_seconds() or EVENT_DOCKER_REFRESH.is_set()
                )
                if refresh_docker:
                    EVENT_DOCKER_REFRESH.clear()
                    docker = docker_status(SETTINGS)
                    docker_checked_at = now
                overview_payload = overview(
                    docker,
                    databases_max_age=EVENT_DATABASES_MAX_AGE_SECONDS,
                    odoo_servers_max_age=EVENT_ODOO_SERVERS_MAX_AGE_SECONDS,
                )
                overview_json = json.dumps(overview_payload, sort_keys=True, ensure_ascii=False)
                if overview_json != last_overview_json:
                    last_overview_json = overview_json
                    publish_event("overview", overview_payload)

                if refresh_docker:
                    system_payload = system_status_snapshot(docker)
                    system_json = json.dumps(system_payload, sort_keys=True, ensure_ascii=False)
                    if system_json != last_system_json:
                        last_system_json = system_json
                        publish_event("system_status", system_payload)
            else:
                last_overview_json = None
                last_system_json = None
                docker = None
        except Exception:
            traceback.print_exc()
        if EVENT_WAKE.wait(event_watch_timeout()):
            time.sleep(EVENT_DEBOUNCE_SECONDS)
            EVENT_WAKE.clear()


def event_watch_timeout():
    if not DOCKER_EVENTS.connected:
        return EVENT_WATCH_INTERVAL_SECONDS
    return min(EVENT_WATCH_IDLE_SECONDS, docker_poll_seconds())


def docker_events_command():
    """Commande `docker events` du moteur des réglages, passée par WSL si besoin."""
    command = [str(argument) for argument in docker_command(SETTINGS, *docker_events_arguments())]
    if platform_id() == "windows" and command_uses_wsl(command):
        command = wsl_command_with_cwd(command, Path.home(), SETTINGS, WORKSPACE)
    options = {"cwd": str(Path.home()), "env": command_env(), **hidden_process_kwargs()}
    return command, options


def start_odoo_after_external_start(line):
    """Conteneur Odoo démarré hors du gestionnaire (Docker Desktop, `docker compose up`, API Docker).

    Le conteneur ne lance pas Odoo de lui-même : sans cette relance, le projet restait affiché
    éteint et son adresse répondait 502. Ignoré quand une action du gestionnaire tourne déjà sur
    le projet : c'est elle qui a démarré le conteneur.
    """
    parts = str(line or "").split()
    if len(parts) != 3 or parts[:2] != ["container", "start"] or not parts[2].startswith("odoo-"):
        return None
    project = parts[2][len("odoo-") :]
    if project not in project_dirs():
        return None
    with JOBS_LOCK:
        if any(job.project == project and job.status in JOB_UNFINISHED_STATUSES for job in JOBS.values()):
            return None
    job = Job(f"Démarrer {project}", start_project_job, (project,), project=project)
    job.add("Conteneur démarré hors du gestionnaire : lancement du serveur Odoo.")
    return job


def on_docker_event(line):
    # Ligne vide : l'écoute s'est coupée, Docker vient peut-être de s'arrêter.
    if not line:
        EVENT_DOCKER_REFRESH.set()
    else:
        try:
            start_odoo_after_external_start(line)
        except Exception:
            traceback.print_exc()
    # Un conteneur Odoo démarré ou arrêté hors du gestionnaire change l'état de son serveur.
    invalidate_overview_odoo_servers()
    EVENT_WAKE.set()


DOCKER_EVENTS = DockerEventWatcher(docker_events_command, on_docker_event)


def ensure_event_watch_thread_started():
    global _EVENT_WATCH_THREAD_STARTED
    with _EVENT_WATCH_THREAD_LOCK:
        if _EVENT_WATCH_THREAD_STARTED:
            return
        _EVENT_WATCH_THREAD_STARTED = True
        threading.Thread(target=event_watch_loop, daemon=True).start()
        threading.Thread(target=jobs_event_loop, daemon=True).start()
        DOCKER_EVENTS.start()


CONTAINER_LOG_FILE_CANDIDATES = (
    "/home/odoo/srv/data/odoo.log",
    "/var/log/odoo/odoo.log",
    "/tmp/odoo.log",
)


def discover_container_log_file(container):
    """Return the path of the first non-empty known Odoo log file inside the container, if any."""
    shell = (
        "for f in "
        + " ".join(CONTAINER_LOG_FILE_CANDIDATES)
        + '; do if [ -s "$f" ]; then echo "$f"; exit 0; fi; done; exit 1'
    )
    code, output = run_capture(docker_command(SETTINGS, "exec", container, "sh", "-lc", shell), timeout=10)
    if code == 0 and output.strip():
        return output.strip().splitlines()[0].strip()
    return None


def start_log_follow_process(project):
    """Start a subprocess following the Odoo container logs live, or None if unavailable."""
    container = f"odoo-{project}"
    status = container_status(container)
    if status in {"running", "restarting", "paused"}:
        log_file = discover_container_log_file(container)
        if log_file:
            # Odoo writes request/module traffic to its log file, not to the container's stdout.
            command = docker_command(SETTINGS, "exec", container, "sh", "-lc", f"tail -n 200 -f '{log_file}'")
        else:
            command = docker_command(SETTINGS, "logs", "-f", "--tail", "200", container)
        cwd = WORKSPACE
    else:
        service = compose_service_for(project)
        if not service:
            return None
        command = docker_command(SETTINGS, "compose", "logs", "-f", "--tail", "200", service)
        cwd = WORKSPACE / project
    command, process_cwd = project_service().prepare_command(command, cwd)
    return subprocess.Popen(
        command,
        cwd=str(process_cwd),
        env=command_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        **hidden_process_kwargs(),
    )


def read_container_log_file(container):
    shell = (
        "for f in "
        + " ".join(CONTAINER_LOG_FILE_CANDIDATES)
        + '; do if [ -s "$f" ]; then echo "===== $f ====="; tail -n 260 "$f"; exit 0; fi; done; exit 1'
    )
    code, output = run_capture(docker_command(SETTINGS, "exec", container, "sh", "-lc", shell), timeout=10)
    if code == 0 and output.strip():
        return output.strip()
    return ""


def tail_logs(project, raw=False):
    validate_project(project)
    docker_ok, docker_message = docker_available()
    if not docker_ok:
        return "Docker ne répond pas.\n\n" + docker_message

    container = f"odoo-{project}"
    status = container_status(container)
    sections = [f"Projet: {project}", f"Conteneur: {container} ({status})"]

    if status == "running":
        file_logs = read_container_log_file(container)
        if file_logs:
            sections.append(file_logs if raw else compact_odoo_log_text(file_logs))
            return "\n\n".join(sections)

    if status != "absent":
        code, output = run_capture(docker_command(SETTINGS, "logs", "--tail", "260", container), timeout=12)
        if code == 0 and output.strip():
            sections.append("===== docker logs =====")
            sections.append(output.strip() if raw else compact_odoo_log_text(output.strip()))
            return "\n\n".join(sections)
        if output.strip():
            sections.append("docker logs a retourné une erreur:")
            sections.append(output.strip())

    service = compose_service_for(project)
    if service:
        code, output = run_capture(
            docker_command(SETTINGS, "compose", "logs", "--tail", "260", service), cwd=WORKSPACE / project, timeout=14
        )
        if code == 0 and output.strip():
            sections.append(f"===== docker compose logs {service} =====")
            sections.append(output.strip())
            return "\n\n".join(sections)
        if output.strip():
            sections.append("docker compose logs a retourné une erreur:")
            sections.append(output.strip())

    sections.append("Aucun log Odoo trouvé. Démarre le projet puis réessaie.")
    return "\n\n".join(sections)


INDEX_HTML = """<!doctype html>
<html lang="fr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Odoo Manager API</title>
  <style>
    body {
      margin: 0;
      min-height: 100vh;
      display: grid;
      place-items: center;
      background: #f6f7f9;
      color: #111827;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    main {
      width: min(680px, calc(100vw - 32px));
      border: 1px solid #d8dee8;
      border-radius: 12px;
      background: white;
      box-shadow: 0 18px 50px rgba(15, 23, 42, .08);
      padding: 28px;
    }
    h1 { margin: 0 0 8px; font-size: 24px; }
    p { margin: 0 0 14px; color: #4b5563; line-height: 1.5; }
    code { border-radius: 6px; background: #eef2f7; padding: 2px 6px; }
    a { color: #1d4ed8; font-weight: 600; }
  </style>
</head>
<body>
  <main>
    <h1>Odoo Manager API</h1>
    <p>L'ancienne vue Bootstrap a été retirée et n'est plus exposée par le backend.</p>
    <p>L'interface active est maintenant l'application de bureau Electron. En développement, lance <code>./odoo_next_gui.sh</code>.</p>
  </main>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def discard_request_body(self):
        """Lit le corps avant de refuser la requête.

        Fermer la connexion en laissant des octets non lus fait envoyer un RST par
        Windows : le client perd la réponse 403 et ne voit qu'une connexion coupée.
        Au-delà de la limite JSON, la connexion est coupée sans rien lire.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return
        if length <= 0 or length > MAX_JSON_BODY_BYTES:
            return
        remaining = length
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 65536))
            if not chunk:
                return
            remaining -= len(chunk)

    def reject_untrusted_request(self, require_token=True):
        status, reason = 403, untrusted_request_reason(self.headers)
        if not reason and require_token:
            status, reason = 401, api_token_error(self.headers, query_token=dev_query_token(self.path))
        if not reason:
            return False
        body = json.dumps({"error": reason}, ensure_ascii=False).encode("utf-8")
        try:
            # Laisser un court délai aux corps déjà envoyés, sans attendre indéfiniment
            # un client non authentifié qui annonce un corps sans le transmettre.
            previous_timeout = self.connection.gettimeout()
            self.connection.settimeout(1)
            try:
                self.discard_request_body()
            except TimeoutError:
                pass
            finally:
                self.connection.settimeout(previous_timeout)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            # Sans cet en-tête, le navigateur cache le refus : l'interface croirait le service arrêté
            # au lieu d'expliquer qu'il manque la clé. Une origine étrangère n'en reçoit toujours pas.
            add_cors_headers(self)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        self.close_connection = True
        return True

    def read_json(self):
        raw_length = self.headers.get("Content-Length", "0")
        if not raw_length.isascii() or not raw_length.isdecimal():
            raise ValueError("Content-Length invalide.")
        length = int(raw_length)
        if not length:
            return {}
        if length > MAX_JSON_BODY_BYTES:
            raise ValueError("Requête JSON trop volumineuse.")
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise ValueError("Content-Type application/json requis.")
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_OPTIONS(self):
        # Le navigateur n'envoie aucun en-tête applicatif avec la requête préalable CORS.
        if self.reject_untrusted_request(require_token=False):
            return
        self.send_response(204)
        add_cors_headers(self)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-SDK-Manager-Token, X-Odoo-Database-Name, X-Odoo-Master-Password, "
            "X-Odoo-Copy, X-Odoo-Neutralize, X-File-Name",
        )
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def dispatch(self, method):
        """Sert la requête par la route qui correspond au chemin ; voir ROUTER en fin de module."""
        if self.reject_untrusted_request():
            return None
        parsed = urllib.parse.urlparse(self.path)
        route, params = ROUTER.resolve(method, parsed.path)
        if route is None:
            return json_response(self, {"error": "Route introuvable."}, status=404)
        request = RouteRequest(self, params, urllib.parse.parse_qs(parsed.query))
        try:
            result = route.view(request)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return None
        except Exception as exc:
            return route.on_error(self, exc)
        if result is None:
            return None
        payload, status = result if isinstance(result, tuple) else (result, 200)
        return json_response(self, payload, status=status)

    def do_GET(self):
        return self.dispatch("GET")

    def do_POST(self):
        return self.dispatch("POST")

    def do_DELETE(self):
        return self.dispatch("DELETE")

    def write_sse(self, event_type, payload):
        message = f"event: {event_type}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        self.wfile.write(message.encode("utf-8"))
        self.wfile.flush()

    def stream_events(self):
        """Long-lived SSE connection pushing live overview/system_status updates."""
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            # no-transform : un proxy (next dev) ne doit ni compresser ni retenir le flux.
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            add_cors_headers(self)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return None

        subscriber_queue = queue.Queue(maxsize=20)
        with EVENT_SUBSCRIBERS_LOCK:
            EVENT_SUBSCRIBERS.add(subscriber_queue)
        try:
            self.wfile.write(b"retry: 2000\n\n")
            docker = docker_status(SETTINGS)
            self.write_sse("overview", overview(docker))
            self.write_sse("system_status", system_status_snapshot(docker))
            while True:
                try:
                    message = subscriber_queue.get(timeout=15)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(message.encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return None
        except Exception:
            traceback.print_exc()
            return None
        finally:
            with EVENT_SUBSCRIBERS_LOCK:
                EVENT_SUBSCRIBERS.discard(subscriber_queue)

    def stream_project_logs(self, project, raw=False):
        """Long-lived SSE connection tailing the Odoo container logs live."""
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            # no-transform : un proxy (next dev) ne doit ni compresser ni retenir le flux.
            self.send_header("Cache-Control", "no-cache, no-transform")
            self.send_header("X-Accel-Buffering", "no")
            add_cors_headers(self)
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return None

        process = None
        try:
            try:
                process = start_log_follow_process(project)
            except OSError as exc:
                self.write_sse("log", {"line": f"Impossible de suivre les logs: {exc}"})
                self.write_sse("log_end", {})
                return None
            if process is None:
                self.write_sse(
                    "log",
                    {"line": "Aucun conteneur Odoo actif pour ce projet. Démarre le projet puis réessaie."},
                )
                self.write_sse("log_end", {})
                return None
            with ACTIVE_PROCESSES_LOCK:
                ACTIVE_PROCESSES.add(process)
            self.write_sse("log", {"line": f"--- Suivi en direct des logs de {project} ---"})
            assert process.stdout is not None
            display = None if raw else OdooLogDisplay()
            for line in process.stdout:
                lines = [line.rstrip("\n")] if display is None else display.feed(line)
                for visible_line in lines:
                    self.write_sse("log", {"line": visible_line})
            if display is not None:
                for visible_line in display.finish():
                    self.write_sse("log", {"line": visible_line})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return None
        except Exception:
            traceback.print_exc()
            return None
        finally:
            if process is not None:
                with ACTIVE_PROCESSES_LOCK:
                    ACTIVE_PROCESSES.discard(process)
                if process.poll() is None:
                    try:
                        process.terminate()
                    except OSError:
                        pass
                try:
                    process.wait(timeout=3)
                except Exception:
                    try:
                        process.kill()
                    except OSError:
                        pass


# ---------------------------------------------------------------------------
# Routes de l'API locale
#
# Une vue reçoit un RouteRequest et renvoie soit la charge JSON (réponse 200), soit
# (charge, statut), soit None quand elle a déjà répondu elle-même (flux, page HTML).
# Ses exceptions sont traduites par la politique d'erreur de sa route.
# ---------------------------------------------------------------------------


def read_route_errors(handler, exc):
    """Lectures : projet disparu en 404 silencieux, entrée invalide en 400, le reste en 500."""
    if isinstance(exc, ProjectNotFoundError):
        return json_response(handler, {"error": str(exc), "code": PROJECT_NOT_FOUND_CODE}, status=404)
    if isinstance(exc, ValueError):
        return json_response(handler, {"error": str(exc)}, status=400)
    traceback.print_exc()
    return json_response(handler, {"error": str(exc)}, status=500)


def write_route_errors(handler, exc):
    """Écritures : tout refus est une requête à corriger, en 400."""
    return json_response(handler, {"error": str(exc)}, status=400)


def cancel_route_errors(handler, exc):
    """Arrêt d'une action : une action déjà terminée ou non arrêtable est un conflit d'état."""
    return json_response(handler, {"error": str(exc)}, status=409 if isinstance(exc, ValueError) else 400)


# --- Lectures ---------------------------------------------------------------


def serve_fallback_page(request):
    html_response(request.handler, INDEX_HTML)


def serve_favicon(request):
    # Demandé d'office par le navigateur sur la page de secours : ce n'est pas une erreur du service.
    empty_response(request.handler)


def health_payload(_request):
    return {
        "ok": True,
        "pid": os.getpid(),
        "instance_id": os.environ.get("ODOO_MANAGER_INSTANCE_ID", ""),
        "port": PORT,
        "log_file": str(RUNTIME_LOG_PATH),
    }


def jobs_payload(request):
    detail_value = request.query_value("detail")
    detail_job_id = int(detail_value) if detail_value.isdigit() else None
    output_value = request.query_value("output_from")
    output_from = int(output_value) if detail_job_id and output_value.isdigit() else None
    return {"jobs": jobs_snapshot(detail_job_id=detail_job_id, compact=True, output_from=output_from)}


def serve_event_stream(request):
    request.handler.stream_events()


def serve_project_log_stream(request):
    project = validate_project(request.param("project"))
    request.handler.stream_project_logs(project, raw=truthy(request.query_value("raw")))


def project_modules_payload(request):
    project = validate_project(request.param("project"))
    db_name = request.query_value("db")
    if db_name:
        validate_db(db_name)
    modules = modules_for(project, db_name)
    return {"modules": modules, "repositories": module_repositories(project, modules)}


def project_addon_links_payload(request):
    # addon_links_snapshot valide lui-même le projet.
    return addon_links_snapshot(request.param("project"))


def project_languages_payload(request):
    project = validate_project(request.param("project"))
    db_name = validate_odoo_db(request.query_value("db"))
    return {"languages": installed_languages(project, db_name)}


def project_dependencies_payload(request):
    """Modules absents du code et modules qu'Odoo n'en chargera pas, pour une base."""
    project = validate_project(request.param("project"))
    db_name = validate_odoo_db(request.query_value("db"))
    states = installed_modules(project, db_name)
    if not states:
        raise RuntimeError(f"Impossible de lire les modules de {db_name} : PostgreSQL est-il démarré ?")
    report = dependency_report(
        module_dependency_graph(project),
        states,
        excluded=ignored_missing_modules(project, db_name),
        database_only=DATABASE_ONLY_MODULES,
    )
    return {"project": project, "db": db_name, **report}


def project_socle_payload(request):
    project = validate_project(request.param("project"))
    db_name = request.query_value("db")
    if db_name:
        validate_odoo_db(db_name)
    return socle_catalog(project, db_name)


def project_socle_plan_payload(request):
    project = validate_project(request.param("project"))
    db_name = validate_odoo_db(request.query_value("db"))
    return socle_install_plan(project, db_name, request.query_value("presets"))


def project_databases_payload(request):
    return {"databases": list_databases_for(validate_project(request.param("project")))}


def project_database_versions_payload(request):
    project = validate_project(request.param("project"))
    versions, incomplete = database_base_versions(project, list_databases_for(project))
    return {"versions": versions, "incomplete": incomplete}


def project_logs_payload(request):
    project = validate_project(request.param("project"))
    return {"logs": tail_logs(project, raw=truthy(request.query_value("raw")))}


def project_diagnostics_payload(request):
    db_name = request.query_value("db")
    return project_diagnostics(
        validate_project(request.param("project")), validate_odoo_db(db_name) if db_name else None
    )


def project_odoo_server_payload(request):
    """État du serveur Odoo relu sans cache, juste avant d'ouvrir le navigateur."""
    project = validate_project(request.param("project"))
    status = container_statuses((f"odoo-{project}",))[f"odoo-{project}"]
    server = odoo_server_status(project) if status == "running" else None
    if server is not None and server != "unknown":
        with OVERVIEW_ODOO_SERVERS_CACHE_LOCK:
            OVERVIEW_ODOO_SERVERS_CACHE[project] = (time.monotonic(), server)
    return {"project": project, "odoo_status": status, "odoo_server": server}


# --- Écritures --------------------------------------------------------------


def shutdown_service(request):
    handler = request.handler
    json_response(handler, {"ok": True})

    def shutdown_server():
        DOCKER_EVENTS.stop()
        terminate_active_subprocesses()
        terminate_project_processes()
        handler.server.shutdown()

    threading.Thread(target=shutdown_server, daemon=True).start()


def report_interface_error(request):
    payload = request.handler.read_json()
    record_manager_error(
        "Interface",
        payload.get("message", ""),
        details=payload.get("details", ""),
        project=payload.get("project", ""),
    )
    return {"ok": True}, 201


# Réglages sans effet sur les chemins d'une action en cours. Closing onboarding changes no path
# used by a running job; the first project creation sends it right after starting its job.
# Masquer le bandeau de migration se fait souvent pendant la copie qu'il a lancée. L'apparence
# de l'interface ne touche à aucun chemin : la bascule vers l'interface affinée depuis son
# bandeau doit fonctionner même pendant une action.
INTERFACE_ONLY_SETTINGS = frozenset(
    {
        "onboarding_completed",
        "create_workspace",
        "migration_banner_dismissed",
        "beta_interface_banner_dismissed",
        "interface_layout",
        "fast_project_creation",
        "sticky_header",
        "seasonal_decorations",
        "tune_postgres",
        "auto_stop_hours",
    }
)

PROJECT_HOST_RULE_RE = re.compile(r"Host\(\s*`([^`]+)`\s*\)")


def odoo_project_origin_reason(origin):
    """Refuse l'adresse d'un projet Odoo : une page servie par Odoo, et donc par n'importe quel
    module installé, pourrait lancer des actions dans le gestionnaire.

    Reconnaît dev.<projet>.localhost et ses variantes, et les adresses Traefik du compose du projet.
    """
    host = urllib.parse.urlsplit(origin).hostname or ""
    labels = set(host.split("."))
    service = project_service()
    for project in service.list_projects():
        hosts = set()
        compose = service.compose_file(project)
        if compose:
            try:
                content = compose.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            hosts = {value.strip().lower() for value in PROJECT_HOST_RULE_RE.findall(content)}
        if project.lower() in labels or host in hosts:
            return (
                f"{origin} est l'adresse du projet Odoo {project} : elle ne peut pas lancer d'actions "
                "dans le gestionnaire. Retire-la des adresses de l'interface, dans Paramètres › Avancé."
            )
    return ""


def validated_allowed_origins(value):
    """Adresses réglées dans l'interface : une entrée refusée est signalée, jamais ignorée en silence."""
    if not isinstance(value, (list, tuple)):
        raise ValueError("Liste d'adresses de l'interface illisible.")
    origins = []
    for raw in value:
        origin = normalize_browser_origin(raw)
        if not origin:
            raise ValueError(
                f"Adresse non reconnue : « {str(raw).strip()} ». Écris-la comme dans la barre d'adresse, "
                "par exemple http://rika.localhost, sans chemin ni *."
            )
        reason = odoo_project_origin_reason(origin)
        if reason:
            raise ValueError(reason)
        if origin not in origins:
            origins.append(origin)
    return origins


def update_settings(request):
    payload = request.handler.read_json()
    with JOBS_LOCK:
        running = [job.title for job in JOBS.values() if job.status in JOB_UNFINISHED_STATUSES]
    if running and not set(payload) <= INTERFACE_ONLY_SETTINGS:
        raise ValueError(
            "Traitement en cours : "
            + ", ".join(running)
            + ". Consulte le suivi des actions avant de modifier les paramètres."
        )
    create_workspace = bool(payload.pop("create_workspace", False))
    if "allowed_origins" in payload:
        payload["allowed_origins"] = validated_allowed_origins(payload["allowed_origins"])
    settings = SETTINGS_STORE.update(payload, create_workspace=create_workspace)
    apply_settings(settings)
    return {"settings": settings_snapshot()}


def start_docker_engine(_request):
    result = start_docker(SETTINGS)
    return result, 200 if result.get("ok") else 400


def generate_ssh_key_view(request):
    payload = request.handler.read_json()
    return generate_ssh_key(payload.get("comment", ""), replace=truthy(payload.get("replace", False))), 201


def open_postgresql_console_view(request):
    project = validate_project(request.param("project"))
    payload = request.handler.read_json()
    return open_postgresql_console(project, payload.get("db", ""))


def restore_database_upload(request):
    handler = request.handler
    project = validate_project(request.param("project"))
    content_length = int(handler.headers.get("Content-Length", "0"))
    if content_length <= 0:
        raise ValueError("Fichier de sauvegarde ZIP manquant.")
    if content_length > MAX_DATABASE_BACKUP_BYTES:
        max_gb = MAX_DATABASE_BACKUP_BYTES / (1024 * 1024 * 1024)
        raise ValueError(f"Sauvegarde trop volumineuse. Limite configurée: {max_gb:.0f} Go.")
    if handler.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() not in {
        "application/zip",
        "application/octet-stream",
    }:
        raise ValueError("Format de téléversement invalide. Sélectionne une sauvegarde ZIP Odoo.")

    db_name = validate_new_db(urllib.parse.unquote(handler.headers.get("X-Odoo-Database-Name", "")))
    # La restauration ne passe plus par le gestionnaire de bases d'Odoo : le master password
    # éventuellement envoyé par une ancienne interface n'est plus utilisé.
    copy_database = truthy(handler.headers.get("X-Odoo-Copy", "1"))
    neutralize = truthy(handler.headers.get("X-Odoo-Neutralize", "1"))
    filename = urllib.parse.unquote(handler.headers.get("X-File-Name", "backup.zip"))
    filename = SAFE_IMPORT_NAME_RE.sub("_", Path(filename).name) or "backup.zip"
    if not filename.lower().endswith(".zip"):
        raise ValueError("La sauvegarde doit être un fichier ZIP.")

    staging_root = database_restore_staging_root(project)
    staging_root.mkdir(parents=True, exist_ok=True)
    free_space = shutil.disk_usage(staging_root).free
    if free_space < content_length + 512 * 1024 * 1024:
        raise ValueError("Espace disque insuffisant pour préparer la restauration.")
    destination = staging_root / f"{time.strftime('%Y%m%d_%H%M%S')}_{time.time_ns()}_{filename}"
    try:
        save_request_body_to_file(handler.rfile, content_length, destination)
        details = validate_odoo_backup_archive(destination)
        ensure_backup_matches_project_version(project, details)
        job = Job(
            f"Restaurer {db_name} dans {project}",
            restore_database_job,
            (project, destination, filename, db_name, copy_database, neutralize),
            project=project,
        )
    except BaseException:
        # L'archive refusée ne reste pas dans la zone de préparation ; acceptée, l'action en devient propriétaire.
        destination.unlink(missing_ok=True)
        raise
    return {"job": job_creation_payload(job), "backup": details}, 201


# Connexion aux sauvegardes Sudokeys : identifiants et liste restent en mémoire, le temps que le
# gestionnaire tourne. Le mot de passe n'est jamais écrit sur le disque ; seul l'identifiant est
# retenu dans les réglages pour pré-remplir le formulaire.
REMOTE_BACKUPS_LOCK = threading.Lock()
REMOTE_BACKUPS = {"login": "", "password": "", "backups": {}, "ignored": 0, "listed_at": None}


def remote_backups_snapshot():
    with REMOTE_BACKUPS_LOCK:
        backups = list(REMOTE_BACKUPS["backups"].values())
        connected = bool(REMOTE_BACKUPS["password"])
        login = REMOTE_BACKUPS["login"] or SETTINGS.sudokeys_login
        ignored = REMOTE_BACKUPS["ignored"]
        listed_at = REMOTE_BACKUPS["listed_at"]
    return {
        "connected": connected,
        "login": login,
        "backups": [backup.to_payload() for backup in backups],
        "ignored": ignored,
        "listed_at": listed_at,
    }


def remote_backups_view(_request):
    return remote_backups_snapshot()


def list_remote_backups_view(request):
    """Se connecte à sudokeys.com (identifiants envoyés ou retenus) et relit la liste des sauvegardes."""
    global SETTINGS
    payload = request.handler.read_json()
    with REMOTE_BACKUPS_LOCK:
        login = str(payload.get("login") or REMOTE_BACKUPS["login"] or "").strip()
        password = str(payload.get("password") or "") or (
            REMOTE_BACKUPS["password"] if login == REMOTE_BACKUPS["login"] else ""
        )
    if not login or not password:
        raise ValueError("Saisis ton identifiant et ton mot de passe sudokeys.com.")
    try:
        accesses = remote_backups.fetch_backup_accesses(login, password)
        backups, ignored = remote_backups.list_backups(accesses)
    except remote_backups.RemoteBackupError as exc:
        raise ValueError(str(exc)) from exc
    with REMOTE_BACKUPS_LOCK:
        REMOTE_BACKUPS.update(
            login=login,
            password=password,
            backups={backup.id: backup for backup in backups},
            ignored=ignored,
            listed_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
        )
    if SETTINGS.sudokeys_login != login:
        # Sans apply_settings : changer l'identifiant ne touche à aucun chemin ni à Docker.
        try:
            SETTINGS = SETTINGS_STORE.update({"sudokeys_login": login})
        except (OSError, ValueError) as exc:
            print(f"Identifiant Sudokeys non retenu : {exc}", file=sys.stderr)
    return remote_backups_snapshot()


def forget_remote_backups_view(_request):
    with REMOTE_BACKUPS_LOCK:
        REMOTE_BACKUPS.update(password="", backups={}, ignored=0, listed_at=None)
    return remote_backups_snapshot()


def restore_remote_backup_action(payload):
    project = payload_project(payload)
    db_name = validate_new_db(str(payload.get("db", "")))
    with REMOTE_BACKUPS_LOCK:
        backup = REMOTE_BACKUPS["backups"].get(str(payload.get("backup", "")))
    if backup is None:
        raise ValueError("Cette sauvegarde n'est plus dans la liste : actualise la liste des sauvegardes Sudokeys.")
    return Job(
        f"Récupérer et restaurer {db_name} dans {project}",
        restore_remote_backup_job,
        (project, backup, db_name, truthy(payload.get("neutralize", True))),
        project=project,
    )


def inspect_repository_view(request):
    payload = request.handler.read_json()
    db_name = str(payload.get("db") or "")
    if db_name:
        validate_odoo_db(db_name)
    # inspect_repository_modules valide lui-même le projet.
    return inspect_repository_modules(
        request.param("project"), payload.get("url", ""), payload.get("branch", ""), db_name
    )


MAX_MODULE_ZIP_BYTES = 250 * 1024 * 1024
MODULE_ZIP_FREE_SPACE_MARGIN_BYTES = 256 * 1024 * 1024


def receive_module_zip_upload(handler, project):
    """Champs du formulaire et ZIP reçu, écrit sur disque au fil de la réception.

    Le ZIP ne passe plus par la mémoire : ni pendant la réception, ni pendant l'attente de
    l'action dans la file du projet. Retourne (champs, chemin du ZIP, nom du fichier).
    """
    length = int(handler.headers.get("Content-Length", "0"))
    if length <= 0:
        raise ValueError("Fichier ZIP manquant.")
    if length > MAX_MODULE_ZIP_BYTES:
        raise ValueError("ZIP trop volumineux. Limite: 250 Mo.")
    staging = project_staging_imports_root(project)
    staging.mkdir(parents=True, exist_ok=True)
    # Le ZIP reçu, puis son contenu extrait : de quoi tenir les deux, avec une marge.
    if shutil.disk_usage(staging).free < 2 * length + MODULE_ZIP_FREE_SPACE_MARGIN_BYTES:
        raise ValueError("Espace disque insuffisant pour importer ce ZIP.")
    destination = staging / f".upload-{time.time_ns()}.zip"
    try:
        fields, filename = save_multipart_upload(
            handler.rfile, length, handler.headers.get("Content-Type", ""), destination, "zip"
        )
        if filename is None:
            raise ValueError("Champ fichier ZIP introuvable.")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return fields, destination, filename or "modules.zip"


def inspect_module_zip_view(request):
    project = validate_project(request.param("project"))
    _fields, upload, filename = receive_module_zip_upload(request.handler, project)
    try:
        return inspect_zip_modules(project, filename, upload)
    finally:
        upload.unlink(missing_ok=True)


def import_module_zip_view(request):
    project = validate_project(request.param("project"))
    fields, upload, filename = receive_module_zip_upload(request.handler, project)
    try:
        replace_existing = truthy(fields.get("replace_existing"))
        selected_modules = fields.get("modules")
        if selected_modules is not None:
            module_name_list(selected_modules)
        job = Job(
            f"Importer ZIP {filename}",
            import_zip_modules_job,
            (project, filename, upload, replace_existing, selected_modules),
            project=project,
        )
    except BaseException:
        # Refusé, le ZIP ne reste pas dans la zone de préparation ; accepté, l'action en devient propriétaire.
        upload.unlink(missing_ok=True)
        raise
    return {"job": job_creation_payload(job)}, 201


def cancel_job_view(request):
    request.handler.read_json()
    return {"job": job_creation_payload(cancel_job(int(request.params["job"])))}


def create_job_view(request):
    payload = request.handler.read_json()
    build = JOB_ACTIONS.get(payload.get("action"))
    if build is None:
        return {"error": "Action inconnue."}, 400
    return {"job": job_creation_payload(build(payload))}, 201


def clear_errors_view(_request):
    clear_manager_errors()
    return {"ok": True}


def delete_job_view(request):
    delete_job_history(int(request.params["job"]))
    return {"ok": True}


def clear_jobs_view(_request):
    return {"ok": True, "running": clear_jobs_history()}


def clear_project_jobs_view(request):
    project = validate_project(request.param("project"))
    payload = request.handler.read_json()
    ids = payload.get("ids") if isinstance(payload, dict) else None
    if not isinstance(ids, list) or any(type(job_id) is not int or job_id <= 0 for job_id in ids):
        raise ValueError("Liste d'actions invalide.")
    return {"ok": True, "running": clear_jobs_history(project=project, job_ids=set(ids))}


# --- Actions de POST /api/jobs ----------------------------------------------
#
# Chaque action valide la requête puis crée son Job ; une exception devient un refus 400.


def payload_project(payload):
    return validate_project(payload.get("project", ""))


def payload_database(payload):
    return validate_odoo_db(payload.get("db", ""))


def project_job(title, target):
    """Action sur un projet sans autre paramètre : démarrer, arrêter, vérifier ses liens…"""

    def build(payload):
        project = payload_project(payload)
        return Job(title.format(project=project), target, (project,), project=project)

    return build


def database_job(title, target):
    """Action sur une base d'un projet, sans autre paramètre."""

    def build(payload):
        project = payload_project(payload)
        db_name = payload_database(payload)
        return Job(title.format(db=db_name), target, (project, db_name), project=project)

    return build


def database_modules_job(title, target):
    """Action sur une liste de modules d'une base."""

    def build(payload):
        project = payload_project(payload)
        db_name = payload_database(payload)
        modules = validate_modules(payload.get("modules", ""))
        return Job(title.format(db=db_name, modules=modules), target, (project, db_name, modules), project=project)

    return build


def module_command_action(flag, label):
    def build(payload):
        project = payload_project(payload)
        db_name = payload_database(payload)
        modules = validate_modules(payload.get("modules", ""))
        names = [name for name in modules.split(",") if name.strip()]
        # Au-delà de trois modules, le titre ne garde que le nombre : la liste complète est dans le journal.
        subject = modules.replace(",", ", ") if len(names) <= 3 else f"{len(names)} modules"
        return Job(
            f"{label} {subject} sur {db_name}", module_command_job, (flag, project, db_name, modules), project=project
        )

    return build


def link_iotbox_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    # Installe un module dans la base : elle attend aussi les autres actions du projet.
    return Job(
        f"Relier l'IoT Box à {db_name}",
        link_iotbox_job,
        (project, db_name),
        project=project,
        resources={"iotbox", f"project:{project}"},
    )


def repository_modules_action(payload):
    project = payload_project(payload)
    url, branch, names, commit = validate_module_repository(
        payload.get("url"), payload.get("branch"), payload.get("modules"), payload.get("commit")
    )
    return Job(
        f"Importer des modules depuis Git · {project}",
        repository_modules_job,
        (project, url, branch, names, commit),
        project=project,
    )


def module_sources_action(payload):
    project = payload_project(payload)
    names = module_name_list(str(payload.get("modules") or "").strip())
    # Lecture seule : la recherche ne bloque ni le démarrage du projet ni ses autres actions.
    return unfinished_job(module_sources_job, project) or Job(
        f"Chercher des modules dans tes dépôts · {project}",
        module_sources_job,
        (project, names),
        project=project,
        resources=(),
    )


def switch_repository_branch_action(payload):
    project = payload_project(payload)
    branch = validate_git_ref(payload.get("branch"))
    target = switchable_repository(project, payload.get("repository"))
    update_databases = truthy(payload.get("update_databases"))
    local_changes = str(payload.get("local_changes") or "")
    if local_changes and local_changes not in LOCAL_CHANGES_CHOICES:
        raise ValueError("Choix inconnu pour les fichiers modifiés.")
    return Job(
        (
            f"Mettre à jour le dépôt · {target['name']} ({branch})"
            if branch == target["branch"]
            else f"Changer de branche · {target['name']} → {branch}"
        )
        + (" et mettre à jour les bases" if update_databases else ""),
        switch_repository_branch_job,
        (project, str(payload.get("repository")), branch, update_databases, local_changes),
        project=project,
    )


def restore_module_source_action(payload):
    project = payload_project(payload)
    # `modules` (« a,b ») rétablit tout un dépôt d'un coup ; `module` reste accepté pour un seul.
    names = module_name_list(str(payload.get("modules") or payload.get("module") or "").strip())
    target = names[0] if len(names) == 1 else f"{len(names)} modules"
    return Job(
        f"Revenir à la version du dépôt · {target}",
        restore_module_source_job,
        (project, ",".join(names)),
        project=project,
    )


def update_all_modules_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    title_suffix = " sans filestore complet" if truthy(payload.get("allow_missing_filestore")) else ""
    module_states = installed_modules(project, db_name)
    available_names = {path.name for path in module_dirs(project)}
    local_exceptions = active_local_module_exceptions(
        project,
        db_name,
        states=module_states,
        available_names=available_names,
    )
    if not local_exceptions:
        return Job(
            f"Mettre à jour tous les modules sur {db_name}{title_suffix}",
            update_all_modules_job,
            (project, db_name, "all"),
            project=project,
        )
    modules = available_update_modules(
        project,
        db_name,
        states=module_states,
        available_names=available_names,
        excluded_names=local_exceptions,
    )
    if not modules:
        raise ValueError("Aucun module installé avec code disponible à mettre à jour.")
    return Job(
        f"Mettre à jour les modules disponibles sur {db_name}{title_suffix}",
        update_all_modules_job,
        (project, db_name, ",".join(modules)),
        project=project,
    )


def update_local_modules_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    modules = available_update_modules(project, db_name)
    if not modules:
        raise ValueError("Aucun addon projet installé à mettre à jour.")
    return Job(
        f"Mettre à jour les addons projet sur {db_name}",
        module_command_job,
        ("--update-module", project, db_name, ",".join(modules)),
        project=project,
    )


def create_project_action(payload):
    name = validate_new_project_name(normalize_project_name(payload.get("name", "")))
    # Traefik ignore la casse : dev.AKAAZ.localhost et dev.akaaz.localhost seraient la même adresse.
    homonym = next((project for project in project_dirs() if project.lower() == name), None)
    if homonym:
        raise ValueError(f"Le projet {homonym.upper()} existe déjà : choisis un autre nom.")
    source_type = str(payload.get("source_type", "standard") or "standard").strip()
    version = str(payload.get("version", "") or "").strip()
    repository_url = str(payload.get("repository_url", "") or "").strip()
    repository_branch = str(payload.get("repository_branch", "") or "").strip()
    rika_instance = str(payload.get("rika_instance", "") or "").strip()
    rika_login = str(payload.get("rika_login", "") or "").strip()
    rika_password = str(payload.get("rika_password", "") or "")
    if source_type not in {"standard", "gitlab", "rika"}:
        raise ValueError("Type de source invalide.")
    if source_type != "rika" or version:
        version = validate_odoo_version(version)
    if source_type == "rika" and (not rika_instance or not rika_login or not rika_password):
        raise ValueError("L'instance et les identifiants RIKA sont requis.")
    if source_type == "gitlab":
        repository_url = validate_gitlab_repository(repository_url)
        repository_branch = validate_git_ref(repository_branch)
    if (WORKSPACE / name).exists() or (WORKSPACE / name).is_symlink():
        raise ValueError(f"Un projet nommé {name} existe déjà dans le workspace.")
    start_after_creation = truthy(payload.get("start_after_creation", True))
    return Job(
        f"Créer le projet {name or 'Odoo'}",
        create_project_job,
        (
            name,
            version,
            source_type,
            repository_url,
            repository_branch,
            rika_instance,
            rika_login,
            rika_password,
            start_after_creation,
        ),
        project=name,
    )


def migrate_project_action(payload):
    name = validate_new_project_name(payload.get("project", ""))
    return Job(
        f"Migrer {name} vers l'environnement Linux",
        migrate_project_job,
        (name, bool(payload.get("force"))),
        project=name,
    )


def create_database_action(payload):
    project = payload_project(payload)
    db_name = validate_new_db(payload.get("db", ""))
    return Job(
        f"Créer base {db_name}",
        create_database_job,
        (
            project,
            db_name,
            payload.get("master_pwd", ""),
            payload.get("login", ""),
            payload.get("password", ""),
            payload.get("lang", "fr_FR"),
            payload.get("country", ""),
            bool(payload.get("demo", False)),
        ),
        project=project,
    )


def drop_database_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    return Job(
        f"Supprimer base {db_name}",
        drop_database_job,
        (project, db_name, payload.get("master_pwd", "")),
        project=project,
    )


def drop_retention_database_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    return Job(f"Supprimer base {db_name}", drop_retention_database_job, (project, db_name), project=project)


def validated_name_list(value):
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item for item in value):
        raise ValueError("Liste d'éléments à traiter invalide.")
    return sorted(set(value))


def duplicate_database_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    new_name = validate_new_db(payload.get("new_name", ""))
    return Job(
        f"Dupliquer {db_name} vers {new_name}",
        duplicate_database_job,
        (project, db_name, new_name, payload.get("master_pwd", ""), bool(payload.get("neutralize", True))),
        project=project,
    )


def reset_all_translations_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    languages = validate_language_codes(payload.get("languages", ""))
    return Job(
        f"Réinitialiser toutes les traductions de {db_name}",
        reset_all_translations_job,
        (project, db_name, ",".join(languages)),
        project=project,
    )


def reset_admin_password_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    password = validate_admin_password(payload.get("password"))
    return Job(
        f"Réinitialiser le mot de passe admin de {db_name}",
        reset_admin_password_job,
        (project, db_name, password),
        project=project,
    )


def create_test_user_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    login = validate_test_user_login(payload.get("login"))
    return Job(
        f"Créer l'utilisateur de recette {login} sur {db_name}",
        create_test_user_job,
        (project, db_name, login, bool(payload.get("with_settings", False))),
        project=project,
    )


def delete_project_action(payload):
    project = payload_project(payload)
    # Double clic ou double envoi : la seconde suppression échouerait sur un projet déjà parti.
    return unfinished_job(delete_project_job, project) or Job(
        f"Supprimer {project}", delete_project_job, (project,), project=project
    )


def uninstall_action(payload):
    delete_projects = payload.get("delete_projects") is True
    return unfinished_job(uninstall_job, None) or Job(
        "Désinstaller SDK Local Manager", uninstall_job, (delete_projects,), resources={"*"}
    )


def delete_module_code_action(payload):
    project = payload_project(payload)
    modules = validate_modules(payload.get("modules", ""))
    db_name = str(payload.get("db", "") or "").strip()
    uninstall_first = bool(payload.get("uninstall_first", False))
    if uninstall_first:
        db_name = validate_odoo_db(db_name)
    return Job(
        f"Supprimer modules {modules} du projet",
        delete_module_code_job,
        (project, modules, db_name, uninstall_first),
        project=project,
    )


def install_socle_action(payload):
    project = payload_project(payload)
    db_name = payload_database(payload)
    presets = ",".join(validate_socle_presets(payload.get("presets", "")))
    return Job(f"Installer le socle sur {db_name}", install_socle_job, (project, db_name, presets), project=project)


def container_command_job(job, project, command):
    project = validate_project(project)
    service = project_service()
    container = f"odoo-{project}"
    if not service.is_running(container):
        raise RuntimeError("Le conteneur Odoo du projet n'est pas démarré.")
    job.add(f"Commande dans le conteneur Odoo du projet {project}.")
    # La commande n'est pas réécrite automatiquement dans l'historique des actions.
    first_line = True

    def output(line):
        nonlocal first_line
        if first_line:
            first_line = False
            if str(line).startswith("$ "):
                return
        job.add_raw(str(line))

    code = service.stream(service.docker("exec", container, "sh", "-lc", "exec </dev/null\n" + command), log=output)
    if code:
        raise RuntimeError(f"La commande s'est terminée avec le code {code}.")


def container_command_action(payload):
    project = payload_project(payload)
    command = payload.get("command")
    if not isinstance(command, str) or not command.strip() or len(command.encode("utf-8")) > 8192 or "\x00" in command:
        raise ValueError("Saisis une commande valide de 8 192 octets maximum.")
    return Job(f"Commande Odoo · {project}", container_command_job, (project, command), project=project)


MODULE_LIST_RE = re.compile(r"^[a-z0-9_]+(,[a-z0-9_]+)*$")


def create_ticket_annex_action(payload):
    project = payload_project(payload)
    ref = ticket_annexes.normalize_ref(payload.get("ref"))
    copy = bool(payload.get("copy"))
    arguments = (
        project,
        ref,
        str(payload.get("subject") or ""),
        str(payload.get("repository") or ""),
        validate_odoo_db(payload.get("db", "")),
        copy,
        str(payload.get("master_pwd") or "") if copy else "",
        str(payload.get("branch") or "").strip(),
        str(payload.get("repository_url") or "").strip(),
        str(payload.get("base") or "").strip(),
    )
    return Job(f"Travail {ref} · {project}", create_ticket_annex_job, arguments, project=project)


def ticket_annex_action(payload):
    project = payload_project(payload)
    container = str(payload.get("container") or "")
    operation = str(payload.get("operation") or "")
    modules = str(payload.get("modules") or "").replace(" ", "")
    if operation not in {"start", "stop", "update", "delete"}:
        raise ValueError("Opération inconnue.")
    if operation == "update" and not MODULE_LIST_RE.match(modules):
        raise ValueError("Modules à mettre à jour : noms techniques séparés par des virgules.")
    titles = {"start": "Démarrer", "stop": "Arrêter", "update": "Mettre à jour", "delete": "Supprimer"}
    return Job(
        f"{titles[operation]} le travail {container}",
        ticket_annex_job,
        (project, container, operation, modules),
        project=project,
    )


def link_modules_action(payload):
    project = payload_project(payload)
    source = payload.get("source", "")
    if not source:
        raise ValueError("Dossier de modules manquant.")
    return Job(f"Lier modules dans {project}", link_modules_job, (project, source), project=project)


JOB_ACTIONS = {
    "container_command": container_command_action,
    "repository_modules": repository_modules_action,
    "module_sources": module_sources_action,
    "restore_module_source": restore_module_source_action,
    "switch_repository_branch": switch_repository_branch_action,
    "start_project": project_job("Démarrer {project}", start_project_job),
    "create_ticket_annex": create_ticket_annex_action,
    "ticket_annex": ticket_annex_action,
    "stop_project": project_job("Arrêter {project}", stop_project_job),
    "set_offline": lambda payload: Job(
        f"Passer {payload_project(payload)} hors ligne",
        set_offline_job,
        (payload_project(payload),),
        resources={"mobile"},
    ),
    "set_online": lambda payload: Job(
        f"Repasser {payload_project(payload)} en ligne",
        set_online_job,
        (payload_project(payload),),
        resources={"mobile"},
    ),
    "update_project": project_job("MAJ projet {project}", update_project_job),
    "set_pip_requirements": lambda payload: Job(
        f"Paquets Python de {payload_project(payload)}",
        set_pip_requirements_job,
        (payload_project(payload), str(payload.get("pip_requirements") or "")),
        project=payload_project(payload),
    ),
    "set_python_version": lambda payload: Job(
        f"Version de Python de {payload_project(payload)}",
        set_python_version_job,
        (payload_project(payload), str(payload.get("python_version") or "")),
        project=payload_project(payload),
    ),
    "update_all": lambda _payload: Job("MAJ tous les projets", update_all_projects_job, resources={"*"}),
    "update_all_modules": update_all_modules_action,
    "update_imported_modules": database_modules_job(
        "Installer ou mettre à jour les modules importés sur {db}", update_imported_modules_job
    ),
    "update_local_modules": update_local_modules_action,
    "ignore_missing_modules_locally": database_modules_job(
        "Exclure localement {modules} sur {db}", cancel_missing_module_operations_job
    ),
    "restore_module_update_exclusions": database_modules_job(
        "Réactiver les mises à jour de {modules} sur {db}", restore_module_update_exclusions_job
    ),
    "create_project": create_project_action,
    "migrate_project": migrate_project_action,
    "cleanup_staging": lambda _payload: Job("Nettoyer les créations interrompues", cleanup_staging_job),
    "install_traefik": lambda _payload: Job("Installer Traefik", install_traefik_job, resources={"traefik"}),
    "install_git": lambda _payload: Job("Installer Git pour Windows", install_git_job, resources={"git"}),
    "scan_disk_usage": lambda _payload: Job("Analyser l'espace disque", scan_disk_usage_job, resources={"disk"}),
    "purge_deleted_projects": lambda payload: Job(
        "Vider la corbeille des projets",
        purge_deleted_projects_job,
        (validated_name_list(payload.get("names")),),
        resources={"disk"},
    ),
    "restore_deleted_project": lambda payload: Job(
        "Restaurer un projet supprimé", restore_deleted_project_job, (str(payload.get("name", "")),), resources={"disk"}
    ),
    "uninstall": uninstall_action,
    "purge_manager_folder": lambda payload: Job(
        "Vider un dossier du gestionnaire",
        purge_manager_folder_job,
        (str(payload.get("folder", "")),),
        resources={"disk"},
    ),
    "remove_docker_images": lambda payload: Job(
        "Supprimer des images Docker inutilisées",
        remove_docker_images_job,
        (validated_name_list(payload.get("images")),),
        resources={"disk"},
    ),
    "prune_docker_build_cache": lambda _payload: Job(
        "Vider le cache de construction Docker", prune_docker_build_cache_job, resources={"disk"}
    ),
    "apply_docker_resources": lambda _payload: Job(
        "Donner plus de ressources à Docker Desktop",
        apply_docker_resources_job,
        # Redémarrer Docker arrête tous les projets, Traefik, Mailpit et l'IoT Box.
        resources={"*", "traefik", "mailpit", "iotbox", "disk"},
    ),
    "start_mailpit": lambda _payload: Job("Démarrer Mailpit", start_mailpit_job, resources={"mailpit"}),
    "stop_mailpit": lambda _payload: Job("Arrêter Mailpit", stop_mailpit_job, resources={"mailpit"}),
    "start_mobile_access": lambda payload: Job(
        f"Ouvrir {payload_project(payload)} sur mobile",
        start_mobile_access_job,
        (payload_project(payload),),
        resources={"mobile"},
    ),
    "stop_mobile_access": lambda _payload: Job("Fermer l'accès mobile", stop_mobile_access_job, resources={"mobile"}),
    "start_offline_test": lambda payload: Job(
        f"Ouvrir l'adresse de test de {payload_project(payload)}",
        start_offline_test_job,
        (payload_project(payload),),
        resources={"mobile"},
    ),
    "stop_offline_test": lambda _payload: Job("Fermer l'adresse de test", stop_offline_test_job, resources={"mobile"}),
    "start_iotbox": lambda payload: Job(
        "Démarrer l'IoT Box", start_iotbox_job, (str(payload.get("project", "")),), resources={"iotbox"}
    ),
    "stop_iotbox": lambda _payload: Job("Arrêter l'IoT Box", stop_iotbox_job, resources={"iotbox"}),
    "link_iotbox": link_iotbox_action,
    "create_database": create_database_action,
    "restore_remote_backup": restore_remote_backup_action,
    "drop_database": drop_database_action,
    "drop_retention_database": drop_retention_database_action,
    "duplicate_database": duplicate_database_action,
    "neutralize_database": database_job("Neutraliser {db}", neutralize_database_job),
    "reset_module_translations": database_modules_job(
        "Réinitialiser les traductions de {modules} sur {db}", reset_module_translations_job
    ),
    "reset_all_translations": reset_all_translations_action,
    "regenerate_assets": database_job("Régénérer les assets de {db}", regenerate_assets_job),
    "reset_admin_password": reset_admin_password_action,
    "create_test_user": create_test_user_action,
    "fix_expired_database": database_job("Corriger l'expiration de {db}", fix_expired_database_job),
    "delete_project": delete_project_action,
    "delete_module_code": delete_module_code_action,
    "install_module": module_command_action("--install-module", "Installer"),
    "update_module": module_command_action("--update-module", "Mettre à jour"),
    "uninstall_module": module_command_action("--uninstall-module", "Désinstaller"),
    "install_socle": install_socle_action,
    "repair_enterprise_links": project_job("Vérifier les liens Enterprise de {project}", repair_enterprise_links_job),
    "convert_wsl_addon_links": project_job("Convertir les liens WSL de {project}", convert_wsl_addon_links_job),
    "link_modules": link_modules_action,
}


def api_route(method, template, view, on_error=None):
    return Route(method, template, view, on_error or (read_route_errors if method == "GET" else write_route_errors))


def app_update_view(request):
    """`?refresh=1` : vérification demandée par l'utilisateur, sans attendre le cache de six heures."""
    return app_update_payload(force=truthy(request.query_value("refresh")))


def payload_view(build):
    """Vue de lecture qui ne dépend d'aucun paramètre."""
    return lambda _request: build()


ROUTER = Router(
    (
        api_route("GET", "/", serve_fallback_page),
        api_route("GET", "/favicon.ico", serve_favicon),
        api_route("GET", "/api/version", payload_view(api_version_payload)),
        api_route("GET", "/api/app-update", app_update_view),
        api_route("GET", "/api/app-update/notes", payload_view(app_update_notes_payload)),
        api_route("GET", "/api/disk-usage", payload_view(disk_usage_payload)),
        api_route("GET", "/api/performance", payload_view(performance_payload)),
        api_route("GET", "/api/capabilities", payload_view(api_capabilities_payload)),
        api_route("GET", "/api/health", health_payload),
        api_route("GET", "/api/bootstrap", payload_view(bootstrap_snapshot)),
        api_route("GET", "/api/overview", payload_view(overview)),
        api_route("GET", "/api/settings", payload_view(lambda: {"settings": settings_snapshot()})),
        api_route("GET", "/api/remote-backups", remote_backups_view),
        api_route("GET", "/api/errors", payload_view(manager_errors_snapshot)),
        api_route("GET", "/api/jobs", jobs_payload),
        api_route("GET", "/api/stream", serve_event_stream),
        api_route("GET", "/api/system/status", payload_view(system_status_snapshot)),
        api_route("GET", "/api/system/project-creation-prerequisites", payload_view(project_creation_prerequisites)),
        api_route("GET", "/api/system/migration", payload_view(migration_snapshot)),
        api_route("GET", "/api/system/resources", payload_view(project_resources_payload)),
        api_route("GET", "/api/system/ssh-keys", payload_view(ssh_public_keys_snapshot)),
        api_route("GET", "/api/projects/{project}/modules", project_modules_payload),
        api_route("GET", "/api/projects/{project}/addon-links", project_addon_links_payload),
        api_route("GET", "/api/projects/{project}/languages", project_languages_payload),
        api_route("GET", "/api/projects/{project}/dependencies", project_dependencies_payload),
        api_route("GET", "/api/projects/{project}/socle", project_socle_payload),
        api_route("GET", "/api/projects/{project}/socle/plan", project_socle_plan_payload),
        api_route("GET", "/api/projects/{project}/databases", project_databases_payload),
        api_route("GET", "/api/projects/{project}/database-versions", project_database_versions_payload),
        api_route("GET", "/api/projects/{project}/logs", project_logs_payload),
        api_route("GET", "/api/projects/{project}/logs/stream", serve_project_log_stream),
        api_route("GET", "/api/projects/{project}/diagnostics", project_diagnostics_payload),
        api_route("GET", "/api/projects/{project}/odoo-server", project_odoo_server_payload),
        api_route("POST", "/api/jobs", create_job_view),
        api_route("POST", "/api/jobs/{job}/cancel", cancel_job_view, cancel_route_errors),
        api_route("POST", "/api/settings", update_settings),
        api_route("POST", "/api/remote-backups", list_remote_backups_view),
        api_route("POST", "/api/errors/report", report_interface_error),
        api_route("POST", "/api/system/shutdown", shutdown_service),
        api_route("POST", "/api/system/docker/start", start_docker_engine),
        api_route("POST", "/api/system/ssh-key/generate", generate_ssh_key_view),
        api_route("POST", "/api/projects/{project}/postgresql/open", open_postgresql_console_view),
        api_route("POST", "/api/projects/{project}/database-restore", restore_database_upload),
        api_route("POST", "/api/projects/{project}/database-retention", extend_database_retention_view),
        api_route("POST", "/api/projects/{project}/repository/inspect", inspect_repository_view),
        api_route("POST", "/api/projects/{project}/repository/branches", repository_branches_view),
        api_route("POST", "/api/projects/{project}/ticket-branches", ticket_branches_view),
        api_route("POST", "/api/projects/{project}/repository/updates", repository_updates_view),
        api_route("POST", "/api/projects/{project}/repository/databases", repository_databases_view),
        api_route("POST", "/api/projects/{project}/module-zip/inspect", inspect_module_zip_view),
        api_route("POST", "/api/projects/{project}/module-zip", import_module_zip_view),
        api_route("DELETE", "/api/errors", clear_errors_view),
        api_route("DELETE", "/api/remote-backups", forget_remote_backups_view),
        api_route("DELETE", "/api/jobs", clear_jobs_view),
        api_route("DELETE", "/api/projects/{project}/jobs", clear_project_jobs_view),
        api_route("DELETE", "/api/jobs/{job}", delete_job_view),
    )
)


class ManagerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64
    allow_reuse_address = True

    def __init__(self, *args, **kwargs):
        self._connection_slots = threading.BoundedSemaphore(64)
        super().__init__(*args, **kwargs)

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(30)
        return request, address

    def process_request(self, request, client_address):
        if not self._connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()


def address_is_already_in_use(error):
    return error.errno in {errno.EADDRINUSE, 48, 98, 10048}


def stop_when_parent_exits(server):
    """Application disparue sans arrêter son backend (plantage, arrêt forcé) : il s'arrête seul.

    `serve_forever` rend alors la main, et `main` arrête Docker et les projets comme à un
    arrêt demandé par l'application.
    """

    def stop(reason):
        print(f"{reason} Arrêt du backend.", flush=True)
        server.shutdown()

    return watch_parent(stop)


def main():
    if not API_TOKEN or not API_TOKEN.strip():
        raise SystemExit("Jeton API absent : définis ODOO_MANAGER_API_TOKEN ou utilise le lanceur de l'application.")
    url = f"http://{HOST}:{PORT}/"
    try:
        server = ManagerHTTPServer((HOST, PORT), Handler)
    except OSError as exc:
        if address_is_already_in_use(exc):
            print(f"Interface deja lancee ou port occupe: {url}")
            print("Utilise ./odoo_next_gui.sh --stop puis ./odoo_next_gui.sh --background pour recharger.")
            return
        raise
    stop_when_parent_exits(server)
    print(f"Interface Odoo locale: {url}")
    print(f"Workspace: {WORKSPACE}")
    load_job_history(SETTINGS_STORE.path.with_name("jobs.json"))
    # Avant tout clone : GitLab devient un hôte connu, un faux serveur est refusé.
    ensure_pinned_host_keys()
    ensure_event_watch_thread_started()
    threading.Thread(target=database_retention_loop, daemon=True).start()
    threading.Thread(target=auto_stop_loop, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("")
    finally:
        DOCKER_EVENTS.stop()
        terminate_active_subprocesses()
        terminate_project_processes()
        server.server_close()


if __name__ == "__main__":
    main()
