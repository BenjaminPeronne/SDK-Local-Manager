import json
import os
import platform
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .platform import wsl_path_context

CONFIG_VERSION = 1
INTERFACE_ICONS = {"manager", "local"}
INTERFACE_LAYOUTS = {"classic", "refined"}
# Durées proposées pour l'arrêt automatique des projets, en heures.
AUTO_STOP_HOURS = (4, 8, 12)
DEFAULT_API_PORT = 18765
WINDOWS_DRIVE_PATH = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")


def normalize_workspace_path(value):
    context = wsl_path_context(value)
    if context:
        return context.windows_path
    return str(Path(value).expanduser().resolve())


def normalize_legacy_workspace(value, system_name=None):
    """Ancien dossier de projets Windows, tel que le backend le lit.

    Le sélecteur de dossier renvoie un chemin Windows (`D:\\Projets`) ; le backend de
    l'environnement Linux le lit par le montage `/mnt/d/Projets`. Le backend Windows de
    secours, lui, garde le chemin tel quel.
    """
    value = str(value or "").strip()
    match = WINDOWS_DRIVE_PATH.match(value)
    if not match or (system_name or platform.system()) == "Windows":
        return value
    drive, rest = match.groups()
    rest = (rest or "").replace("\\", "/").strip("/")
    return f"/mnt/{drive.lower()}/{rest}" if rest else f"/mnt/{drive.lower()}"


def expand_home_reference(value, home=None):
    value = str(value or "").strip()
    if not value:
        return ""
    normalized = value.replace("\\", "/")
    for marker in ("$HOME", "${HOME}"):
        if normalized == marker:
            return str(Path(home or Path.home()))
        if normalized.startswith(marker + "/"):
            return str(Path(home or Path.home()) / normalized[len(marker) + 1 :])
    return str(Path(value).expanduser())


# Adresse exacte d'une page web, telle que le navigateur l'envoie : schéma, hôte, port éventuel.
BROWSER_ORIGIN_PATTERN = re.compile(r"^https?://[^/\s?#@*]+$")


def normalize_browser_origin(value):
    """« HTTP://Rika.localhost/ » → « http://rika.localhost » ; chaîne vide si ce n'est pas une adresse exacte.

    Pas de joker : les projets Odoo tournent eux aussi sous *.localhost.
    """
    origin = str(value or "").strip().rstrip("/").lower()
    return origin if BROWSER_ORIGIN_PATTERN.match(origin) else ""


def normalize_allowed_origins(value):
    origins = []
    for item in value if isinstance(value, (list, tuple)) else ():
        origin = normalize_browser_origin(item)
        if origin and origin not in origins:
            origins.append(origin)
    return tuple(origins)


def default_config_dir(system_name=None, environ=None, home=None):
    system_name = system_name or platform.system()
    environ = environ or os.environ
    home = Path(home or Path.home())

    override = environ.get("ODOO_MANAGER_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if system_name == "Windows":
        base = environ.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / "Odoo Manager"
    if system_name == "Darwin":
        return home / "Library" / "Application Support" / "Odoo Manager"
    base = environ.get("XDG_CONFIG_HOME") or str(home / ".config")
    return Path(base) / "odoo-manager"


@dataclass(frozen=True)
class ManagerSettings:
    version: int = CONFIG_VERSION
    workspace: str = ""
    execution_mode: str = "native"
    wsl_distribution: str = ""
    docker_executable: str = "docker"
    brainkeys_executable: str = "brainkeys"
    traefik_directory: str = ""
    # Autres adresses d'où l'interface ouverte dans un navigateur peut lancer des actions,
    # par exemple une route Traefik vers l'interface (http://rika.localhost).
    allowed_origins: tuple = ()
    terminal: str = "auto"
    docker_poll_interval: int = 10
    api_port: int = DEFAULT_API_PORT
    sticky_header: bool = False
    interface_icon: str = "manager"
    # « refined » : onglets dans l'en-tête et panneau arrondi ; « classic » : onglets sous l'en-tête.
    interface_layout: str = "refined"
    fast_project_creation: bool = False
    # Petites décorations pendant les fêtes (Pâques, Halloween, Noël, Nouvel An) : activées tant qu'on ne les coupe pas.
    seasonal_decorations: bool = True
    # Réglages PostgreSQL de chaque projet calculés d'après la mémoire et les processeurs de Docker
    # (odoo_manager_core/performance.py). Désactivé, le gestionnaire retire ceux qu'il avait posés.
    tune_postgres: bool = True
    # Projets allumés depuis plus de auto_stop_hours heures arrêtés d'eux-mêmes : ils ne restent pas à chauffer la machine.
    auto_stop_projects: bool = True
    auto_stop_hours: int = 8
    onboarding_completed: bool = False
    # Ancien dossier de projets Windows, vu depuis la distribution (/mnt/c/...).
    # Renseigné au passage sous WSL : il sert à proposer la migration des projets.
    legacy_workspace: str = ""
    # Bandeau de migration masqué pour de bon. Les projets restent migrables depuis les
    # réglages : seule leur disparition du poste retire la proposition d'elle-même.
    migration_banner_dismissed: bool = False
    # Proposition de passer à l'interface affinée, faite une fois aux utilisateurs de
    # l'interface classique : fermée ou acceptée, elle ne revient plus.
    beta_interface_banner_dismissed: bool = False
    # Identifiant sudokeys.com utilisé pour récupérer les sauvegardes des clients (le mot de passe
    # n'est jamais enregistré).
    sudokeys_login: str = ""

    @classmethod
    def from_dict(cls, payload, default_workspace):
        payload = payload if isinstance(payload, dict) else {}
        mode = str(payload.get("execution_mode", "native")).strip().lower()
        if mode not in {"native", "wsl"}:
            mode = "native"
        wsl_distribution = str(payload.get("wsl_distribution", "")).strip()
        try:
            poll_interval = int(payload.get("docker_poll_interval", 10))
        except (TypeError, ValueError):
            poll_interval = 10
        poll_interval = min(60, max(3, poll_interval))
        try:
            api_port = int(payload.get("api_port", DEFAULT_API_PORT))
        except (TypeError, ValueError):
            api_port = DEFAULT_API_PORT
        if not 1024 <= api_port <= 65535:
            api_port = DEFAULT_API_PORT
        interface_icon = str(payload.get("interface_icon", "manager")).strip().lower()
        if interface_icon not in INTERFACE_ICONS:
            interface_icon = "manager"
        try:
            auto_stop_hours = int(payload.get("auto_stop_hours", 8))
        except (TypeError, ValueError):
            auto_stop_hours = 8
        if auto_stop_hours not in AUTO_STOP_HOURS:
            auto_stop_hours = 8
        interface_layout = str(payload.get("interface_layout", "refined")).strip().lower()
        if interface_layout not in INTERFACE_LAYOUTS:
            interface_layout = "refined"

        workspace = str(payload.get("workspace") or default_workspace).strip()
        return cls(
            version=CONFIG_VERSION,
            workspace=normalize_workspace_path(workspace),
            execution_mode=mode,
            wsl_distribution=wsl_distribution,
            docker_executable=str(payload.get("docker_executable", "docker")).strip() or "docker",
            brainkeys_executable=str(payload.get("brainkeys_executable", "brainkeys")).strip() or "brainkeys",
            traefik_directory=expand_home_reference(payload.get("traefik_directory", "")),
            allowed_origins=normalize_allowed_origins(payload.get("allowed_origins")),
            terminal=str(payload.get("terminal", "auto")).strip() or "auto",
            docker_poll_interval=poll_interval,
            api_port=api_port,
            sticky_header=bool(payload.get("sticky_header", False)),
            interface_icon=interface_icon,
            interface_layout=interface_layout,
            fast_project_creation=bool(payload.get("fast_project_creation", False)),
            seasonal_decorations=bool(payload.get("seasonal_decorations", True)),
            tune_postgres=bool(payload.get("tune_postgres", True)),
            auto_stop_projects=bool(payload.get("auto_stop_projects", True)),
            auto_stop_hours=auto_stop_hours,
            onboarding_completed=bool(payload.get("onboarding_completed", False)),
            legacy_workspace=normalize_legacy_workspace(payload.get("legacy_workspace", "")),
            migration_banner_dismissed=bool(payload.get("migration_banner_dismissed", False)),
            beta_interface_banner_dismissed=bool(payload.get("beta_interface_banner_dismissed", False)),
            sudokeys_login=str(payload.get("sudokeys_login") or "").strip(),
        )

    def to_dict(self):
        return asdict(self)


class SettingsStore:
    def __init__(self, default_workspace, config_file=None):
        self.default_workspace = str(Path(default_workspace).expanduser().resolve())
        configured_file = os.environ.get("ODOO_MANAGER_CONFIG", "").strip()
        self.path = Path(config_file or configured_file or default_config_dir() / "config.json").expanduser()

    @staticmethod
    def normalize_runtime_payload(payload):
        normalized = dict(payload if isinstance(payload, dict) else {})
        if platform.system() == "Windows":
            # Windows orchestration is automatic: host tools remain native and
            # WSL is invoked only by the operations that specifically need it.
            normalized["execution_mode"] = "native"
            # Let wsl.exe select the default distribution so a stale hidden
            # distribution name cannot block automatic fallbacks.
            normalized["wsl_distribution"] = ""
        return normalized

    def load(self):
        payload = {}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            payload = {}
        return ManagerSettings.from_dict(self.normalize_runtime_payload(payload), self.default_workspace)

    def save(self, settings):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(settings.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.path)
        return settings

    def update(self, payload, create_workspace=False):
        current = self.load().to_dict()
        merged = {**current, **(payload if isinstance(payload, dict) else {})}
        settings = ManagerSettings.from_dict(self.normalize_runtime_payload(merged), self.default_workspace)
        workspace = Path(settings.workspace)
        if create_workspace:
            workspace.mkdir(parents=True, exist_ok=True)
        if not workspace.exists() or not workspace.is_dir():
            raise ValueError(f"Dossier workspace introuvable: {workspace}")
        # Seul un nouveau choix est vérifié : un disque débranché ne doit pas bloquer les autres réglages.
        previous = normalize_legacy_workspace(current.get("legacy_workspace", ""))
        if isinstance(payload, dict) and payload.get("legacy_workspace") and settings.legacy_workspace != previous:
            self.validate_legacy_workspace(payload["legacy_workspace"], settings.legacy_workspace)
        return self.save(settings)

    @staticmethod
    def validate_legacy_workspace(chosen, resolved):
        """Refuse un dossier d'anciens projets illisible, avec la raison la plus probable."""
        if str(chosen).replace("/", "\\").lower().startswith(("\\\\wsl.localhost\\", "\\\\wsl$\\")):
            raise ValueError(
                "Ce dossier est déjà dans l’environnement Linux : choisis le dossier du disque Windows "
                "où l’ancienne version rangeait les projets."
            )
        if not Path(resolved).is_dir():
            raise ValueError(f"Dossier des anciens projets introuvable : {chosen}")
