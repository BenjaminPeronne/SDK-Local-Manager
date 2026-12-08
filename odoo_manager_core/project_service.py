import http.client
import os
import platform
import queue
import re
import shlex
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import uuid
from dataclasses import replace
from pathlib import Path

from . import data_conflicts, database_restore, job_progress, jobs, performance
from .command_output import (
    missing_python_import,
    missing_view_field,
    partially_initialized_import,
    python_package_for_import,
    python_version_requirement,
)
from .manifests import read_manifest_dict
from .platform import (
    command_uses_wsl,
    executable_search_path,
    find_wsl_executable_distribution,
    hidden_process_kwargs,
    host_executable_available,
    resolve_host_executable,
    workspace_execution_path,
    workspace_wsl_context,
    wsl_command_prefix,
    wsl_command_with_cwd,
)
from .system import docker_command
from .traefik import (
    SUBSTITUTE_PORT_COMMENT,
    TRAEFIK_CONFIG_FILENAMES,
    TRAEFIK_DEFAULT_HTTP_PORT,
    TraefikInstance,
    compose_service_block,
    compose_service_container_name,
    compose_service_ports,
    detect_traefik_instances,
    entrypoints_from_config,
    recorded_substitute_ports,
    replace_compose_service_ports,
    same_directory,
    select_traefik_instance,
    substitute_key,
    substitute_port_candidates,
    url_with_port,
)

COMPOSE_FILENAMES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")
# `docker ps` : nom et image du conteneur, puis le dossier compose qui l'a lancé.
CONTAINER_FOLDER_FORMAT = '{{.Names}} {{.Image}}\t{{.Label "com.docker.compose.project.working_dir"}}'


def project_folders_from_containers(output, workspace):
    """Dossiers, hors `workspace`, qui contiennent des projets Odoo déjà lancés par Docker.

    `output` suit CONTAINER_FOLDER_FORMAT. Seuls les dossiers encore présents, avec leur
    fichier compose, sont gardés : ce sont ceux que le gestionnaire saurait ouvrir.
    """
    workspace = Path(workspace)
    folders = set()
    for line in (output or "").splitlines():
        identity, _tab, working_dir = line.partition("\t")
        working_dir = working_dir.strip()
        if "odoo" not in identity.lower() or not working_dir:
            continue
        project = Path(working_dir)
        try:
            if project.parent == workspace or not any((project / name).is_file() for name in COMPOSE_FILENAMES):
                continue
        except OSError:
            continue
        folders.add(str(project.parent))
    return sorted(folders)


# Première page Odoo servie dans le conteneur : 2xx/3xx/4xx = serveur prêt, 5xx ou exception = pas encore.
ODOO_HTTP_READY_SCRIPT = """import http.client, sys
connection = http.client.HTTPConnection("127.0.0.1", 8069, timeout=float(sys.argv[1]))
try:
    connection.request("GET", "/web/login", headers={"User-Agent": "Odoo-Manager/readiness"})
    status = connection.getresponse().status
except Exception as exc:
    print("sans réponse : " + type(exc).__name__)
    sys.exit(2)
print("HTTP %s" % status)
sys.exit(0 if status < 500 and status != 404 else 1)
"""
POSTGRES_HEALTHCHECK_START_PERIOD = "120s"


def add_postgres_healthcheck_start_period(content):
    """Ajoute un start_period aux healthchecks pg_isready qui n'en ont pas.

    Sans lui, un PostgreSQL lent à démarrer (récupération après arrêt brutal, fichiers
    sur NTFS) est « unhealthy » après interval × retries (15 s dans le modèle) et Compose
    abandonne le démarrage d'Odoo : « dependency failed to start ».
    """
    lines = content.splitlines(keepends=True)
    result = []
    index = 0
    changed = False
    while index < len(lines):
        line = lines[index]
        result.append(line)
        if line.strip() != "healthcheck:":
            index += 1
            continue
        indent = len(line) - len(line.lstrip())
        block = []
        index += 1
        while index < len(lines):
            candidate = lines[index]
            if candidate.strip() and len(candidate) - len(candidate.lstrip()) <= indent:
                break
            block.append(candidate)
            index += 1
        keys = [item for item in block if item.strip() and not item.lstrip().startswith("#")]
        if (
            keys
            and any("pg_isready" in item for item in keys)
            and not any(item.lstrip().startswith("start_period:") for item in keys)
        ):
            child_indent = min(len(item) - len(item.lstrip()) for item in keys)
            last = max(
                position for position, item in enumerate(block) if item.strip() and not item.lstrip().startswith("#")
            )
            newline = "\r\n" if block[last].endswith("\r\n") else "\n"
            if not block[last].endswith(("\n", "\r")):
                block[last] += newline
            block.insert(last + 1, " " * child_indent + f"start_period: {POSTGRES_HEALTHCHECK_START_PERIOD}{newline}")
            changed = True
        result.extend(block)
    return "".join(result), changed


# Image officielle `postgres:<majeure>` des projets créés avant que le modèle ne passe à pgvector.
# L'image pgvector de même majeure est construite sur elle : le dossier de données reste lisible.
OFFICIAL_POSTGRES_IMAGE_RE = re.compile(
    r"^(?P<prefix>(?P<indent>[ \t]*)image:[ \t]*[\"']?)postgres:(?P<major>1[3-8])"
    r"(?P<suffix>[\"']?[ \t]*(?:#[^\r\n]*)?\r?)$",
    re.MULTILINE,
)
COMPOSE_KEY_RE = re.compile(r"^(?P<indent>[ \t]*)(?P<key>[\w.-]+):[ \t]*(?:#.*)?$")


def use_pgvector_postgres_image(content):
    """Passe l'unique image `postgres:<majeure>` du compose sur `pgvector/pgvector:pg<majeure>`.

    Retourne (contenu, image, service) ; image et service vides si le compose n'a pas exactement
    une image officielle sous cette forme (variante alpine ou version mineure : rien n'est touché).
    """
    matches = list(OFFICIAL_POSTGRES_IMAGE_RE.finditer(content))
    if len(matches) != 1:
        return content, "", ""
    match = matches[0]
    # Le service est la première clé moins indentée que `image:` en remontant le fichier.
    service = ""
    for line in reversed(content[: match.start()].splitlines()):
        key = COMPOSE_KEY_RE.match(line)
        if key and len(key.group("indent")) < len(match.group("indent")):
            service = key.group("key")
            break
    if not service:
        return content, "", ""
    image = f"pgvector/pgvector:pg{match.group('major')}"
    updated = content[: match.start()] + match.group("prefix") + image + match.group("suffix") + content[match.end() :]
    return updated, image, service


def remove_odoo_container_command(content, container):
    """Retire le `command:` qui fait d'Odoo le processus principal du conteneur `container`.

    Le gestionnaire lance et arrête Odoo dans un conteneur que l'image garde en vie (`/bin/bash`).
    Lancé par `command:`, Odoo ne peut plus être arrêté (restauration neutralisée, commande module)
    sans arrêter tout le conteneur, où plus rien ne peut ensuite être lancé.
    Retourne (contenu, service) ; service vide si le service Odoo n'a pas un tel `command:`.
    """

    def indent(line):
        return len(line) - len(line.lstrip())

    lines = content.splitlines(keepends=True)
    for index, line in enumerate(lines):
        header = COMPOSE_KEY_RE.match(line)
        if not header or not header.group("indent"):
            continue
        end = next(
            (
                position
                for position in range(index + 1, len(lines))
                if lines[position].strip()
                and not lines[position].lstrip().startswith("#")
                and indent(lines[position]) <= indent(line)
            ),
            len(lines),
        )
        block = range(index + 1, end)
        container_name = re.compile(rf"\s*container_name:\s*[\"']?{re.escape(container)}[\"']?\s*(#.*)?$")
        if header.group("key") != container and not any(container_name.match(lines[i]) for i in block):
            continue
        properties = [i for i in block if lines[i].strip() and not lines[i].lstrip().startswith("#")]
        level = indent(lines[properties[0]]) if properties else 0
        for start in properties:
            if indent(lines[start]) != level or not re.match(r"\s*command:(\s|$)", lines[start]):
                continue
            stop = start + 1
            while (
                stop < end
                and lines[stop].strip()
                and (indent(lines[stop]) > level or lines[stop].lstrip().startswith("-"))
            ):
                stop += 1
            text = " ".join(
                re.sub(r"(^|\s)#.*", "", re.sub(r"^\s*-\s+", "", item))
                for item in [lines[start].split("command:", 1)[1], *lines[start + 1 : stop]]
            )
            words = " ".join("".join(parts) for parts in re.findall(r"\"([^\"]*)\"|'([^']*)'|([^\s,\[\]\"']+)", text))
            if not re.match(ODOO_SERVER_PROCESS_PATTERN, words) or re.search(ODOO_NON_SERVER_PROCESS_PATTERN, words):
                return content, ""
            return "".join(lines[:start] + lines[stop:]), header.group("key")
        return content, ""
    return content, ""


ODOO_HTTP_PORT = 8069
ODOO_GEVENT_PORT = 8072
ODOO_CONF_PORT_RE = re.compile(
    r"^[ \t]*(workers|http_port|xmlrpc_port|gevent_port|longpolling_port)[ \t]*=[ \t]*(\d+)[ \t]*(?:[#;].*)?$",
    re.MULTILINE,
)
TRAEFIK_ROUTER_RULE_RE = re.compile(r"traefik\.http\.routers\.(?P<router>[\w.-]+)\.rule=(?P<rule>.*)$")


def odoo_websocket_port(conf_text):
    """Port où Odoo sert /websocket : le port gevent avec des workers, son port HTTP sans.

    Sans workers (mode multithread, réglage des projets locaux), Odoo n'ouvre pas le port
    gevent et répond lui-même au websocket sur son port HTTP.
    """
    values = {key: int(value) for key, value in ODOO_CONF_PORT_RE.findall(conf_text or "")}
    if values.get("workers", 0) > 0:
        return values.get("gevent_port") or values.get("longpolling_port") or ODOO_GEVENT_PORT
    return values.get("http_port") or values.get("xmlrpc_port") or ODOO_HTTP_PORT


def websocket_route(content):
    """Route Traefik de /websocket d'un compose : (service Traefik, port, ligne du port, service compose).

    None si le compose n'a pas de route /websocket ou pas de port pour son service.
    """
    lines = content.splitlines()
    routers = sorted(
        {
            match.group("router")
            for line in lines
            if (match := TRAEFIK_ROUTER_RULE_RE.search(line)) and "/websocket" in match.group("rule")
        }
    )
    if not routers:
        return None
    router = routers[0]
    service = router
    service_re = re.compile(
        rf"traefik\.http\.routers\.{re.escape(router)}\.service=([\w.-]+?)(?:@\w+)?[\"']?\s*(?:#.*)?$"
    )
    for line in lines:
        match = service_re.search(line)
        if match:
            service = match.group(1)
    port_re = re.compile(rf"traefik\.http\.services\.{re.escape(service)}\.loadbalancer\.server\.port=(\d+)")
    index = next((position for position, line in enumerate(lines) if port_re.search(line)), None)
    if index is None:
        return None
    # Service compose qui porte l'étiquette : la clé la moins indentée au-dessus d'elle, hors `services:`.
    compose_service = ""
    threshold = len(lines[index]) - len(lines[index].lstrip())
    for line in reversed(lines[:index]):
        header = COMPOSE_KEY_RE.match(line)
        if not header or len(header.group("indent")) >= threshold:
            continue
        threshold = len(header.group("indent"))
        if threshold == 0:
            break
        compose_service = header.group("key")
    return service, int(port_re.search(lines[index]).group(1)), index, compose_service


def set_websocket_route_port(content, port):
    """Compose dont la route /websocket vise `port` ; inchangé sans route."""
    route = websocket_route(content)
    if route is None:
        return content
    service, _current, index, _compose_service = route
    lines = content.splitlines(keepends=True)
    lines[index] = re.sub(
        rf"(traefik\.http\.services\.{re.escape(service)}\.loadbalancer\.server\.port=)\d+",
        rf"\g<1>{port}",
        lines[index],
    )
    return "".join(lines)


HTTP_FAILURE_LABELS = {
    "refused": "connexion refusée sur le port {port}",
    "reset": "connexion coupée sur le port {port}",
    "timeout": "délai dépassé",
    "error": "connexion interrompue",
}
ODOO_STARTUP_LOG = "/home/odoo/srv/data/odoo-manager-startup.log"
ODOO_STARTUP_STATUS = "/home/odoo/srv/data/odoo-manager-startup.status"
ODOO_LOG_FILE = "/home/odoo/srv/data/odoo.log"
PENDING_MODULE_STATES_SQL = "('to install','to upgrade','to remove')"
DATABASE_EXPIRATION_DAYS = database_restore.DATABASE_EXPIRATION_DAYS
# Adresse qui refuse aussitôt la connexion : Odoo n'envoie plus rien à odoo.com (contrat, utilisateurs…).
PUBLISHER_WARRANTY_OFF = "publisher_warranty_url = http://127.0.0.1:9/"
ODOO_STATE_MARKER = "odoo-manager-state:"
# Odoo 15 découpe les DSN aux espaces. Utiliser le parseur libpq comme Odoo 16,
# et garder le lanceur dans argv[0] pour les redémarrages et le processus gevent.
ODOO_BIN = "/home/odoo/srv/server/odoo/odoo-bin"
ODOO_DSN_LAUNCHER = f"""import os
import sys

os.environ["TZ"] = "UTC"
__file__ = {ODOO_BIN!r}
sys.path[0] = os.path.dirname(__file__)

from odoo import sql_db
from psycopg2.extensions import parse_dsn

sql_db.ConnectionPool._dsn_to_dict = staticmethod(parse_dsn)
with open(__file__, "rb") as entrypoint:
    exec(compile(entrypoint.read(), __file__, "exec"))
"""
# Le script `odoo` de l'image peut échouer là où l'interpréteur du venv lance odoo-bin directement.
ODOO_CLI_FUNCTION = (
    f"odoo_cli() ( if [ -x /home/_venv/bin/python ] && [ -f {ODOO_BIN} ]; then "
    f"if grep -Fq 'def _dsn_to_dict(' {Path(ODOO_BIN).parent}/odoo/sql_db.py 2>/dev/null; then "
    "dir=/tmp/odoo-manager; "
    'mkdir -m 700 -p "$dir" && [ ! -L "$dir" ] && [ -O "$dir" ] && '
    'tmp=$(mktemp "$dir/launcher.XXXXXX") || return 1; '
    f'if ! printf "%s" {shlex.quote(ODOO_DSN_LAUNCHER)} > "$tmp" || ! mv -f "$tmp" "$dir/odoo-bin"; then '
    'rm -f "$tmp"; return 1; fi; '
    '/home/_venv/bin/python "$dir/odoo-bin" "$@"; '
    f'else /home/_venv/bin/python {ODOO_BIN} "$@"; fi; '
    'else odoo "$@"; fi ); '
)
# Serveur Odoo : odoo-bin ou le script `odoo` de l'image, lancé directement ou par python/bash.
# Un simple chemin finissant par /odoo, `odoo shell` ou une commande module (--stop-after-init)
# n'est pas un serveur : les confondre faisait croire Odoo démarré alors qu'il ne l'était pas.
ODOO_SERVER_PROCESS_PATTERN = r"^([^ ]*/)?((python[0-9.]*|(ba|da)?sh)( +-[^ ]+)* +)?([^ ]*/)?odoo(-bin)?( |$)"
ODOO_LEGACY_DSN_TRACE = re.compile(
    r'/odoo/sql_db\.py", line \d+, in _dsn_to_dict\n[^\n]*\n'
    r"ValueError: dictionary update sequence element #\d+ has length \d+; 2 is required"
)
ODOO_NON_SERVER_PROCESS_PATTERN = r"--stop-after-init|--no-http|odoo(-bin)? +shell( |$)"
ODOO_SERVER_STATE_SCRIPT = (
    "if command -v ps >/dev/null 2>&1; then processes=$(ps -eo args); "
    "else processes=$(for f in /proc/[0-9]*/cmdline; do tr '\\000' ' ' 2>/dev/null <\"$f\"; echo; done); fi; "
    f"if printf '%s\\n' \"$processes\" | grep -E '{ODOO_SERVER_PROCESS_PATTERN}' "
    f"| grep -Evq -- '{ODOO_NON_SERVER_PROCESS_PATTERN}'; then echo '{ODOO_STATE_MARKER}running'; "
    f'elif [ -f {ODOO_STARTUP_STATUS} ]; then echo "{ODOO_STATE_MARKER}exited:$(head -n 1 {ODOO_STARTUP_STATUS})"; '
    f"else echo '{ODOO_STATE_MARKER}absent'; fi"
)
# Sans processus ni code de sortie, le lanceur vient de démarrer ou a été tué : délai avant de conclure.
ODOO_PROCESS_GRACE_SECONDS = 10
# Commande du processus principal du conteneur : `/init.sh` de l'image, puis la commande qu'il lance.
CONTAINER_MAIN_PROCESS_SCRIPT = "tr '\\000' ' ' </proc/1/cmdline 2>/dev/null || true"
ODOO_DATA_DIR = "/home/odoo/srv/data"
# PostgreSQL 18 range ses données sous /var/lib/postgresql/18/docker : $PGDATA suit l'image.
POSTGRES_DATA_DIR = "${PGDATA:-/var/lib/postgresql/data}"
# Restes d'une restauration lancée par Odoo puis interrompue (relance du serveur, arrêt du conteneur) :
# la copie du ZIP (`tmpXXXX`) et le dossier où dump.sql a été décompressé (`tmpXXXX/dump.sql`),
# soit plusieurs dizaines de Go qu'Odoo n'efface jamais. Rien n'est touché pendant qu'un psql
# tourne, ni ce qu'un processus garde ouvert, ni ce qui a moins de 10 minutes.
ODOO_RESTORE_LEFTOVERS_SCRIPT = r"""
for f in /proc/[0-9]*/cmdline; do tr '\000' ' ' 2>/dev/null <"$f"; echo; done \
  | grep -Eq '^([^ ]*/)?(psql|pg_restore) ' && exit 0
find /tmp -maxdepth 1 -name 'tmp*' -mmin +10 2>/dev/null | while IFS= read -r entry; do
  if [ -d "$entry" ]; then
    [ -f "$entry/dump.sql" ] || continue
  elif [ -f "$entry" ]; then
    [ "$(head -c 2 "$entry" 2>/dev/null)" = "PK" ] || continue
  else
    continue
  fi
  for fd in /proc/[0-9]*/fd/*; do
    case "$(readlink "$fd" 2>/dev/null)" in "$entry"|"$entry"/*) continue 2;; esac
  done
  size=$(du -sk "$entry" 2>/dev/null | cut -f1)
  rm -rf -- "$entry" && echo "removed ${size:-0} $entry"
done
""".strip()
# Interpréteur d'Odoo : celui du venv de l'image, sinon python3. `$0` porte le script, `$@` ses arguments.
# Copie de init/requirements_pip.txt du projet, lue par pip dans le conteneur Odoo.
CONTAINER_PIP_REQUIREMENTS = "/tmp/odoo-manager-requirements_pip.txt"
# Paquets PyPI qu'aucun module Odoo n'utilise, ajoutés par erreur par d'anciennes versions du gestionnaire :
# « google » pour « No module named 'google' », « External » lu dans le message d'Odoo 18
# « dépendance externe non trouvée : External dependency fsspec… », « version » lu dans
# « External dependency version mismatch: authlib… ».
USELESS_PIP_PACKAGES = {
    "google": "le paquet « google » n'a rien à voir avec les outils Google",
    "external": "le paquet « External » a été ajouté par erreur, ce n'est pas une dépendance d'un module",
    "version": "le paquet « version » a été ajouté par erreur, ce n'est pas une dépendance d'un module",
}


def pip_requirement_name(line):
    """« Pandas_x>=2 ; python_version>'3.9' » → « pandas-x » ; « # … » → « # »."""
    return re.split(r"[\s<>=!~\[;@]", line.strip(), maxsplit=1)[0].lower().replace("_", "-")


ODOO_PYTHON_PREFIX = 'py=/home/_venv/bin/python; [ -x "$py" ] || py=python3; '
# Versions proposées : celles pour lesquelles Odoo fixe ses paquets (Ubuntu Jammy et Noble).
PYTHON_VERSIONS = ("3.10", "3.12")
PYTHON_OVERRIDE_MARKER = "# Géré par le gestionnaire Odoo : version de Python choisie dans les réglages du projet."
PYTHON_IMAGE_RE = re.compile(r"^\s*image:\s*[\"']?(\S*docker-odoo\S*?)[\"']?\s*$", re.MULTILINE)
PYTHON_OVERRIDE_IMAGE_RE = re.compile(r"^\s*image:\s*(\S+)-py(\d+\.\d+)\s*$", re.MULTILINE)
# Construit l'environnement d'Odoo pour le nouveau Python. Recopier les versions exactes de l'image
# (relevées sous Python 3.8) ne marche pas : cffi 1.17.1, pyyaml 5.4, gevent 21.8.0… n'existent pas
# ou ne se compilent plus en 3.10. Le script part donc du requirements.txt d'Odoo, qui fixe les
# versions par Python, et se replie paquet par paquet sur une version publiée pour ce Python.
PYTHON_INSTALL_SCRIPT = r"""import subprocess
import sys
from pip._vendor.packaging.markers import default_environment
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name
from pip._vendor.packaging.version import Version

# Usage : python install.py requirements-odoo.txt freeze.txt contraintes-build.txt
# Installe Odoo pour le Python qui exécute ce script : d'abord le requirements.txt d'Odoo, puis
# les paquets de l'image d'origine encore absents. Chaque paquet garde sa version si elle
# s'installe ; sinon la plus proche publiée toute prête pour ce Python, puis la plus récente.
odoo_file, freeze_file, build_constraints = sys.argv[1:4]
PIP = [sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", "--no-input"]
ENV = default_environment()


def requirements(path):
    found = []
    for line in open(path, encoding="utf-8"):
        text = line.split("#", 1)[0].strip()
        try:
            requirement = Requirement(text)
        except Exception:
            continue
        if not requirement.marker or requirement.marker.evaluate(ENV):
            requirement.marker = None
            found.append(requirement)
    return found


def installed():
    output = subprocess.run([sys.executable, "-m", "pip", "list", "--format=freeze"], capture_output=True, text=True)
    return {canonicalize_name(line.split("==")[0]): line.split("==")[-1] for line in output.stdout.split()}


def attempts(requirement):
    name, spec = requirement.name, str(requirement.specifier)
    yield [f"{name}{spec}"]
    # Vieux paquets source : setuptools récent n'a plus use_2to3 ni pkg_resources.
    yield ["--build-constraint", build_constraints, f"{name}{spec}"]
    pinned = [s.version for s in requirement.specifier if s.operator == "=="]
    if pinned:
        version = Version(pinned[0])
        yield ["--only-binary", ":all:", f"{name}>={version},<{version.major + 1}"]
    yield ["--only-binary", ":all:", name]


def install(requirement, extra_args=()):
    for args in attempts(requirement):
        result = subprocess.run(PIP + list(extra_args) + args, capture_output=True, text=True)
        if result.returncode == 0:
            return True
    print(result.stderr.strip().splitlines()[-1] if result.stderr.strip() else "", file=sys.stderr)
    return False


def report(requirement, versions):
    got = versions.get(canonicalize_name(requirement.name))
    wanted = [s.version for s in requirement.specifier if s.operator == "=="]
    if got and wanted and got != wanted[0]:
        print(f"{requirement.name} : version {got} au lieu de {wanted[0]} (indisponible pour ce Python).")


# Odoo importe pkg_resources (odoo/modules/module.py), retiré de setuptools 81.
subprocess.run(PIP + ["setuptools<81"], check=True)
failed = []
for requirement in requirements(odoo_file):
    if not install(requirement):
        failed.append(requirement.name)
    else:
        report(requirement, installed())
if failed:
    sys.exit("Paquets d'Odoo impossibles à installer pour ce Python : " + ", ".join(failed))

# Les versions déjà retenues pour Odoo ne bougent plus pendant l'ajout des paquets de l'image.
versions = installed()
with open("/tmp/odoo-constraints.txt", "w", encoding="utf-8") as constraints:
    constraints.writelines(f"{name}=={version}\n" for name, version in versions.items())
skipped = []
for requirement in requirements(freeze_file):
    if canonicalize_name(requirement.name) in versions:
        continue
    if install(requirement, ["-c", "/tmp/odoo-constraints.txt"]):
        report(requirement, installed())
    else:
        skipped.append(requirement.name)
if skipped:
    # Non bloquant : ces paquets ne viennent pas d'Odoo ; un module qui en a besoin le signalera au démarrage.
    print("Paquets de l'image non installés pour ce Python : " + ", ".join(skipped))
"""
# Pour les vieux paquets source (use_2to3, pkg_resources), retirés des setuptools récents.
PYTHON_BUILD_CONSTRAINTS = "setuptools<58\n"
# uv sert seulement à installer Python ; pip installe les paquets : uv refuse l'archive de PyPDF2 1.26.0.
# shortcut: uv « latest », à figer sur une version si une mise à jour d'uv casse la construction.
PYTHON_DOCKERFILE = """ARG BASE_IMAGE
FROM ${BASE_IMAGE}
ARG PYTHON_VERSION
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
COPY odoo-requirements.txt install.py build-constraints.txt /tmp/python-image/
RUN ${PYTHON_VENV_PATH}/bin/pip freeze --exclude-editable > /tmp/python-image/freeze.txt \\
 && UV_PYTHON_INSTALL_DIR=/opt/python uv python install ${PYTHON_VERSION} \\
 && rm -rf ${PYTHON_VENV_PATH} \\
 && UV_PYTHON_INSTALL_DIR=/opt/python uv venv --seed --python ${PYTHON_VERSION} ${PYTHON_VENV_PATH} \\
 && ${PYTHON_VENV_PATH}/bin/python /tmp/python-image/install.py /tmp/python-image/odoo-requirements.txt \\
    /tmp/python-image/freeze.txt /tmp/python-image/build-constraints.txt \\
 && chown -R root:venv ${PYTHON_VENV_PATH} && chmod -R +220 ${PYTHON_VENV_PATH} \\
 && rm -rf /tmp/python-image /tmp/odoo-constraints.txt /root/.cache
"""


def python_image_tag(base_image, version):
    """sudokeys/docker-odoo-local:15.0 → sdk-local-manager/docker-odoo-local:15.0-py3.10"""
    name, _, tag = base_image.rpartition(":")
    return f"sdk-local-manager/{name.rsplit('/', 1)[-1]}:{tag}-py{version}"


# Noms d'import (ou de distribution) introuvables pour l'interpréteur d'Odoo, un par ligne.
MISSING_PYTHON_MODULES_SCRIPT = """import importlib.util, sys
missing = []
for name in sys.argv[1:]:
    try:
        if importlib.util.find_spec(name) is not None:
            continue
    except (ImportError, ValueError):
        pass
    try:
        from importlib import metadata
        metadata.distribution(name)
        continue
    except Exception:
        pass
    missing.append(name)
print("\\n".join(missing))
"""
# Importe sys.argv[1] ; à l'échec, affiche l'erreur puis la version installée de la distribution sys.argv[2].
PYTHON_IMPORT_CHECK_SCRIPT = """import importlib, sys
try:
    importlib.import_module(sys.argv[1])
except Exception as exc:
    print("%s: %s" % (type(exc).__name__, exc))
    try:
        from importlib.metadata import version
    except ImportError:
        version = lambda name: __import__("pkg_resources").get_distribution(name).version
    try:
        print("VERSION=" + version(sys.argv[2]))
    except Exception:
        pass
    sys.exit(1)
"""
# Importe le module base d'Odoo. À l'échec : ERROR=…, puis PIN=paquet==version pour chaque paquet de la trace
# qu'Odoo fixe dans son requirements.txt à une autre version (la plus récente qu'il prévoit).
ODOO_BASE_CHECK_SCRIPT = """import os, re, sys, traceback
from importlib import metadata, util
try:
    import odoo.addons.base
    sys.exit(0)
except ModuleNotFoundError as exc:
    if (exc.name or "").split(".")[0] == "odoo" and not (exc.name or "").startswith("odoo.addons.base"):
        sys.exit(0)
    failed = exc
except Exception as exc:
    failed = exc
print("ERROR=%s: %s" % (type(failed).__name__, failed))
norm = lambda name: re.sub(r"[-_.]+", "-", name).lower()
owners = {}
for dist in metadata.distributions():
    tops = (dist.read_text("top_level.txt") or "").split()
    tops = tops or {str(path).split("/")[0] for path in dist.files or ()}
    for top in tops:
        owners.setdefault(top, dist.metadata["Name"])
paths = [frame.filename.replace(os.sep, "/") for frame in reversed(traceback.extract_tb(failed.__traceback__))]
tops = [path.split("-packages/")[1].split("/")[0] for path in paths if "-packages/" in path]
broken = [norm(owners[top]) for top in tops if top in owners]
spec = util.find_spec("odoo")
pins = {}
try:
    lines = open(os.path.join(os.path.dirname(os.path.dirname(spec.origin)), "requirements.txt")).read().splitlines()
except (OSError, AttributeError, TypeError):
    lines = []
key = lambda version: tuple(int(part) for part in re.findall(r"\\d+", version))
for line in lines:
    match = re.match(r"\\s*([A-Za-z0-9_.-]+)\\s*==\\s*([\\w.]+)", line)
    if match and key(match.group(2)) > key(pins.get(norm(match.group(1)), "")):
        pins[norm(match.group(1))] = match.group(2)
for name in dict.fromkeys(broken):
    try:
        installed = metadata.version(name)
    except Exception:
        installed = ""
    if name in pins and pins[name] != installed:
        print("PIN=%s==%s" % (name, pins[name]))
sys.exit(1)
"""
MAX_ODOO_PACKAGE_REPAIRS = 4
# Séries antérieures essayées quand la dernière version publiée s'installe sans se charger.
MAX_PYTHON_PACKAGE_DOWNGRADES = 4


def older_version_bound(version):
    """Borne qui écarte la série de `version` : 3.5.0 → "3", 0.8.1 → "0.8" ; "" s'il n'y a rien avant."""
    match = re.match(r"(\d+)(?:\.(\d+))?", version or "")
    if not match:
        return ""
    major, minor = int(match.group(1)), int(match.group(2) or 0)
    if major:
        return str(major)
    return f"0.{minor}" if minor else ""


# Réglages écrits par ALTER SYSTEM (postgresql.auto.conf, dans le dossier des données : ils
# survivent à la recréation du conteneur).
POSTGRES_AUTO_SETTINGS_SQL = (
    "SELECT name, setting FROM pg_file_settings WHERE sourcefile LIKE '%postgresql.auto.conf' AND error IS NULL;"
)
# `docker info` inventorie conteneurs et images : relu au plus toutes les 5 minutes.
DOCKER_RESOURCES_TTL_SECONDS = 300
DOCKER_RESOURCES_CACHE = {}
DOCKER_RESOURCES_LOCK = threading.Lock()
# Échec répété du chargement d'une base au démarrage : au-delà, attendre ne changera rien.
REGISTRY_FAILURES_BEFORE_ABORT = 3
MAX_AUTOMATIC_PYTHON_INSTALLS = 3
ACTIVE_PROCESSES = set()
ACTIVE_PROCESSES_LOCK = threading.Lock()
TRAEFIK_RUNTIME_HEADER = """# Généré par Odoo Manager à partir de {base}
# et réécrit à chaque démarrage de Traefik : seuls les ports diffèrent.
# Traefik les publierait sur toutes les interfaces : les instances Odoo locales et leur
# gestionnaire de bases (sauvegarde incluse) seraient joignables depuis le réseau. Ils sont
# limités à cette machine, et un port qu'un autre service occupe au démarrage est remplacé
# par un port libre (8080 pour 80, par exemple).
"""
# Surcharge `ports: !override` des versions précédentes, réservée à Compose 2.24.4 et suivants.
LEGACY_TRAEFIK_OVERRIDE = "traefik-loopback.compose.yml"
TRAEFIK_PORT_WAIT_SECONDS = 15
# Traefik tout juste démarré coupe les connexions une fraction de seconde (mesuré : 0,2 s sous Linux).
TRAEFIK_START_GRACE_SECONDS = 5
# Délai laissé au fournisseur Docker de Traefik pour publier une route avant de chercher une cause certaine.
TRAEFIK_ROUTE_DIAGNOSIS_SECONDS = 20


def traefik_runtime_compose(base_text, base_name, ports, replaced=None):
    """Copie du compose de Traefik dont seuls les ports changent ; None si sa liste est introuvable.

    Les ports sont publiés sur 127.0.0.1 sans changer leurs numéros, sauf ceux de `replaced`
    (port du compose remplacé, par port publié à sa place), notés en commentaire pour que le
    port de remplacement soit repris au démarrage suivant.
    """
    replaced = replaced or {}
    items = []
    seen = set()
    for port in ports:
        # Les publications toutes interfaces (IPv4 ou IPv6) deviennent une seule publication locale.
        host_ip = "127.0.0.1" if port.host_ip in {"", "0.0.0.0", "::", "[::]"} else port.host_ip
        entry = f"{host_ip}:{port.host_port}:{port.container_port}" + (
            "" if port.protocol == "tcp" else f"/{port.protocol}"
        )
        if entry not in seen:
            seen.add(entry)
            configured = replaced.get(port.host_port)
            comment = f"  {SUBSTITUTE_PORT_COMMENT.format(port=configured)}" if configured else ""
            items.append(f'"{entry}"{comment}')
    content = replace_compose_service_ports(base_text, "traefik", items)
    return TRAEFIK_RUNTIME_HEADER.format(base=base_name) + content if content else None


def host_port_in_use(port, timeout=0.5, host="127.0.0.1"):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def host_port_bindable(port):
    """Vrai si ce port de 127.0.0.1 peut être ouvert ; Windows réserve des plages entières à Hyper-V."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind(("127.0.0.1", int(port)))
        except OSError:
            return False
    return True


GIT_SSH_COMMAND = "ssh -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=accept-new"


def merge_wslenv(current, names):
    entries = [entry for entry in str(current or "").split(":") if entry]
    known = {entry.split("/", 1)[0] for entry in entries}
    entries.extend(name for name in names if name not in known)
    return ":".join(entries)


def terminate_active_processes(wait_seconds=0.5):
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


# Nom de module accepté par Odoo (MODULE_NAME_RE d'odoo/modules/module.py). Depuis Odoo 19, un seul dossier
# d'addons au nom refusé (« sudokeys-recette ») arrête toute installation ou mise à jour, sur toutes les bases.
ODOO_MODULE_NAME_RE = re.compile(r"^\w{1,256}$")
MODULE_MANIFEST_NAMES = ("__manifest__.py", "__openerp__.py")


def odoo_module_link_name(name, module_path=None):
    """Nom de lien accepté par Odoo, avec le nom déclaré par les ressources du module si disponible."""
    if ODOO_MODULE_NAME_RE.match(name):
        return name
    if module_path is not None:
        # Un dépôt peut avoir un nom avec tiret alors que son module garde un nom technique
        # différent. Les chemins des ressources statiques sont qualifiés par ce nom Odoo.
        assets = read_manifest_dict(module_path).get("assets")
        if isinstance(assets, dict):
            namespaces = set()
            for paths in assets.values():
                if not isinstance(paths, (list, tuple)):
                    continue
                for asset in paths:
                    if not isinstance(asset, str):
                        continue
                    namespace, separator, _relative = asset.partition("/static/")
                    if (
                        separator
                        and ODOO_MODULE_NAME_RE.fullmatch(namespace)
                        and (Path(module_path) / "static").is_dir()
                    ):
                        namespaces.add(namespace)
            if len(namespaces) == 1:
                return namespaces.pop()
    return re.sub(r"\W+", "_", name).strip("_")[:256] or "module"


# Dernière ligne d'un traceback Python : « ValueError: … », mais aussi « psycopg2.errors.InsufficientPrivilege: … »,
# dont la classe ne finit pas par Error. Les lignes de log Odoo (« odoo.service.server: … ») portent un préfixe
# horodaté et sont traitées avant, une exception dotée d'un nom de module commence la ligne.
# « manifest for img:tag not found » (tag absent) et « pull access denied for img » (dépôt absent).
MISSING_IMAGE_RE = re.compile(r"(?:manifest for|pull access denied for) ([^\s,]+?)(?: not found|,|$)")
PYTHON_EXCEPTION_LINE_RE = re.compile(r"\b[A-Za-z_][\w.]*(?:Error|Exception|Fault):\s*\S|^[A-Za-z_]\w*(?:\.\w+)+:\s*\S")
# Extension que l'image PostgreSQL n'embarque pas (l'image officielle `postgres` n'a pas pgvector).
POSTGRES_EXTENSION_UNAVAILABLE_RE = re.compile(
    r'extension "[\w-]+" is not available|could not open extension control file', re.IGNORECASE
)
# Marque pgvector « trusted » dans le conteneur PostgreSQL : le rôle d'Odoo, propriétaire de ses bases,
# peut alors créer l'extension lui-même, comme le fait le module ai à son installation depuis Odoo.
# Fichier de l'image, modifié dans la couche du conteneur : conservé aux redémarrages, perdu à la
# recréation, d'où une vérification à chaque démarrage. Codes : 0 déjà fait ou fait (« changed »
# affiché), 3 PostgreSQL < 13 (clé inconnue, l'extension deviendrait inutilisable), 4 pas de pgvector.
PGVECTOR_TRUST_SCRIPT = r"""
major=$(pg_config --version 2>/dev/null | sed -n 's/^PostgreSQL \([0-9][0-9]*\).*/\1/p')
[ -n "$major" ] && [ "$major" -ge 13 ] || exit 3
control="$(pg_config --sharedir)/extension/vector.control"
[ -f "$control" ] || exit 4
grep -Eq '^[[:space:]]*trusted[[:space:]]*=' "$control" && exit 0
printf '\ntrusted = true\n' >> "$control" && echo changed
"""
# Bases dont le tri du texte a été enregistré avec une autre version de la bibliothèque du système
# (glibc) que celle de l'image PostgreSQL actuelle. PostgreSQL 15+ seulement : les versions plus
# anciennes n'ont ni la colonne ni la fonction, la requête y échoue (« does not exist »).
COLLATION_MISMATCH_SQL = (
    "select datname from pg_database "
    "where datallowconn and datcollversion <> pg_database_collation_actual_version(oid) order by datname;"
)
# Reconstruire les index de postgres et template1 est instantané ; une base de travail créée avec le
# tri par défaut (pas celles d'Odoo ni du gestionnaire, triées en « C ») peut demander plus longtemps.
COLLATION_REFRESH_TIMEOUT = 900
PGVECTOR_IMAGE_REQUIRED_MESSAGE = (
    "L'IA d'Odoo a besoin de l'extension « vector », absente du serveur de bases PostgreSQL de ce projet. "
    "Dans le docker-compose.yml du projet, remplace l'image PostgreSQL par pgvector/pgvector de la même version "
    "(ex. postgres:16 → pgvector/pgvector:pg16), recrée le conteneur PostgreSQL, puis relance."
)


def psql_arguments(project, db_name, query):
    """Arguments docker d'une requête psql dans le PostgreSQL du projet, sans .psqlrc, arrêt à la première erreur."""
    return (
        "exec",
        f"postgresql-{project}",
        "psql",
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "-d",
        db_name,
        "-Atc",
        query,
    )


class TracebackChain:
    """Suit les tracebacks Python enchaînés pour retrouver l'exception d'origine.

    Odoo enveloppe l'erreur réelle (« External ID not found… ») dans un ParseError final qui
    ne dit rien seul : elle n'apparaît que dans le traceback précédent, relié par « The above
    exception was the direct cause… ».
    """

    CONNECTORS = ("The above exception was the direct cause", "During handling of the above exception")

    def __init__(self):
        self.root = None
        self._chained = False

    def feed(self, line):
        if line.startswith("Traceback (most recent call last)"):
            if not self._chained:
                self.root = None
            self._chained = False
        elif line.startswith(self.CONNECTORS):
            self._chained = True
        elif self.root is None and PYTHON_EXCEPTION_LINE_RE.search(line) and not line.startswith(("File ", " ")):
            self.root = line

    def origin_of(self, final_exception):
        """Suffixe « cause d'origine » si la cause diffère de l'exception finale."""
        if not self.root or self.root == final_exception:
            return ""
        return f" - cause d'origine : {self.root[:250]}"


class OdooError(RuntimeError):
    """Échec rapporté par Odoo lui-même (code des modules, données de la base).

    Le gestionnaire a bien lancé la commande : l'interface l'affiche à part des erreurs
    du gestionnaire (Docker, réseau, fichiers, validation), qui restent des RuntimeError.
    """


class NeutralizationRestartError(RuntimeError):
    """La neutralisation est contrôlée, mais le redémarrage ou l'accès Odoo a échoué."""

    def __init__(self, mode, reason):
        self.mode = mode
        super().__init__(f"La neutralisation est terminée, mais le redémarrage ou l'accès à Odoo a échoué : {reason}")


class MissingPythonDependency(OdooError):
    """Odoo ne charge pas une base faute d'un paquet Python dans son conteneur."""

    def __init__(self, import_name, reason="", requirement=""):
        self.import_name = import_name
        # Avec `requirement` (« authlib>=1.6.12,<1.7.0 »), le paquet est là mais dans une version refusée.
        self.package = requirement or python_package_for_import(import_name)
        problem = "n'est pas dans une version acceptée" if requirement else "manque"
        super().__init__(
            f"Odoo ne charge pas la base : le paquet Python « {self.package} » {problem} dans le conteneur. {reason}".strip()
        )


class OdooPagesMissing(OdooError):
    """Odoo répond 404 sur sa page de connexion : son module base ou web n'a pas pu se charger."""


class LegacyPostgresDsnError(OdooError):
    """Un serveur Odoo utilise encore le parseur DSN historique."""


def module_command_expected_seconds(modules):
    """Durée habituelle d'une installation ou mise à jour : elle règle la vitesse de la barre quand Odoo se tait."""
    names = [name for name in str(modules).split(",") if name.strip()]
    if "all" in names:
        return 600
    return min(45 + 15 * len(names), 600)


class ProjectService:
    def __init__(self, settings, workspace, traefik_dir=None, runner=None, http_probe=None, port_in_use=None):
        self.settings = settings
        self.workspace = Path(workspace)
        self.traefik_dir = Path(traefik_dir).expanduser() if traefik_dir else None
        self.runner = runner
        self.http_probe = http_probe
        self.port_in_use = port_in_use
        self._traefik = None
        self._traefik_detected = False

    def env(self):
        env = os.environ.copy()
        env["PATH"] = executable_search_path()
        env["GIT_TERMINAL_PROMPT"] = "0"
        env.setdefault("GIT_SSH_COMMAND", GIT_SSH_COMMAND)
        if platform.system() == "Windows":
            # wsl.exe ne transmet que les variables listées dans WSLENV : sans elles, Git dans WSL
            # pouvait attendre une réponse SSH (clé d'hôte inconnue) sans terminal.
            forwarded = ["GIT_TERMINAL_PROMPT"]
            if env["GIT_SSH_COMMAND"] == GIT_SSH_COMMAND:
                forwarded.append("GIT_SSH_COMMAND")
            env["WSLENV"] = merge_wslenv(env.get("WSLENV", ""), forwarded)
        return env

    def log(self, callback, message):
        if callback:
            callback(message)

    def stream(self, command, cwd=None, log=None):
        cwd = Path(cwd or self.workspace)
        command, process_cwd = self.prepare_command(command, cwd)
        if self.runner:
            return self.runner.stream(command, cwd=process_cwd, log=log)

        jobs.checkpoint()
        self.log(log, "$ " + " ".join(str(arg) for arg in command))
        process = subprocess.Popen(
            command,
            cwd=str(process_cwd),
            env=self.env(),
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
        jobs.track_process(process)
        try:
            assert process.stdout is not None
            for line in process.stdout:
                self.log(log, line)
            code = process.wait()
        except BaseException:
            # Une commande sans lecteur continuerait en arrière-plan, par exemple
            # un `odoo -i` concurrent du redémarrage du serveur.
            process.kill()
            process.wait()
            raise
        finally:
            jobs.untrack_process(process)
            if process.stdout is not None:
                process.stdout.close()
            with ACTIVE_PROCESSES_LOCK:
                ACTIVE_PROCESSES.discard(process)
        self.log(log, f"Code retour: {code}")
        jobs.checkpoint()
        return code

    def capture(self, command, cwd=None, timeout=10, stdout_only=False):
        """(code, sortie) ; une réussite sans sortie standard rend la sortie d'erreur.

        `stdout_only` pour les requêtes psql : le serveur écrit ses avertissements sur la sortie
        d'erreur même quand la requête réussit (« collation version mismatch » après un changement
        d'image), et un résultat vide les ferait passer pour des lignes de résultat.
        """
        cwd = Path(cwd or self.workspace)
        command, process_cwd = self.prepare_command(command, cwd)
        if self.runner:
            return self.runner.capture(command, cwd=process_cwd, timeout=timeout)

        try:
            result = jobs.run_process(
                command,
                timeout,
                cwd=str(process_cwd),
                env=self.env(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                **hidden_process_kwargs(),
            )
            stdout = (result.stdout or "").strip()
            stderr = (result.stderr or "").strip()
            if result.returncode == 0:
                return result.returncode, stdout if stdout_only else stdout or stderr
            return result.returncode, "\n".join(part for part in (stdout, stderr) if part)
        except OSError as exc:
            return 127, str(exc)
        except subprocess.TimeoutExpired as exc:
            return 124, (exc.stdout or "").strip()

    def feed_process(self, command, produce, log=None, on_error_line=None, on_output_line=None):
        """Lance `command`, écrit sur son entrée ce que `produce(entrée)` y envoie et retourne son code.

        Sa sortie standard est ignorée, sauf avec `on_output_line` : psql y affiche le résultat de
        chaque SELECT d'un dump. `on_output_line` reçoit chaque ligne, puis None à la fin de la sortie.
        Chaque ligne de sa sortie d'erreur part vers `on_error_line` au fil de l'eau.
        """
        if self.runner:
            extra = {"on_output_line": on_output_line} if on_output_line else {}
            return self.runner.feed(command, produce, log=log, on_error_line=on_error_line, **extra)
        command, process_cwd = self.prepare_command(command, self.workspace)
        jobs.checkpoint()
        self.log(log, "$ " + " ".join(str(arg) for arg in command))
        process = subprocess.Popen(
            command,
            cwd=str(process_cwd),
            env=self.env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE if on_output_line else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            **hidden_process_kwargs(),
        )
        with ACTIVE_PROCESSES_LOCK:
            ACTIVE_PROCESSES.add(process)
        jobs.track_process(process)

        def read_errors():
            for raw in process.stderr:
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line and on_error_line:
                    on_error_line(line)

        def read_output():
            for raw in process.stdout:
                on_output_line(raw.decode("utf-8", errors="replace").rstrip())
            on_output_line(None)

        reader = threading.Thread(target=read_errors, name="process-errors", daemon=True)
        reader.start()
        if on_output_line:
            threading.Thread(target=read_output, name="process-output", daemon=True).start()
        try:
            try:
                produce(process.stdin)
            except BrokenPipeError:
                # Le processus s'est arrêté avant la fin des données : son code de sortie le dira.
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass
            code = process.wait()
            reader.join(timeout=30)
        except BaseException:
            process.kill()
            process.wait()
            raise
        finally:
            jobs.untrack_process(process)
            with ACTIVE_PROCESSES_LOCK:
                ACTIVE_PROCESSES.discard(process)
        self.log(log, f"Code retour: {code}")
        jobs.checkpoint()
        return code

    def docker(self, *arguments):
        return docker_command(self.settings, *arguments)

    def prepare_command(self, command, cwd):
        command = [str(argument) for argument in command]
        if platform.system() != "Windows" or not command_uses_wsl(command):
            return command, cwd
        prepared = wsl_command_with_cwd(command, cwd, self.settings, self.workspace)
        return prepared, Path.home()

    def git(self, *arguments):
        context = workspace_wsl_context(self.settings, self.workspace) if platform.system() == "Windows" else None
        distribution = context.distribution if context else self.settings.wsl_distribution
        native_available = host_executable_available("git")
        # Git pour Windows suffit hors workspace WSL : aucune sonde WSL dans ce cas.
        needs_wsl_probe = bool(context) or not native_available
        wsl_distribution = find_wsl_executable_distribution("git", distribution) if needs_wsl_probe else None
        wsl_available = wsl_distribution is not None
        if (context and wsl_available) or (not native_available and wsl_available):
            return [*wsl_command_prefix(wsl_distribution), "git", *arguments]
        return [resolve_host_executable("git"), *arguments]

    def command_path(self, command, path):
        if command_uses_wsl(command):
            return workspace_execution_path(path, self.settings, self.workspace)
        return str(path)

    def project_path(self, project):
        return self.workspace / project

    def compose_file(self, project):
        path = self.project_path(project)
        for name in COMPOSE_FILENAMES:
            candidate = path / name
            try:
                exists = candidate.exists()
            except OSError:
                return None
            if exists:
                return candidate
        return None

    def list_projects(self):
        try:
            workspace_available = self.workspace.is_dir()
        except OSError:
            return []
        if not workspace_available:
            return []
        projects = []
        try:
            items = tuple(self.workspace.iterdir())
        except OSError:
            return []
        for item in items:
            try:
                is_directory = item.is_dir()
            except OSError:
                continue
            if not is_directory:
                continue
            try:
                has_compose = any((item / name).exists() for name in COMPOSE_FILENAMES)
            except OSError:
                continue
            if has_compose:
                projects.append(item.name)
        return sorted(projects)

    def container_status(self, container):
        code, output = self.capture(self.docker("inspect", "-f", "{{.State.Status}}", container), timeout=5)
        if code != 0 or not output:
            return "absent"
        return output.splitlines()[0].strip()

    def is_running(self, container):
        return self.container_status(container) == "running"

    def container_health(self, container):
        health_format = "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}"
        code, output = self.capture(
            self.docker("inspect", "-f", health_format, container),
            timeout=5,
        )
        if code != 0 or not output:
            return "absent"
        return output.splitlines()[0].strip().lower()

    def container_startup_diagnostics(self, container, log=None):
        health_format = "{{if .State.Health}}{{json .State.Health}}{{else}}null{{end}}"
        health_code, health = self.capture(
            self.docker("inspect", "-f", health_format, container),
            timeout=8,
        )
        logs_code, logs = self.capture(
            self.docker("logs", "--tail", "80", container),
            timeout=12,
        )
        if health_code == 0 and health and health != "null":
            self.log(log, "Dernier état du contrôle de santé PostgreSQL:")
            self.log(log, health)
        if logs_code == 0 and logs:
            self.log(log, "Derniers logs PostgreSQL:")
            self.log(log, logs)

    def wait_for_postgres(self, project, max_wait=180, log=None, sleep=None):
        sleep = sleep or jobs.sleep
        container = f"postgresql-{project}"
        waited = 0
        last_state = None
        while waited <= max_wait:
            status = self.container_status(container)
            health = self.container_health(container) if status == "running" else "none"
            state = (status, health)
            if state != last_state or waited % 10 == 0:
                self.log(
                    log,
                    f"Attente PostgreSQL... {waited}s/{max_wait}s (conteneur: {status}, santé: {health})",
                )
                last_state = state
            if status == "running" and health in {"healthy", "none"}:
                return
            if status in {"dead", "exited", "paused"}:
                self.container_startup_diagnostics(container, log=log)
                raise RuntimeError(f"PostgreSQL s'est arrêté pendant son démarrage ({status}).")
            sleep(2)
            waited += 2

        self.container_startup_diagnostics(container, log=log)
        raise RuntimeError(
            f"PostgreSQL n'est pas devenu sain après {max_wait}s. "
            "Consulte les contrôles de santé et les logs affichés ci-dessus."
        )

    def recover_postgres_dependency(self, project, path, log=None):
        container = f"postgresql-{project}"
        status = self.container_status(container)
        health = self.container_health(container) if status == "running" else "none"
        if status != "running" or health not in {"starting", "unhealthy", "healthy"}:
            return None

        self.log(log, "")
        self.log(
            log,
            "PostgreSQL est encore en phase de démarrage. "
            "Le gestionnaire attend sa disponibilité sans recréer le volume de données.",
        )
        self.wait_for_postgres(project, log=log)
        self.log(log, "PostgreSQL est prêt. Reprise du démarrage Odoo...")
        return self.stream(
            self.docker("compose", "up", "-d", "--no-recreate"),
            cwd=path,
            log=log,
        )

    def recover_macos_postgres_bootstrap(self, project, path, log=None):
        """Retry Docker Desktop's first PostgreSQL bind-mount bootstrap safely.

        On some macOS Docker Desktop versions, the temporary PostgreSQL process
        used by the image entrypoint cannot use a freshly-created bind mount.
        The cluster is written, but initdb.sql is skipped before the container
        exits. A second start uses the initialized cluster successfully.
        """
        if platform.system() != "Darwin":
            return None
        container = f"postgresql-{project}"
        if self.container_status(container) != "exited":
            return None
        logs_code, logs = self.capture(self.docker("logs", "--tail", "120", container), timeout=12)
        if logs_code != 0 or "data directory" not in logs.lower() or "wrong ownership" not in logs.lower():
            return None

        config = self.project_path(project) / "odoo.conf"
        try:
            content = config.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return None
        user_match = re.search(r"(?m)^\s*db_user\s*=\s*([^\s#;]+)", content)
        password_match = re.search(r"(?m)^\s*db_password\s*=\s*(.*?)\s*$", content)
        if not user_match or not password_match:
            return None
        db_user = user_match.group(1)
        db_password = password_match.group(1)

        self.log(log, "Docker Desktop macOS a interrompu l'initialisation PostgreSQL sur le montage local.")
        self.log(log, "Reprise contrôlée du cluster neuf et création du rôle Odoo manquant...")
        code = self.stream(self.docker("compose", "up", "-d", "--no-recreate"), cwd=path, log=log)
        if code != 0:
            return code
        try:
            self.wait_for_postgres(project, log=log)
        except RuntimeError:
            return 1
        role_sql = (
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = "
            f"{database_restore.sql_literal(db_user)}) THEN CREATE ROLE {database_restore.sql_identifier(db_user)} "
            f"LOGIN ENCRYPTED PASSWORD {database_restore.sql_literal(db_password)} CREATEDB; END IF; END $$;"
        )
        role_code, role_output = self.capture(
            self.docker(
                "exec", container, "psql", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres", "-c", role_sql
            ),
            timeout=20,
        )
        if role_code != 0:
            self.log(log, role_output or "Impossible de créer le rôle Odoo après la reprise PostgreSQL.")
            return role_code
        self.log(log, "PostgreSQL macOS repris; le rôle Odoo est disponible.")
        return 0

    def fix_postgres_healthcheck_start_period(self, compose_file, log=None):
        try:
            content = compose_file.read_text(encoding="utf-8")
        except OSError:
            return
        updated, changed = add_postgres_healthcheck_start_period(content)
        if not changed:
            return
        backup = compose_file.with_name(f"{compose_file.name}.healthcheck.bak.{time.strftime('%Y%m%d_%H%M%S')}")
        try:
            shutil.copy2(compose_file, backup)
            compose_file.write_text(updated, encoding="utf-8")
        except OSError as exc:
            self.log(log, f"Healthcheck PostgreSQL non adapté ({exc}).")
            return
        self.log(
            log,
            f"Healthcheck PostgreSQL : start_period {POSTGRES_HEALTHCHECK_START_PERIOD} ajouté dans {compose_file.name} "
            "(pris en compte à la prochaine recréation du conteneur).",
        )
        self.log(log, f"Sauvegarde: {backup}")

    def fix_macos_localtime_mount(self, compose_file, log=None):
        if platform.system() != "Darwin":
            return
        try:
            content = compose_file.read_text(encoding="utf-8")
        except OSError:
            return
        if "/etc/localtime:/etc/localtime:ro" not in content:
            return

        backup = compose_file.with_name(f"{compose_file.name}.localtime.bak.{time.strftime('%Y%m%d_%H%M%S')}")
        shutil.copy2(compose_file, backup)
        filtered = "\n".join(line for line in content.splitlines() if "/etc/localtime:/etc/localtime:ro" not in line)
        compose_file.write_text(filtered + "\n", encoding="utf-8")
        self.log(log, f"Mount /etc/localtime supprimé du compose macOS: {compose_file}")
        self.log(log, f"Sauvegarde: {backup}")

    def project_url(self, project, refresh_traefik=False):
        compose = self.compose_file(project)
        if compose:
            try:
                content = compose.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                content = ""
            marker = "Host(`"
            if marker in content:
                host = content.split(marker, 1)[1].split("`)", 1)[0]
                if host:
                    return url_with_port(f"http://{host}/", self.traefik_http_port(refresh=refresh_traefik))

        code, output = self.capture(self.docker("port", f"odoo-{project}", "8069/tcp"), timeout=1)
        if code == 0 and output:
            first = output.splitlines()[0].strip()
            port = first.rsplit(":", 1)[-1]
            if port.isdigit():
                return f"http://localhost:{port}/"
        return url_with_port(f"http://dev.{project}.localhost/", self.traefik_http_port(refresh=refresh_traefik))

    def traefik_compose_path(self):
        if not self.traefik_dir:
            return None
        try:
            return next(
                (self.traefik_dir / name for name in COMPOSE_FILENAMES if (self.traefik_dir / name).is_file()), None
            )
        except OSError:
            return None

    def traefik_compose_text(self):
        base = self.traefik_compose_path()
        try:
            return base.read_text(encoding="utf-8", errors="ignore") if base else ""
        except OSError:
            return ""

    def traefik_instances(self):
        """Conteneurs Traefik de la machine ; None quand Docker ne répond pas."""
        return detect_traefik_instances(self.capture, self.docker())

    def is_managed_traefik(self, instance):
        """Vrai pour le conteneur créé par compose depuis le dossier Traefik configuré."""
        if not self.traefik_dir or not instance.working_dir:
            return False
        try:
            resolved = self.traefik_dir.resolve()
        except OSError:
            resolved = self.traefik_dir
        if same_directory(instance.working_dir, self.traefik_dir, resolved):
            return True
        try:
            # Docker dans WSL enregistre le dossier sous sa forme Linux.
            execution_directory = self.command_path(self.docker(), self.traefik_dir)
        except (OSError, RuntimeError):
            return False
        return same_directory(instance.working_dir, execution_directory)

    def traefik_instance(self, refresh=False):
        if refresh or not self._traefik_detected:
            self.use_traefik_instance(select_traefik_instance(self.traefik_instances() or [], self.is_managed_traefik))
        return self._traefik

    def use_traefik_instance(self, instance):
        self._traefik, self._traefik_detected = instance, True

    def configured_traefik_http_port(self):
        """Port HTTP que publiera le compose de Traefik, lu tant que le conteneur n'est pas démarré."""
        ports = compose_service_ports(self.traefik_compose_text())
        if not ports:
            return None
        # Un port remplacé au dernier démarrage reste celui des projets jusqu'au suivant.
        substitutes = self.recorded_traefik_substitutes()
        ports = [replace(port, host_port=substitutes.get(substitute_key(port), port.host_port)) for port in ports]
        entrypoints = None
        for name in TRAEFIK_CONFIG_FILENAMES:
            try:
                path = self.traefik_dir / name
                if path.is_file():
                    entrypoints = entrypoints_from_config(path.read_text(encoding="utf-8", errors="ignore"))
                    break
            except OSError:
                continue
        configured = TraefikInstance("", "traefik", "", "configured", published=tuple(ports), entrypoints=entrypoints)
        return configured.http_port

    def traefik_http_port(self, refresh=False):
        instance = self.traefik_instance(refresh=refresh)
        if instance and instance.running and instance.http_port:
            return instance.http_port
        return self.traefik_http_port_from_config()

    def traefik_http_port_from_config(self):
        return self.configured_traefik_http_port() or TRAEFIK_DEFAULT_HTTP_PORT

    def traefik_container_name(self):
        instance = self.traefik_instance()
        if instance:
            return instance.name
        return compose_service_container_name(self.traefik_compose_text()) or "traefik"

    def start_traefik(self, log=None):
        instances = self.traefik_instances() or []
        managed = [instance for instance in instances if self.is_managed_traefik(instance)]
        foreign = [instance for instance in instances if instance not in managed]
        managed_running = any(instance.running for instance in managed)
        compose_text = self.traefik_compose_text()
        ports = compose_service_ports(compose_text) or []

        if not managed_running:
            existing = self.reusable_traefik(foreign, ports, log=log)
            if existing:
                self.use_traefik_instance(existing)
                self.announce_traefik(existing, log=log)
                self.ensure_traefik_port_reachable(log=log)
                return

        if not self.traefik_dir or not self.traefik_dir.exists():
            self.log(log, f"Traefik introuvable: {self.traefik_dir or ''}".rstrip())
            return
        if not any((self.traefik_dir / name).exists() for name in COMPOSE_FILENAMES):
            self.log(log, f"Dossier Traefik sans compose: {self.traefik_dir}")
            return

        if not managed_running:
            # Docker refuserait de créer le conteneur : le dire tout de suite plutôt qu'après un compose en échec.
            self.ensure_traefik_container_name_free(compose_text, foreign, log=log)
        # Un port pris par un autre service est remplacé ; ceux que ce Traefik publie déjà restent les siens.
        ports, replaced = self.free_traefik_ports(ports, foreign, managed=managed, log=log)

        self.log(log, "Démarrage de Traefik...")
        compose_files = self.traefik_compose_files(ports, replaced, log=log)
        code = self.stream(self.docker("compose", *compose_files, "up", "-d"), cwd=self.traefik_dir, log=log)
        if code != 0:
            raise RuntimeError("Impossible de démarrer Traefik.")
        self.announce_traefik(self.traefik_instance(refresh=True), log=log)
        self.ensure_traefik_port_reachable(log=log, grace=TRAEFIK_START_GRACE_SECONDS)

    def reusable_traefik(self, foreign, ports, log=None):
        """Instance Traefik déjà démarrée hors du dossier configuré et capable de servir les projets."""
        usable = []
        for instance in foreign:
            if not instance.running:
                continue
            problems = instance.compatibility_problems()
            if problems:
                self.log(log, f"Instance Traefik existante ignorée : {instance.describe()} ; {'; '.join(problems)}.")
            else:
                usable.append(instance)
        if not usable:
            return None

        complete = [instance for instance in usable if not self.missing_traefik_middlewares(instance)]
        if complete:
            instance = select_traefik_instance(complete, lambda _instance: False)
            self.log(log, f"Instance Traefik existante détectée : {instance.describe()}. Elle est réutilisée.")
            return instance

        instance = select_traefik_instance(usable, lambda _instance: False)
        missing = ", ".join(f"{name}@docker" for name in self.missing_traefik_middlewares(instance))
        if self.traefik_compose_path() and self.traefik_ports_available(ports, foreign):
            self.log(
                log,
                f"Instance Traefik existante détectée : {instance.describe()}, sans les middlewares {missing} "
                "utilisés par les projets. Démarrage de l'instance docker-local-tools à la place.",
            )
            return None
        self.log(
            log,
            f"Instance Traefik existante détectée : {instance.describe()}. Elle est réutilisée, mais aucun conteneur "
            f"ne définit les middlewares {missing} : les routes des projets qui les utilisent resteront en 404.",
        )
        return instance

    def missing_traefik_middlewares(self, instance):
        missing = instance.missing_middlewares
        if not missing:
            return ()
        # Les middlewares @docker peuvent être déclarés par un autre conteneur que Traefik.
        code, output = self.capture(self.docker("ps", "--no-trunc", "--format", "{{.Labels}}"), timeout=8)
        if code != 0:
            return ()
        labels = (output or "").lower()
        return tuple(name for name in missing if f"traefik.http.middlewares.{name}.".lower() not in labels)

    def ensure_traefik_container_name_free(self, compose_text, foreign, log=None):
        name = compose_service_container_name(compose_text)
        holder = next((instance for instance in foreign if name and instance.name == name), None)
        if holder is None:
            return
        old_dir = (holder.working_dir or "").replace("\\", "/").rstrip("/").lower()
        if not holder.running and old_dir.endswith("docker-local-tools/traefik"):
            # Ancien Traefik du gestionnaire laissé par un dossier déplacé : arrêté, il ne sert plus à rien.
            self.log(log, f"Ancien conteneur Traefik arrêté, créé depuis {holder.working_dir} : il est remplacé.")
            code, output = self.capture(self.docker("rm", name), timeout=30)
            if code == 0:
                return
            self.log(log, f"Suppression de l'ancien conteneur Traefik impossible : {(output or '').strip()}")
        origin = f"créé depuis {holder.working_dir}" if holder.working_dir else "créé hors de docker compose"
        problems = holder.compatibility_problems() if holder.running else []
        detail = f" Il ne peut pas servir les projets : {'; '.join(problems)}." if problems else ""
        raise RuntimeError(
            f"Un conteneur « {name} » existe déjà ({holder.describe()}, {origin}) : Docker ne peut pas créer "
            f"celui de {self.traefik_dir}.{detail} Démarre-le (docker start {name}) s'il s'agit de ton instance "
            f"Traefik, ou supprime-le (docker rm -f {name}), puis relance le démarrage."
        )

    def free_traefik_ports(self, ports, foreign, managed=(), log=None):
        """(ports à publier, {port publié: port du compose remplacé}) pour démarrer Traefik.

        Un port du compose qu'un autre service occupe (Apache, IIS, un autre Traefik...) est
        remplacé par un port libre, 8080 pour 80 par exemple : l'utilisateur n'a rien à régler et
        les URL des projets suivent le port publié. Le port de remplacement du démarrage précédent
        est repris tant qu'il reste libre, pour que les adresses ne changent pas d'une fois sur
        l'autre ; le port du compose redevient celui de Traefik dès qu'il est libéré.
        """
        # Ports déjà publiés par ce Traefik : les reprendre ne gêne personne.
        own = {
            published.host_port
            for instance in managed
            if instance.running
            for published in instance.published
            if published.protocol == "tcp"
        }
        recorded = self.recorded_traefik_substitutes()
        reserved = {port.host_port for port in ports}
        chosen = {}
        resolved = []
        for port in ports:
            if port.protocol != "tcp" or port.host_port in own:
                resolved.append(port)
                continue
            if port.host_port not in chosen:
                owner = self.traefik_port_owner(port, foreign)
                chosen[port.host_port] = (
                    self.substitute_traefik_port(port, owner, recorded, reserved, own, log=log)
                    if owner
                    else port.host_port
                )
            resolved.append(replace(port, host_port=chosen[port.host_port]))
        replaced = {published: configured for configured, published in chosen.items() if published != configured}
        return resolved, replaced

    def substitute_traefik_port(self, port, owner, recorded, reserved, own, log=None):
        """Port libre publié à la place de `port`, occupé par `owner`."""
        previous = recorded.get(substitute_key(port))
        for candidate in dict.fromkeys([previous, *substitute_port_candidates(port.host_port)]):
            if not candidate or candidate in reserved:
                continue
            if candidate in own or self.host_port_free(candidate):
                reserved.add(candidate)
                if candidate == previous:
                    self.log(
                        log,
                        f"Le port {port.host_port} de cette machine est toujours utilisé par {owner} : "
                        f"Traefik garde le port {candidate}.",
                    )
                else:
                    self.log(
                        log,
                        f"Le port {port.host_port} de cette machine est déjà utilisé par {owner} : "
                        f"Traefik utilise le port {candidate} à la place.",
                    )
                return candidate
        raise RuntimeError(
            f"Le port {port.host_port} de cette machine est déjà utilisé par {owner}, et aucun port libre n'a été "
            f"trouvé pour le remplacer. Libère le port {port.host_port}, puis relance."
        )

    def traefik_ports_available(self, ports, foreign):
        """Vrai si le Traefik du dossier configuré peut publier ses ports, quitte à en changer."""
        try:
            self.free_traefik_ports(ports, foreign)
        except RuntimeError:
            return False
        return True

    def traefik_port_owner(self, port, instances):
        """Ce qui occupe déjà ce port de la machine ; chaîne vide s'il est libre."""
        holder = next(
            (
                instance
                for instance in instances
                if instance.running
                and any(
                    published.host_port == port.host_port and published.protocol == "tcp"
                    for published in instance.published
                )
            ),
            None,
        )
        if holder:
            return f"le conteneur Traefik {holder.describe()}"
        if self.host_port_in_use(port.host_port):
            return self.port_owner(port.host_port) or "un autre service"
        return ""

    def traefik_runtime_compose_path(self):
        return self.workspace / ".odoo_manager_runtime" / "traefik.compose.yml"

    def recorded_traefik_substitutes(self):
        try:
            return recorded_substitute_ports(self.traefik_runtime_compose_path().read_text(encoding="utf-8"))
        except OSError:
            return {}

    def host_port_in_use(self, port):
        if self.port_in_use:
            return self.port_in_use(port)
        if self.runner is not None:
            return False
        return host_port_in_use(port)

    def host_port_free(self, port):
        """Vrai si Traefik peut publier ce port : rien n'y répond et Windows ne le réserve pas."""
        if self.host_port_in_use(port):
            return False
        if self.port_in_use or self.runner is not None:
            return True
        return host_port_bindable(port)

    def port_owner(self, port):
        """Description de ce qui écoute sur un port de la machine ; chaîne vide si inconnu."""
        code, output = self.capture(
            self.docker("ps", "--filter", f"publish={port}", "--format", "{{.Names}}"), timeout=8
        )
        names = [line.strip() for line in (output or "").splitlines() if line.strip()] if code == 0 else []
        if names:
            return f"le conteneur Docker {names[0]}"
        if platform.system() == "Windows":
            code, output = self.capture([resolve_host_executable("netstat"), "-ano", "-p", "TCP"], timeout=8)
            pid = None
            for line in (output or "").splitlines() if code == 0 else ():
                parts = line.split()
                # L'état est traduit selon la langue de Windows : un socket en écoute a un distant en :0.
                if (
                    len(parts) >= 4
                    and parts[0].upper() == "TCP"
                    and parts[-1].isdigit()
                    and parts[1].rsplit(":", 1)[-1] == str(port)
                    and parts[2].rsplit(":", 1)[-1] == "0"
                ):
                    pid = parts[-1]
                    break
            if not pid:
                return ""
            if pid == "4":
                return "le service HTTP de Windows (processus System : IIS, HTTP.sys...)"
            code, output = self.capture(
                [resolve_host_executable("tasklist"), "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                timeout=8,
            )
            name = output.split(",", 1)[0].strip('"') if code == 0 and (output or "").startswith('"') else ""
            return f"le processus {name} (PID {pid})" if name else f"le processus PID {pid}"
        code, output = self.capture(
            [resolve_host_executable("lsof"), "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"], timeout=8
        )
        if code != 0 or not output:
            return ""
        values = {}
        for line in output.splitlines():
            if line[:1] in {"p", "c"} and line[:1] not in values:
                values[line[:1]] = line[1:]
        return f"le processus {values['c']} (PID {values.get('p', '?')})" if values.get("c") else ""

    def announce_traefik(self, instance, log=None):
        if instance is None or not instance.running:
            return
        port = instance.http_port
        if port is None:
            raise RuntimeError(
                f"Traefik ({instance.describe()}) est démarré mais son entrypoint HTTP n'est publié sur aucun port "
                "de cette machine : les projets seraient injoignables. Publie ce port dans le compose de Traefik."
            )
        if port == TRAEFIK_DEFAULT_HTTP_PORT:
            self.log(log, f"Traefik prêt : conteneur {instance.name}, port HTTP {port}.")
        else:
            self.log(
                log,
                f"Traefik prêt : conteneur {instance.name}, port HTTP {port} (port personnalisé). "
                f"Les URL des projets utilisent ce port, par exemple http://dev.<projet>.localhost:{port}/.",
            )

    def traefik_port_probe(self):
        # Toute réponse HTTP (même 404) prouve que la redirection du port vers Traefik fonctionne.
        url = url_with_port("http://traefik.localhost/api/overview", self.traefik_http_port())
        if self.http_probe:
            result = self.http_probe(url)
            return result if isinstance(result, tuple) else (result, "")
        return self.http_probe_result(url, timeout=5)

    def ensure_traefik_port_reachable(self, log=None, sleep=None, grace=0):
        """Répare la redirection de port de Docker Desktop quand Traefik tourne sans répondre.

        Docker Desktop perd la redirection du port quand Traefik est recréé avec une autre
        adresse de publication, ou après une veille Windows : le conteneur est running mais
        chaque connexion est refusée ou coupée. Un redémarrage du conteneur la rétablit.
        """
        if self.runner is not None and self.http_probe is None:
            return True
        sleep = sleep or jobs.sleep
        status, reason = self.traefik_port_probe()
        # `grace` : Traefik vient de démarrer, une connexion coupée ne prouve pas encore une redirection perdue.
        for _ in range(grace * 4):
            if status or reason not in {"refused", "reset"}:
                break
            sleep(0.25)
            status, reason = self.traefik_port_probe()
        container = self.traefik_container_name()
        if status or reason not in {"refused", "reset"} or self.container_status(container) != "running":
            return bool(status)
        port = self.traefik_http_port()
        self.log(
            log,
            f"Traefik tourne mais le port {port} ne répond pas depuis cette machine "
            f"({HTTP_FAILURE_LABELS[reason].format(port=port)}). "
            f"Redémarrage du conteneur {container} pour rétablir la redirection de port de Docker...",
        )
        if self.stream(self.docker("restart", container), log=log) != 0:
            return False
        for _ in range(TRAEFIK_PORT_WAIT_SECONDS):
            sleep(1)
            status, reason = self.traefik_port_probe()
            if status:
                self.log(log, f"Redirection du port {port} rétablie.")
                return True
        return False

    def traefik_compose_files(self, ports=None, replaced=None, log=None):
        """Options compose qui démarrent Traefik sur ses ports, sans modifier le dépôt docker-local-tools.

        Traefik est lancé depuis une copie de son compose, avec son dossier pour dossier de projet :
        mêmes chemins relatifs, même projet compose, donc même conteneur. Contrairement à une
        surcharge `ports: !override`, cela fonctionne avec toutes les versions de Docker Compose.
        `ports` : ports à publier, ceux du compose par défaut ; `replaced` : voir free_traefik_ports.
        """
        base = self.traefik_compose_path()
        base_text = self.traefik_compose_text()
        if compose_service_block(base_text, "traefik") is None:
            self.log(log, "Service traefik introuvable dans le compose : ports laissés tels quels.")
            return []
        ports = ports or compose_service_ports(base_text, "traefik")
        content = traefik_runtime_compose(base_text, base, ports, replaced) if ports else None
        if not content:
            self.log(
                log,
                "Ports de Traefik non reconnus dans le compose (variables, syntaxe longue ou aucun port) : "
                "ports laissés tels quels.",
            )
            return []
        runtime = self.traefik_runtime_compose_path()
        try:
            runtime.parent.mkdir(parents=True, exist_ok=True)
            if not runtime.is_file() or runtime.read_text(encoding="utf-8") != content:
                runtime.write_text(content, encoding="utf-8")
        except OSError as exc:
            self.log(log, f"Copie du compose de Traefik impossible à écrire ({exc}) : ports laissés tels quels.")
            return []
        try:
            (runtime.parent / LEGACY_TRAEFIK_OVERRIDE).unlink(missing_ok=True)
        except OSError:
            pass
        docker_prefix = self.docker()
        return [
            "-f",
            self.command_path(docker_prefix, runtime),
            "--project-directory",
            self.command_path(docker_prefix, self.traefik_dir),
        ]

    def install_traefik(self, repository, log=None):
        if not self.traefik_dir:
            raise RuntimeError("Le dossier Traefik n'est pas configuré.")
        if self.traefik_dir.name != "traefik":
            raise RuntimeError("Le dossier Traefik doit se terminer par docker-local-tools/traefik.")

        tools_dir = self.traefik_dir.parent
        parent_dir = tools_dir.parent
        compose_ready = any((self.traefik_dir / name).is_file() for name in COMPOSE_FILENAMES)
        git = self.git

        if compose_ready and not (tools_dir / ".git").is_dir():
            self.log(log, f"Traefik déjà présent: {self.traefik_dir}")
            self.start_traefik(log=log)
            return

        if tools_dir.exists():
            if not (tools_dir / ".git").is_dir():
                raise RuntimeError(f"Le dossier {tools_dir} existe mais n'est pas un dépôt Git exploitable.")
            self.log(log, "Mise à jour de docker-local-tools...")
            code = self.stream(git("pull", "--ff-only"), cwd=tools_dir, log=log)
            if code != 0:
                raise RuntimeError("Impossible de mettre à jour docker-local-tools.")
        else:
            parent_dir.mkdir(parents=True, exist_ok=True)
            temporary = parent_dir / f".{tools_dir.name}.odoo-manager-{uuid.uuid4().hex}"
            self.log(log, "Installation de docker-local-tools...")
            try:
                clone_prefix = git("clone", repository)
                clone_destination = self.command_path(clone_prefix, temporary)
                code = self.stream([*clone_prefix, clone_destination], cwd=parent_dir, log=log)
                if code != 0:
                    raise RuntimeError(
                        "Impossible de récupérer la configuration de Traefik sur GitLab. Vérifie ta clé SSH GitLab, "
                        "puis demande à un administrateur GitLab l'accès en lecture au groupe devops "
                        "(rôle « Reporter », qui ne permet aucune modification)."
                    )
                temporary_traefik = temporary / "traefik"
                if not any((temporary_traefik / name).is_file() for name in COMPOSE_FILENAMES):
                    raise RuntimeError("Le dépôt docker-local-tools ne contient pas de configuration Traefik valide.")
                temporary.replace(tools_dir)
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary, ignore_errors=True)

        if not any((self.traefik_dir / name).is_file() for name in COMPOSE_FILENAMES):
            raise RuntimeError(f"Configuration Traefik introuvable après installation: {self.traefik_dir}")
        self.start_traefik(log=log)

    def compose_container_ids(self, path):
        code, output = self.capture(self.docker("compose", "ps", "-aq"), cwd=path, timeout=10)
        if code != 0 or not output:
            return []
        return [line.strip() for line in output.splitlines() if line.strip()]

    def stale_macos_localtime_mounts(self, path):
        if platform.system() != "Darwin":
            return []

        mount_format = '{{range .Mounts}}{{if eq .Destination "/etc/localtime"}}{{.Source}}{{end}}{{end}}'
        stale = []
        for container_id in self.compose_container_ids(path):
            code, source = self.capture(
                self.docker("inspect", "-f", mount_format, container_id),
                timeout=5,
            )
            if code == 0 and source.strip():
                stale.append((container_id, source.strip()))
        return stale

    def moved_project_containers(self, path):
        """Conteneurs créés depuis un autre dossier : leurs montages visent encore l'ancien emplacement."""
        label_format = '{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
        moved = []
        for container_id in self.compose_container_ids(path):
            code, working_dir = self.capture(self.docker("inspect", "-f", label_format, container_id), timeout=5)
            working_dir = working_dir.strip()
            if code == 0 and working_dir and not same_directory(working_dir, path):
                moved.append((container_id, working_dir))
        return moved

    def stale_container_networks(self, path):
        network_format = (
            "{{range $name, $network := .NetworkSettings.Networks}}{{$name}}|{{$network.NetworkID}};{{end}}"
        )
        stale = []
        checked = set()
        for container_id in self.compose_container_ids(path):
            code, output = self.capture(
                self.docker("inspect", "-f", network_format, container_id),
                timeout=5,
            )
            if code != 0:
                continue
            for item in output.split(";"):
                if "|" not in item:
                    continue
                network_name, network_id = (part.strip() for part in item.split("|", 1))
                if not network_id or network_id in checked:
                    continue
                checked.add(network_id)
                inspect_code, inspect_output = self.capture(
                    self.docker("network", "inspect", network_id),
                    timeout=5,
                )
                error = inspect_output.lower()
                missing_network = (
                    "not found" in error or "no such network" in error or inspect_output.strip() in {"[]", "null"}
                )
                if inspect_code != 0 and missing_network:
                    stale.append((container_id, network_name, network_id))
        return stale

    def recreate_stale_containers(self, path, stale_mounts, stale_networks, log=None, moved=()):
        if moved:
            self.log(log, "Le dossier du projet a été déplacé depuis la création des conteneurs.")
            for container_id, old_dir in moved:
                self.log(log, f" - {container_id[:12]}: créé depuis {old_dir}")
        if stale_mounts:
            self.log(log, "Ancien montage macOS /etc/localtime détecté dans les conteneurs.")
            for container_id, source in stale_mounts:
                self.log(log, f" - {container_id[:12]}: {source} -> /etc/localtime")
        if stale_networks:
            self.log(log, "Ancien réseau Docker supprimé détecté dans les conteneurs.")
            for container_id, network_name, network_id in stale_networks:
                self.log(
                    log,
                    f" - {container_id[:12]}: {network_name} ({network_id[:12]})",
                )
        self.log(log, "Recréation contrôlée des conteneurs; les volumes et dossiers de données sont conservés.")
        return self.stream(
            self.docker("compose", "up", "-d", "--force-recreate"),
            cwd=path,
            log=log,
        )

    def compose_up_project(self, project, path, log=None, recreate_changed=False):
        # Une image absente du registre (branche du template publiée avant son image, par
        # exemple) ne se lit que dans la sortie de Compose : le code retour seul reste muet.
        missing_images = []
        log_output = log

        def log(line):
            for image in MISSING_IMAGE_RE.findall(str(line)):
                if image not in missing_images:
                    missing_images.append(image)
            self.log(log_output, line)

        # L'image au Python choisi n'existe que sur ce poste : un nettoyage Docker l'a peut-être retirée.
        self.ensure_python_image(project, log=log_output)
        stale_mounts = self.stale_macos_localtime_mounts(path)
        stale_networks = self.stale_container_networks(path)
        moved = self.moved_project_containers(path)
        if stale_mounts or stale_networks or moved:
            self.log(log, "Anomalie Docker détectée avant démarrage.")
            code = self.recreate_stale_containers(path, stale_mounts, stale_networks, log=log, moved=moved)
        elif recreate_changed:
            # Après un pull : sans recréation, le conteneur existant gardait l'ancienne image.
            # Compose ne recrée que les conteneurs dont l'image ou la configuration a changé.
            self.log(log, "Démarrage des conteneurs ; ceux dont l'image a changé sont recréés...")
            code = self.stream(self.docker("compose", "up", "-d"), cwd=path, log=log)
        else:
            self.log(log, "Démarrage des conteneurs existants sans recréation...")
            code = self.stream(self.docker("compose", "up", "-d", "--no-recreate"), cwd=path, log=log)

        if code != 0:
            stale_mounts = self.stale_macos_localtime_mounts(path)
            stale_networks = self.stale_container_networks(path)
            if stale_mounts or stale_networks:
                self.log(log, "")
                self.log(log, "Anomalie Docker apparue pendant le démarrage.")
                code = self.recreate_stale_containers(path, stale_mounts, stale_networks, log=log)
            else:
                recovered_code = self.recover_macos_postgres_bootstrap(project, path, log=log)
                if recovered_code is None:
                    recovered_code = self.recover_postgres_dependency(project, path, log=log)
                if recovered_code is not None:
                    code = recovered_code
            if code != 0 and self.is_running(f"odoo-{project}"):
                self.log(log, f"Docker Compose a retourné une erreur, mais odoo-{project} est déjà running.")
                self.log(log, "Le gestionnaire continue avec le conteneur existant.")
                return
        if code != 0:
            status_code, status = self.capture(
                self.docker("compose", "ps", "-a"),
                cwd=path,
                timeout=10,
            )
            if status_code == 0 and status:
                self.log(log, "")
                self.log(log, "État des conteneurs du projet:")
                self.log(log, status)
            if missing_images:
                raise RuntimeError(
                    f"Image Docker introuvable sur le registre : {', '.join(missing_images)}. "
                    "Elle n'est pas (encore) publiée ; le projet démarrera une fois l'image disponible."
                )
            raise RuntimeError(
                "Docker Compose n'a pas démarré correctement. "
                "Les conteneurs existants et les données ont été conservées."
            )

    def wait_for_container(self, container, max_wait=60, log=None, sleep=None):
        sleep = sleep or jobs.sleep
        waited = 0
        while waited <= max_wait:
            status = self.container_status(container)
            self.log(log, f"Attente {container}... {waited}s/{max_wait}s ({status})")
            if status == "running":
                return
            if status not in {"absent", "created", "restarting"}:
                raise RuntimeError(f"Le conteneur {container} est en état {status}.")
            sleep(2)
            waited += 2
        raise RuntimeError(f"Le conteneur {container} n'est pas running après {max_wait}s.")

    def wait_for_odoo_container_initialization(
        self,
        container,
        max_wait=600,
        log=None,
        sleep=None,
    ):
        """Wait until the image entrypoint has installed project dependencies."""
        sleep = sleep or jobs.sleep
        waited = 0
        announced = False

        while waited <= max_wait:
            status = self.container_status(container)
            if status != "running":
                self.odoo_startup_diagnostics(container, log=log)
                raise RuntimeError(f"Le conteneur {container} s'est arrêté pendant sa préparation ({status}).")

            code, command = self.capture(
                self.docker("exec", container, "sh", "-lc", CONTAINER_MAIN_PROCESS_SCRIPT),
                timeout=8,
            )
            initializing = code != 0 or "/init.sh" in command
            if not initializing:
                if announced:
                    self.log(log, "Préparation du conteneur Odoo terminée.")
                return

            if not announced:
                self.log(
                    log,
                    "Préparation du conteneur Odoo: installation des dépendances système et Python...",
                )
                announced = True
            elif waited % 10 == 0:
                self.log(log, f"Préparation du conteneur Odoo... {waited}s/{max_wait}s")

            sleep(2)
            waited += 2

        self.odoo_startup_diagnostics(container, log=log)
        raise RuntimeError(
            f"La préparation du conteneur Odoo dépasse {max_wait}s. Consulte les logs affichés ci-dessus."
        )

    def odoo_server_state(self, container):
        """`running`, `exited:<code>`, `absent`, ou `unknown` quand Docker ne répond pas à temps.

        Un `docker exec` expiré sous un Docker chargé ne prouve pas qu'Odoo est arrêté :
        le confondre avec un arrêt faisait échouer des démarrages qui aboutissaient.
        """
        code, output = self.capture(self.docker("exec", container, "sh", "-c", ODOO_SERVER_STATE_SCRIPT), timeout=15)
        if code == 0:
            for line in (output or "").splitlines():
                if line.startswith(ODOO_STATE_MARKER):
                    return line[len(ODOO_STATE_MARKER) :].strip()
        if code == 124:
            return "unknown"
        status = self.container_status(container)
        return "unknown" if status == "running" else "absent"

    def odoo_stopped_error(self, container, state, when, log=None):
        outputs = self.odoo_startup_diagnostics(container, log=log)
        exit_code = state.split(":", 1)[1].strip() if state.startswith("exited:") else ""
        reason = self.odoo_startup_failure_reason(outputs)
        return OdooError(
            f"Le processus Odoo s'est arrêté{f' (code {exit_code})' if exit_code else ''} {when}. {reason}"
        )

    def odoo_startup_failure_reason(self, outputs):
        """Dernière erreur du lancement en cours, sans reprendre celles des démarrages précédents."""
        startup = (outputs.get(ODOO_STARTUP_LOG) or "").splitlines()
        odoo_log = (outputs.get(ODOO_LOG_FILE) or "").splitlines()
        banners = [index for index, line in enumerate(odoo_log) if "odoo: Odoo version" in line]
        current_run = odoo_log[banners[-1] :] if banners else []
        for lines in (current_run, startup):
            reason = self.odoo_command_failure_reason(lines)
            if reason.startswith("Dernière erreur Odoo"):
                return reason
        tail = next((line.strip() for line in reversed(startup) if line.strip() and "security risk" not in line), "")
        if tail:
            return f"Dernière sortie Odoo : {tail[:350]}"
        return "Consulte les logs Odoo affichés ci-dessus."

    def odoo_startup_diagnostics(self, container, log=None):
        commands = (
            (
                "Résultat du dernier lancement Odoo:",
                self.docker(
                    "exec",
                    container,
                    "sh",
                    "-lc",
                    f"test -f {ODOO_STARTUP_STATUS} && cat {ODOO_STARTUP_STATUS} || true",
                ),
                8,
                ODOO_STARTUP_STATUS,
            ),
            (
                "Sortie du dernier lancement Odoo:",
                self.docker(
                    "exec",
                    container,
                    "sh",
                    "-lc",
                    f"tail -n 160 {ODOO_STARTUP_LOG} 2>/dev/null || true",
                ),
                12,
                ODOO_STARTUP_LOG,
            ),
            (
                "Processus dans le conteneur Odoo:",
                self.docker(
                    "exec",
                    container,
                    "sh",
                    "-lc",
                    "ps -eo pid,args | grep -E '[o]doo|[p]ython' | tail -n 30 || true",
                ),
                8,
                "processes",
            ),
            (
                "Derniers logs Odoo:",
                self.docker(
                    "exec",
                    container,
                    "sh",
                    "-lc",
                    f"tail -n 120 {ODOO_LOG_FILE} 2>/dev/null || true",
                ),
                12,
                ODOO_LOG_FILE,
            ),
            (
                "Derniers logs du conteneur Odoo:",
                self.docker("logs", "--tail", "80", container),
                12,
                "container",
            ),
        )
        outputs = {}
        for title, command, timeout, key in commands:
            code, output = self.capture(command, timeout=timeout)
            if code == 0 and output:
                outputs[key] = output
                self.log(log, title)
                self.log(log, output)
        return outputs

    def wait_odoo_port(self, container, max_wait=300, log=None, sleep=None, launch=None):
        """Attend l'ouverture du port 8069.

        `launch` est fourni quand le serveur semblait déjà démarré : s'il n'existe plus, il est lancé
        au lieu de conclure à un arrêt d'un serveur que le gestionnaire n'a jamais démarré.
        """
        sleep = sleep or jobs.sleep
        waited = 0
        missing_since = None
        state = ""
        command = "import socket; s=socket.create_connection(('127.0.0.1', 8069), 2); s.close()"
        while waited <= max_wait:
            if waited == 0 or waited % 10 == 0:
                self.log(log, f"Attente serveur Odoo... {waited}s/{max_wait}s")
            code, _ = self.capture(self.docker("exec", container, "python3", "-c", command), timeout=5)
            if code == 0:
                return
            if waited >= 4:
                state = self.odoo_server_state(container)
                if state in {"running", "unknown"}:
                    missing_since = None
                elif launch is not None:
                    self.log(log, f"Aucun serveur Odoo actif dans {container} : lancement du serveur...")
                    launch()
                    launch = None
                    missing_since = None
                elif state.startswith("exited:"):
                    raise self.odoo_stopped_error(container, state, "avant d'ouvrir le port 8069", log=log)
                else:
                    missing_since = waited if missing_since is None else missing_since
                    if waited - missing_since >= ODOO_PROCESS_GRACE_SECONDS:
                        raise self.odoo_stopped_error(container, state, "avant d'ouvrir le port 8069", log=log)
            sleep(2)
            waited += 2
        self.odoo_startup_diagnostics(container, log=log)
        if state == "unknown":
            raise RuntimeError(
                f"Docker ne répond pas assez vite pour vérifier Odoo dans {container} depuis {max_wait}s. "
                "Vérifie la charge de Docker Desktop (mémoire, CPU), puis relance le démarrage."
            )
        raise RuntimeError(
            f"Odoo fonctionne mais ne répond pas sur le port 8069 après {max_wait}s. "
            "Consulte les logs Odoo affichés ci-dessus."
        )

    def wait_odoo_http(self, container, max_wait=600, request_timeout=45, log=None, sleep=None):
        """Attend une vraie réponse HTTP d'Odoo, sans passer par Traefik.

        Le port 8069 s'ouvre avant le chargement des modules : la première page peut
        ensuite prendre plusieurs minutes (Windows, fichiers sur NTFS, gros projets).
        Tester seulement le port faisait accuser Traefik d'une lenteur d'Odoo.
        """
        sleep = sleep or jobs.sleep
        started = time.monotonic()
        attempt = 0
        not_found = 0
        missing_since = None
        while True:
            waited = int(time.monotonic() - started)
            code, output = self.capture(
                self.docker("exec", container, "python3", "-c", ODOO_HTTP_READY_SCRIPT, str(request_timeout)),
                timeout=request_timeout + 15,
            )
            if code == 0:
                if attempt:
                    self.log(log, f"Odoo répond dans son conteneur ({waited}s).")
                return
            detail = (output or "").strip().splitlines()[-1:] or ["sans réponse"]
            if attempt == 0:
                self.log(log, "Chargement d'Odoo : attente de la première réponse HTTP dans le conteneur...")
            self.log(log, f"Chargement d'Odoo... {waited}s/{max_wait}s ({detail[0]})")
            attempt += 1
            if detail[0].startswith("HTTP 5"):
                self.raise_for_odoo_startup_failure(container, log=log)
            not_found = not_found + 1 if detail[0] == "HTTP 404" else 0
            if not_found >= 3:
                raise OdooPagesMissing("Odoo répond, mais sa page de connexion n'existe pas : une partie d'Odoo n'a pas pu se charger.")
            state = self.odoo_server_state(container)
            if state in {"running", "unknown"}:
                missing_since = None
            else:
                missing_since = waited if missing_since is None else missing_since
                if state.startswith("exited:") or waited - missing_since >= ODOO_PROCESS_GRACE_SECONDS:
                    raise self.odoo_stopped_error(container, state, "pendant son chargement", log=log)
            if waited >= max_wait:
                outputs = self.odoo_startup_diagnostics(container, log=log)
                reason = self.odoo_startup_failure_reason(outputs)
                raise RuntimeError(f"Odoo n'est pas prêt en HTTP après {max_wait}s ({detail[0]}). {reason}")
            sleep(3)

    def odoo_current_run_lines(self, container, tail=600):
        """Lignes du journal Odoo écrites depuis le dernier lancement du serveur."""
        code, output = self.capture(
            self.docker("exec", container, "sh", "-c", f"tail -n {tail} {ODOO_LOG_FILE} 2>/dev/null || true"),
            timeout=12,
        )
        if code != 0:
            return []
        lines = output.splitlines()
        banners = [index for index, line in enumerate(lines) if "odoo: Odoo version" in line]
        return lines[banners[-1] :] if banners else lines

    def raise_for_odoo_startup_failure(self, container, log=None):
        """Détecte les échecs identifiables d'après le journal de démarrage.

        Une erreur 500 répétée n'est pas une lenteur : attendre dix minutes ne la corrige pas. Un
        paquet Python manquant est signalé à part, pour être installé automatiquement.
        """
        lines = self.odoo_current_run_lines(container)
        last_trace = "\n".join(lines).rsplit("Traceback (most recent call last):", 1)[-1]
        if ODOO_LEGACY_DSN_TRACE.search(last_trace):
            raise LegacyPostgresDsnError(
                "Odoo a échoué à lire les paramètres de sa connexion PostgreSQL (_dsn_to_dict)."
            )
        failures = [index for index, line in enumerate(lines) if "Failed to load registry" in line]
        if not failures:
            return
        last_failure = lines[max(failures[-1] - 60, 0) :]
        reason = self.odoo_command_failure_reason(last_failure)
        failure_text = "\n".join(last_failure)
        import_name = missing_python_import(failure_text)
        if import_name:
            raise MissingPythonDependency(import_name, reason, python_version_requirement(failure_text))
        if len(failures) >= REGISTRY_FAILURES_BEFORE_ABORT:
            self.odoo_startup_diagnostics(container, log=log)
            raise OdooError(f"Odoo n'arrive pas à ouvrir la base ({len(failures)} essais). {reason}")

    @staticmethod
    def http_probe_result(url, timeout=10):
        """Retourne (statut HTTP, cause) ; la cause distingue les échecs de connexion."""
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname
        if not host:
            return 0, "url"
        connect_host = host if host in {"127.0.0.1", "localhost", "::1"} else "127.0.0.1"
        connection_class = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        connection = connection_class(connect_host, parsed.port, timeout=timeout)
        try:
            path = parsed.path or "/"
            if parsed.query:
                path += f"?{parsed.query}"
            host_header = host if parsed.port in {None, 80, 443} else f"{host}:{parsed.port}"
            connection.request(
                "GET",
                path,
                headers={"Host": host_header, "User-Agent": "Odoo-Manager/readiness"},
            )
            response = connection.getresponse()
            server = response.getheader("Server") or ""
            # Le 404 de Traefik n'a pas d'en-tête Server, celui d'Odoo dit Werkzeug : tout autre serveur
            # (Microsoft-HTTPAPI de Windows, IIS, Apache...) répond à la place de Traefik sur ce port.
            if response.status == 404 and server and not server.startswith("Werkzeug"):
                return 404, "foreign"
            return response.status, ""
        except ConnectionRefusedError:
            return 0, "refused"
        except (ConnectionResetError, http.client.RemoteDisconnected):
            return 0, "reset"
        except TimeoutError:
            return 0, "timeout"
        except (OSError, http.client.HTTPException):
            return 0, "error"
        finally:
            connection.close()

    def traefik_route_failure(self, project, status, reason, url=None, problems=None):
        parsed = urllib.parse.urlsplit(url or self.project_url(project))
        host = parsed.hostname or "l'URL locale"
        port = parsed.port or TRAEFIK_DEFAULT_HTTP_PORT
        container = f"odoo-{project}"
        if reason in {"refused", "reset"}:
            name = self.traefik_container_name()
            traefik = self.container_status(name)
            return (
                f"Rien n'écoute sur le port {port} de cette machine (conteneur {name} : {traefik}). "
                f"Traefik est arrêté, ou le port {port} est occupé par un autre service "
                "(sous Windows : IIS, service HTTP « System », Skype...). Odoo, lui, fonctionne."
            )
        if reason == "foreign":
            return (
                f"Un autre programme que Traefik répond sur le port {port} de cette machine "
                "(sous Windows : IIS ou le service HTTP « System »). Arrête ce programme ou libère le port "
                f"{port}, puis relance le projet. Odoo, lui, fonctionne."
            )
        if status == 404:
            if problems is None:
                problems = self.traefik_route_problems(project, port)
            if problems:
                return f"{host} répond en HTTP 404 sur le port {port} : {'; '.join(problems)}."
            networks = self.container_network_names(container)
            network_hint = (
                f" Le conteneur n'est pas relié au réseau traefik-local (réseaux : {', '.join(networks) or 'aucun'})."
                if "traefik-local" not in networks
                else " Vérifie les labels traefik du docker-compose.yml."
            )
            return f"Traefik répond mais ne connaît pas la route {host} pour {container}.{network_hint}"
        if status in {502, 503, 504}:
            return (
                f"Traefik connaît la route {host} mais n'arrive pas à joindre {container}:8069 (HTTP {status}). "
                "Vérifie que Traefik et le projet partagent le réseau traefik-local."
            )
        if reason == "timeout":
            return (
                f"Odoo répond dans son conteneur, mais les requêtes vers {host} via Traefik dépassent le délai. "
                "Réessaie d'ouvrir le projet dans quelques secondes."
            )
        return f"Odoo répond dans son conteneur, mais {host} reste inaccessible via Traefik ({reason or status})."

    def refresh_traefik_routes(self, log=None):
        """Redémarre Traefik quand il ne voit plus les conteneurs démarrés après lui.

        Son fournisseur Docker suit les démarrages de conteneurs ; il peut cesser de les recevoir
        sans rien journaliser (constaté avec Traefik 3.6 et Docker Desktop) : toute route ajoutée
        ensuite répond 404, configuration correcte ou non. Au redémarrage, Traefik relit tous les
        conteneurs. Retourne True s'il a eu lieu.
        """
        name = self.traefik_container_name()
        if self.container_status(name) != "running":
            return False
        self.log(
            log,
            "Traefik ne connaît pas ce projet alors que sa configuration est correcte : "
            f"redémarrage de {name} pour qu'il relise les projets démarrés...",
        )
        return self.stream(self.docker("restart", name), log=log) == 0

    def traefik_route_problems(self, project, port):
        """Causes certaines d'un 404 persistant : attendre plus longtemps ne les corrigera pas."""
        instances = self.traefik_instances()
        if instances is None:
            return []
        instance = select_traefik_instance(instances, self.is_managed_traefik)
        self.use_traefik_instance(instance)
        if instance is None or not instance.running:
            return [f"aucun conteneur Traefik n'est démarré, un autre serveur web occupe le port {port}"]
        if instance.http_port and instance.http_port != port:
            return [
                f"Traefik ({instance.describe()}) n'écoute pas sur le port {port}, un autre serveur web occupe ce port"
            ]
        problems = [f"Traefik ({instance.describe()}) : {problem}" for problem in instance.compatibility_problems()]
        container = f"odoo-{project}"
        networks = self.container_network_names(container)
        if (
            networks
            and instance.on_project_network
            and not instance.host_network
            and not set(networks) & set(instance.networks)
        ):
            problems.append(
                f"{container} (réseaux : {', '.join(networks)}) ne partage aucun réseau avec {instance.name} "
                f"(réseaux : {', '.join(instance.networks)})"
            )
        missing = self.missing_traefik_middlewares(instance)
        if missing:
            problems.append(
                f"aucun conteneur ne définit les middlewares {', '.join(name + '@docker' for name in missing)} "
                "utilisés par les routes du projet (le Traefik de docker-local-tools les déclare)"
            )
        return problems

    def container_network_names(self, container):
        code, output = self.capture(
            self.docker(
                "inspect",
                "-f",
                "{{range $name, $network := .NetworkSettings.Networks}}{{$name}}|{{$network.NetworkID}};{{end}}",
                container,
            ),
            timeout=5,
        )
        if code != 0:
            return []
        return [item.split("|", 1)[0] for item in output.split(";") if item.strip()]

    def wait_project_http(self, project, max_wait=90, log=None, sleep=None):
        sleep = sleep or jobs.sleep
        url = urllib.parse.urljoin(self.project_url(project), "web/login")
        if self.runner is not None and self.http_probe is None:
            return

        waited = 0
        last_display = None
        status, reason = 0, ""
        port_repair_attempted = False
        route_diagnosed = False
        port_rechecked = False
        traefik_restarted = False
        traefik_moved = False
        problems = None
        while waited <= max_wait:
            result = self.http_probe(url) if self.http_probe else self.http_probe_result(url)
            status, reason = result if isinstance(result, tuple) else (result, "")
            port = urllib.parse.urlsplit(url).port or TRAEFIK_DEFAULT_HTTP_PORT
            display = (
                f"HTTP {status}" if status else HTTP_FAILURE_LABELS.get(reason, "HTTP indisponible").format(port=port)
            )
            if display != last_display or waited % 10 == 0:
                self.log(log, f"Vérification de l'accès Odoo via Traefik... {waited}s/{max_wait}s ({display})")
                last_display = display
            if 200 <= status < 500 and status != 404:
                return

            certain_failure = False
            if reason in {"refused", "reset"} and waited >= 4 and not port_repair_attempted:
                port_repair_attempted = True
                if not self.ensure_traefik_port_reachable(log=log, sleep=sleep):
                    # Traefik arrêté : personne ne le redémarrera pendant l'attente. S'il tourne,
                    # la redirection de Docker Desktop peut encore revenir : on continue d'attendre.
                    certain_failure = self.container_status(self.traefik_container_name()) != "running"
                    certain_failure = certain_failure or self.traefik_http_port(refresh=True) != port
            if reason == "foreign" and not traefik_moved:
                # Traefik garde les ports qu'il publie déjà : arrêté, il verra le port pris et en choisira un libre.
                traefik_moved = certain_failure = True
                instance = self.traefik_instance(refresh=True)
                if instance and instance.running and self.is_managed_traefik(instance):
                    self.log(
                        log,
                        f"Un autre programme que Traefik répond sur le port {port} de cette machine : "
                        "Traefik est redémarré sur un port libre.",
                    )
                    self.stream(self.docker("stop", instance.name), log=log)
                    self.start_traefik(log=log)
            elif status == 404 and waited >= TRAEFIK_ROUTE_DIAGNOSIS_SECONDS and not route_diagnosed:
                route_diagnosed = True
                problems = self.traefik_route_problems(project, port)
                certain_failure = bool(problems)
                if not problems and not traefik_restarted:
                    traefik_restarted = self.refresh_traefik_routes(log=log)
            if certain_failure:
                # Traefik a pu être démarré sur un autre port que celui de l'URL : une seule nouvelle détection.
                detected = urllib.parse.urljoin(self.project_url(project, refresh_traefik=True), "web/login")
                if detected != url and not port_rechecked:
                    port_rechecked = True
                    self.log(log, f"Traefik détecté sur un autre port : vérification de {detected}")
                    url = detected
                    route_diagnosed = False
                    problems = None
                    continue
                raise RuntimeError(
                    self.traefik_route_failure(project, status, reason, url=url, problems=problems)
                    + " Le navigateur n'a pas été ouvert afin d'éviter une page Bad Gateway."
                )
            sleep(2)
            waited += 2
        raise RuntimeError(
            self.traefik_route_failure(project, status, reason, url=url)
            + " Le navigateur n'a pas été ouvert afin d'éviter une page Bad Gateway."
        )

    def start_odoo_server(self, project, log=None, disable_cron=False, sleep=None):
        sleep = sleep or jobs.sleep
        container = f"odoo-{project}"
        self.block_odoo_pings(project, log=log)
        launched = False

        def launch():
            nonlocal launched
            mode = " sans workers cron" if disable_cron else ""
            self.log(log, f"Démarrage du serveur Odoo{mode} dans {container}...")
            cron_option = " --max-cron-threads=0" if disable_cron else ""
            launch_command = (
                f"rm -f {ODOO_STARTUP_STATUS}; "
                f": > {ODOO_STARTUP_LOG}; "
                f"{ODOO_CLI_FUNCTION}"
                "odoo_cli -c /home/odoo/srv/conf/odoo.conf "
                f"--logfile=/home/odoo/srv/data/odoo.log{cron_option} "
                f">> {ODOO_STARTUP_LOG} 2>&1; "
                "code=$?; "
                f"printf '%s\\n' \"$code\" > {ODOO_STARTUP_STATUS}; "
                'exit "$code"'
            )
            code = self.stream(
                self.docker(
                    "exec",
                    "-e",
                    "LOG_ATTACHMENTS=False",
                    "-d",
                    container,
                    "sh",
                    "-lc",
                    launch_command,
                ),
                log=log,
            )
            if code != 0:
                raise RuntimeError("Impossible de démarrer le serveur Odoo dans le conteneur.")
            launched = True

        state = self.odoo_server_state(container)
        for _ in range(3):
            # Docker chargé : réessayer avant de lancer un second serveur à l'aveugle.
            if state != "unknown":
                break
            sleep(2)
            state = self.odoo_server_state(container)
        if state == "running":
            self.log(log, f"Serveur Odoo déjà démarré dans {container}")
            self.wait_odoo_port(container, log=log, sleep=sleep, launch=launch)
        else:
            launch()
            self.wait_odoo_port(container, log=log, sleep=sleep)
        installed = []
        repaired = False
        while True:
            try:
                self.wait_odoo_http(container, log=log, sleep=sleep)
                return
            except OdooPagesMissing as exc:
                if repaired or not self.repair_odoo_python_packages(project, log=log):
                    self.odoo_startup_diagnostics(container, log=log)
                    raise OdooError(f"{exc} Le journal d'Odoo ci-dessus en donne la cause.") from exc
                repaired = True
            except LegacyPostgresDsnError:
                if launched:
                    self.odoo_startup_diagnostics(container, log=log)
                    raise
                self.log(log, "Relance du serveur Odoo avec le parseur PostgreSQL compatible.")
            except MissingPythonDependency as exc:
                if exc.package in installed or len(installed) >= MAX_AUTOMATIC_PYTHON_INSTALLS:
                    raise
                installed.append(exc.package)
                self.log(log, f"Un module de la base a besoin du paquet Python {exc.package}, absent ou dans une autre version.")
                self.install_python_package(project, exc.package, log=log, import_name=exc.import_name)
            self.stop_odoo_server(project, log=log, sleep=sleep)
            launch()
            self.wait_odoo_port(container, log=log, sleep=sleep)

    def restart_odoo_server_after_failure(self, project, log=None):
        """Relance Odoo sans masquer l'erreur de l'opération qui a échoué."""
        self.log(log, "Redémarrage du serveur Odoo...")
        try:
            self.start_odoo_server(project, log=log)
        except Exception as exc:
            self.log(log, f"Redémarrage du serveur Odoo impossible : {exc}")

    def stop_odoo_server(self, project, log=None, max_wait=30, sleep=None):
        sleep = sleep or jobs.sleep
        container = f"odoo-{project}"
        # État inconnu (Docker lent) : l'arrêt est tenté, une commande module ne doit pas croiser un serveur actif.
        if self.odoo_server_state(container) not in {"running", "unknown"}:
            return
        if self.odoo_is_container_command(container):
            # Tuer ce processus arrêterait tout le conteneur : il est recréé sans lancer Odoo.
            if self.detach_odoo_from_container_command(project, log=log):
                self.wait_for_container(container, log=log, sleep=sleep)
                self.wait_for_odoo_container_initialization(container, log=log, sleep=sleep)
            if self.odoo_is_container_command(container):
                raise RuntimeError(
                    "Odoo est lancé par le conteneur du projet lui-même : l'arrêter arrêterait tout le projet. "
                    f"Retire la ligne « command: » du service {container} dans les fichiers compose du projet, "
                    "puis redémarre le projet."
                )
            return
        self.log(log, f"Arrêt du serveur Odoo dans {container}...")
        code = self.stream(
            self.docker(
                "exec",
                container,
                "sh",
                "-lc",
                "pkill -TERM -f '[o]doo-bin' || pkill -TERM -f '[ /]odoo ' || true",
            ),
            log=log,
        )
        if code != 0:
            raise RuntimeError("Impossible d'arrêter le serveur Odoo avant l'opération module.")
        waited = 0
        while waited <= max_wait:
            if self.odoo_server_state(container) not in {"running", "unknown"}:
                return
            sleep(1)
            waited += 1
        raise RuntimeError("Le serveur Odoo ne s'est pas arrêté dans le délai prévu.")

    def odoo_is_container_command(self, container):
        """Vrai quand Odoo est le processus principal du conteneur : l'arrêter arrête le conteneur."""
        code, command = self.capture(
            self.docker("exec", container, "sh", "-lc", CONTAINER_MAIN_PROCESS_SCRIPT), timeout=8
        )
        return code == 0 and re.match(ODOO_SERVER_PROCESS_PATTERN, command.strip()) is not None

    def recover_odoo_container_name(self, project, service, log=None):
        """Retrouve le remplaçant qu'une recréation Compose a laissé sous son nom temporaire."""
        container = f"odoo-{project}"
        if self.container_status(container) != "absent":
            return None

        path = self.project_path(project)
        execution_path = self.command_path(self.docker(), path)
        name_pattern = rf"/[0-9a-f]{{12}}_{re.escape(container)}"
        details_format = (
            '{{.Name}}\t{{.State.Status}}\t{{index .Config.Labels "com.docker.compose.service"}}'
            '\t{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
        )
        candidates = []
        for container_id in self.compose_container_ids(path):
            code, details = self.capture(self.docker("inspect", "-f", details_format, container_id), timeout=5)
            name, *labels = details.rstrip("\n").split("\t")
            if code or len(labels) != 3 or not re.fullmatch(name_pattern, name):
                continue
            state, compose_service, working_dir = labels
            if compose_service == service and same_directory(working_dir, path, execution_path):
                candidates.append((container_id, name.lstrip("/"), state))

        if len(candidates) != 1 or candidates[0][2] not in {"created", "running"}:
            return None
        container_id, name, state = candidates[0]
        if self.stream(self.docker("rename", container_id, container), log=log) != 0:
            return None
        self.log(log, f"Conteneur Odoo récupéré après une recréation interrompue : {name} → {container}.")
        return state

    def recreate_odoo_container(self, project, service, log=None):
        removal_in_progress = False

        def capture(line):
            nonlocal removal_in_progress
            if re.search(r"removal of container [0-9a-f]+ is already in progress", str(line)):
                removal_in_progress = True
            self.log(log, line)

        code = self.stream(
            self.docker("compose", "up", "-d", "--no-deps", service),
            cwd=self.project_path(project),
            log=capture,
        )
        if code != 0 and removal_in_progress:
            self.log(log, "Docker termine la suppression de l'ancien conteneur Odoo. Recherche de son remplaçant...")
            for attempt in range(4):
                if attempt:
                    jobs.sleep(2)
                recovered_state = self.recover_odoo_container_name(project, service, log=log)
                if recovered_state == "created":
                    return self.stream(self.docker("start", f"odoo-{project}"), log=log)
                if recovered_state == "running":
                    return 0
        return code

    def detach_odoo_from_container_command(self, project, log=None):
        """Retire du compose le `command:` qui lance Odoo et recrée le conteneur Odoo sans lui.

        Le gestionnaire lance ensuite Odoo lui-même, et peut l'arrêter sans arrêter le conteneur.
        Retourne False si le compose n'a pas ce `command:`.
        """
        compose = self.compose_file(project)
        if not compose:
            return False
        try:
            content = compose.read_text(encoding="utf-8")
        except OSError:
            return False
        updated, service = remove_odoo_container_command(content, f"odoo-{project}")
        if not service:
            return False
        backup = compose.with_name(f"{compose.name}.command.bak.{time.strftime('%Y%m%d_%H%M%S')}")
        shutil.copy2(compose, backup)
        compose.write_text(updated, encoding="utf-8")
        self.log(
            log,
            f"Odoo était lancé par le conteneur lui-même (« command: » de {service} dans {compose.name}) : "
            "l'arrêter arrêtait tout le conteneur. Ligne retirée, le gestionnaire lance désormais Odoo.",
        )
        self.log(log, f"Sauvegarde: {backup}")
        self.log(log, "Recréation du conteneur Odoo (bases, filestores et code conservés)...")
        code = self.recreate_odoo_container(project, service, log=log)
        if code != 0:
            # Le conteneur d'origine tourne toujours : le compose doit continuer de le décrire.
            compose.write_text(content, encoding="utf-8")
            raise RuntimeError("Impossible de recréer le conteneur Odoo du projet.")
        return True

    def align_websocket_route(self, project, log=None, *, recreate=True):
        """Fait viser à la route Traefik de /websocket le port où Odoo sert vraiment le websocket.

        Le modèle de projet l'envoie au port gevent (8072), qu'Odoo n'ouvre qu'avec des workers.
        Sans workers, le websocket échouait (502) : messages et vues ouvertes par l'IA n'arrivaient
        qu'après rechargement de la page. Le conteneur Odoo garde les étiquettes de sa création :
        il est recréé s'il vise encore un autre port. Retourne True s'il l'a été.
        """
        compose = self.compose_file(project)
        if not compose:
            return False
        try:
            content = compose.read_text(encoding="utf-8")
        except OSError:
            return False
        route = websocket_route(content)
        if route is None:
            return False
        traefik_service, port, _index, compose_service = route
        try:
            conf_text = (self.project_path(project) / "odoo.conf").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            conf_text = ""
        expected = odoo_websocket_port(conf_text)
        if port != expected:
            backup = compose.with_name(f"{compose.name}.websocket.bak.{time.strftime('%Y%m%d_%H%M%S')}")
            try:
                shutil.copy2(compose, backup)
                compose.write_text(set_websocket_route_port(content, expected), encoding="utf-8")
            except OSError as exc:
                self.log(
                    log, f"Route du websocket non corrigée ({exc}) : les messages en direct d'Odoo resteront bloqués."
                )
                return False
            reason = (
                "Odoo tourne sans workers et sert le websocket sur ce port"
                if expected != ODOO_GEVENT_PORT
                else ("Odoo tourne avec des workers et sert le websocket sur son port gevent")
            )
            self.log(
                log,
                f"Websocket d'Odoo : la route Traefik visait le port {port} ; elle vise désormais le port {expected} "
                f"({reason}). Sauvegarde: {backup}",
            )
        if not recreate:
            return False
        container = f"odoo-{project}"
        label = f"traefik.http.services.{traefik_service}.loadbalancer.server.port"
        code, current = self.capture(
            self.docker("inspect", "-f", '{{index .Config.Labels "' + label + '"}}', container), timeout=8
        )
        current = current.strip() if code == 0 else ""
        if not current.isdigit() or int(current) == expected:
            return False
        self.log(
            log,
            "Recréation du conteneur Odoo pour appliquer la route du websocket (bases, filestores et code conservés)...",
        )
        code = self.recreate_odoo_container(project, compose_service or container, log=log)
        if code != 0:
            raise RuntimeError("Impossible de recréer le conteneur Odoo du projet pour corriger la route du websocket.")
        return True

    def pip_requirements_path(self, project):
        return self.project_path(project) / "init" / "requirements_pip.txt"

    def project_pip_requirements(self, project):
        """Contenu de init/requirements_pip.txt, affiché dans les réglages ; vide sans fichier."""
        try:
            return self.pip_requirements_path(project).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def drop_useless_pip_requirements(self, project, log=None):
        requirements = self.pip_requirements_path(project)
        lines = self.project_pip_requirements(project).splitlines()
        dropped = [pip_requirement_name(line) for line in lines if pip_requirement_name(line) in USELESS_PIP_PACKAGES]
        if not dropped:
            return
        kept = [line for line in lines if pip_requirement_name(line) not in USELESS_PIP_PACKAGES]
        requirements.write_text("".join(f"{line}\n" for line in kept), encoding="utf-8")
        for name in dict.fromkeys(dropped):
            self.log(log, f"Ligne retirée de init/requirements_pip.txt : {USELESS_PIP_PACKAGES[name]}.")

    def set_project_pip_requirements(self, project, text, log=None):
        """Enregistre la liste saisie dans les réglages, puis l'installe si le conteneur Odoo tourne.

        Un échec de pip remet l'ancienne liste : sinon chaque démarrage échouerait sur la même ligne."""
        lines = [line.rstrip() for line in str(text or "").splitlines()]
        while lines and not lines[-1]:
            lines.pop()
        for number, line in enumerate(lines, start=1):
            name = pip_requirement_name(line)
            if name == "google":
                raise ValueError(
                    f"Ligne {number} : le paquet « google » n'a rien à voir avec les outils Google. Indique le "
                    "vrai paquet : google-genai, google-auth, google-cloud-storage…"
                )
            if name in USELESS_PIP_PACKAGES:
                raise ValueError(f"Ligne {number} : {USELESS_PIP_PACKAGES[name]}. Retire cette ligne.")
        requirements = self.pip_requirements_path(project)
        previous = requirements.read_bytes() if requirements.exists() else None
        requirements.parent.mkdir(parents=True, exist_ok=True)
        requirements.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        self.log(log, "Liste des paquets Python enregistrée dans init/requirements_pip.txt.")
        if not self.is_running(f"odoo-{project}"):
            self.log(log, "Le projet est arrêté : les paquets seront installés à son prochain démarrage.")
            return
        try:
            self.install_project_pip_requirements(project, log=log)
        except RuntimeError as exc:
            if previous is None:
                requirements.unlink(missing_ok=True)
            else:
                requirements.write_bytes(previous)
            raise RuntimeError(
                "Ces paquets ne s'installent pas (version inconnue, ou incompatible avec le Python du projet) : "
                "l'ancienne liste est remise en place. Le détail est dans le journal."
            ) from exc
        self.log(log, "Paquets installés. Redémarre le projet pour qu'Odoo charge les versions changées.")

    def install_project_pip_requirements(self, project, log=None):
        self.drop_useless_pip_requirements(project, log=log)
        requirements = self.pip_requirements_path(project)
        try:
            has_requirements = any(
                line.strip() and not line.lstrip().startswith("#")
                for line in requirements.read_text(encoding="utf-8", errors="ignore").splitlines()
            )
        except FileNotFoundError:
            return
        except OSError as exc:
            raise RuntimeError(f"Impossible de lire {requirements}: {exc}") from exc
        if not has_requirements:
            return
        self.log(log, "Vérification des dépendances Python du projet...")
        # Les modèles de projet ne montent pas ce fichier au même endroit (/conf ou /home/odoo/srv/conf) :
        # la copie du fichier du projet ne dépend pas du compose.
        docker_prefix = self.docker()
        code = self.stream(
            self.docker(
                "cp",
                self.command_path(docker_prefix, requirements),
                f"odoo-{project}:{CONTAINER_PIP_REQUIREMENTS}",
            ),
            log=log,
        )
        if code != 0:
            raise RuntimeError(
                "Le fichier init/requirements_pip.txt du projet n'a pas pu être copié dans son conteneur Odoo."
            )
        code = self.stream(
            self.docker(
                "exec",
                f"odoo-{project}",
                "/home/_venv/bin/python",
                "-m",
                "pip",
                "install",
                "-r",
                CONTAINER_PIP_REQUIREMENTS,
            ),
            log=log,
        )
        if code != 0:
            raise RuntimeError("L'installation des dépendances Python du projet a échoué.")

    def record_python_requirement(self, project, package, log=None):
        """Ajoute `package` à requirements_pip.txt : persiste ce que l'auto-installation vient de
        déduire d'une erreur Odoo, pour que les prochains conteneurs l'aient sans reproduire l'échec.

        Une contrainte de version (« pyairtable<3 ») remplace la ligne du même paquet ; un nom seul
        ne touche pas une ligne existante, contrainte ou non."""
        requirements = self.pip_requirements_path(project)
        content = self.project_pip_requirements(project)
        name = pip_requirement_name

        lines = content.splitlines()
        same = [
            i
            for i, line in enumerate(lines)
            if line.strip() and not line.lstrip().startswith("#") and name(line) == name(package)
        ]
        if any(lines[i].strip() == package for i in same) or (
            same and name(package) == package.lower().replace("_", "-")
        ):
            return
        requirements.parent.mkdir(parents=True, exist_ok=True)
        if same:
            for i in same:
                lines[i] = package
            requirements.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.log(log, f"{package} noté dans init/requirements_pip.txt")
            return
        separator = "" if not content or content.endswith("\n") else "\n"
        requirements.write_text(f"{content}{separator}{package}\n", encoding="utf-8")
        self.log(log, f"{package} ajouté à init/requirements_pip.txt")

    def missing_python_modules(self, project, names):
        """Parmi `names`, ceux que l'interpréteur d'Odoo ne trouve pas."""
        names = [name for name in names if re.fullmatch(r"[\w.\-]+", name)]
        if not names:
            return []
        code, output = self.capture(
            self.docker(
                "exec",
                f"odoo-{project}",
                "sh",
                "-c",
                ODOO_PYTHON_PREFIX + 'exec "$py" -c "$0" "$@"',
                MISSING_PYTHON_MODULES_SCRIPT,
                *names,
            ),
            timeout=60,
        )
        if code != 0:
            raise RuntimeError(f"Vérification des paquets Python impossible dans odoo-{project} : {output[-300:]}")
        found = {line.strip() for line in output.splitlines() if line.strip()}
        return [name for name in names if name in found]

    def install_python_package(self, project, package, log=None, import_name=None):
        """Installe `package` pour l'interpréteur d'Odoo et le note dans init/requirements_pip.txt.

        Avec `import_name`, l'import est vérifié : une version publiée pour ce Python mais qui ne s'y
        charge pas (pyairtable 3.5.0 sous Python 3.8) est remplacée par la dernière d'une série antérieure.
        """
        # `package` peut porter une contrainte (« authlib>=1.6.12,<1.7.0 ») : pip remplace alors la version refusée.
        if not re.fullmatch(r"[A-Za-z0-9][\w.\-]*(?:[<>=!~][\w.,<>=!~*]*)?", package):
            raise ValueError(f"Nom de paquet Python invalide : {package}")
        name = re.split(r"[<>=!~]", package, maxsplit=1)[0]
        self.log(log, f"Installation du paquet Python {package} dans odoo-{project}...")
        self._pip_install(project, package, log)
        requirement = package
        for attempt in range(MAX_PYTHON_PACKAGE_DOWNGRADES + 1 if import_name else 0):
            error, version = self.python_import_error(project, import_name, name)
            if not error:
                break
            bound = older_version_bound(version)
            if not bound or attempt == MAX_PYTHON_PACKAGE_DOWNGRADES:
                raise RuntimeError(
                    f"Le paquet Python « {name} » {version} est installé mais ne se charge pas dans le "
                    f"conteneur Odoo : {error}"
                )
            requirement = f"{name}<{bound}"
            self.log(
                log,
                f"{name} {version} ne se charge pas avec le Python du conteneur ({error}). "
                f"Installation d'une version antérieure : {requirement}",
            )
            self._pip_install(project, requirement, log)
        # pip a pu remplacer un paquet fixé par Odoo (cryptography 51 sous pyOpenSSL 19 : base ne se charge plus).
        self.repair_odoo_python_packages(project, log=log)
        self.record_python_requirement(project, requirement, log=log)

    def repair_odoo_python_packages(self, project, log=None):
        """Vérifie que le module base d'Odoo se charge ; sinon installe, pour les paquets en cause, la
        version qu'Odoo prévoit dans son requirements.txt, et la note dans init/requirements_pip.txt.

        Retourne les versions installées ([] si Odoo se chargeait déjà) ; lève une erreur si rien ne répare.
        """
        applied = []
        for _ in range(MAX_ODOO_PACKAGE_REPAIRS + 1):
            code, output = self.capture(
                self.docker(
                    "exec",
                    f"odoo-{project}",
                    "sh",
                    "-c",
                    ODOO_PYTHON_PREFIX + 'cd /home/odoo/srv/server/odoo 2>/dev/null; exec "$py" -c "$0"',
                    ODOO_BASE_CHECK_SCRIPT,
                ),
                timeout=120,
            )
            lines = [line.strip() for line in output.splitlines()]
            error = next((line[len("ERROR=") :] for line in lines if line.startswith("ERROR=")), "")
            if code == 0 or not error:
                for pin in applied:
                    self.record_python_requirement(project, pin, log=log)
                return applied
            pins = [line[len("PIN=") :] for line in lines if line.startswith("PIN=")]
            pins = [pin for pin in pins if pin not in applied]
            if not pins or len(applied) >= MAX_ODOO_PACKAGE_REPAIRS:
                raise RuntimeError(
                    f"Odoo ne se charge plus dans son conteneur ({error}) et aucune version prévue par Odoo ne "
                    "corrige ce paquet. Essaie une version de Python plus récente dans les Réglages du projet."
                )
            self.log(log, f"Odoo ne se charge plus ({error}). Installation de la version prévue par Odoo : {pins[0]}")
            self._pip_install(project, pins[0], log)
            applied.append(pins[0])

    def _pip_install(self, project, requirement, log):
        lines = []

        def collect(line):
            lines.append(str(line))
            self.log(log, line)

        code = self.stream(
            self.docker(
                "exec",
                f"odoo-{project}",
                "sh",
                "-c",
                ODOO_PYTHON_PREFIX
                + '"$py" -m pip install --disable-pip-version-check "$0" || { s=$?; "$py" -V; exit $s; }',
                requirement,
            ),
            log=collect,
        )
        if code != 0:
            output = "\n".join(lines[-200:])
            python = re.search(r"Python (\d+\.\d+)", output)
            offline = re.search(r"Retrying \(|NewConnectionError|name resolution|Network is unreachable", output)
            if "No matching distribution found" in output and not offline:
                # pip n'a trouvé aucune version publiée pour ce Python (google-genai exige 3.9, Odoo 15 tourne en 3.8).
                raise RuntimeError(
                    f"Aucune version du paquet Python « {requirement} » ne fonctionne avec Python "
                    f"{python.group(1) if python else 'du conteneur'}, celui de cette version d'Odoo (ou son nom "
                    "est inexact). Le module qui l'utilise ne peut pas tourner ici : désinstalle-le de la base, ou "
                    "fais en sorte que son code se passe de ce paquet quand il est absent."
                )
            raise RuntimeError(
                f"Le paquet Python « {requirement} » n'a pas pu être installé dans le conteneur Odoo (réseau, nom de "
                "paquet différent…). Ajoute-le à init/requirements_pip.txt à la racine du projet, puis redémarre."
            )

    def python_import_error(self, project, import_name, package):
        """("", "") si `import_name` se charge dans le conteneur Odoo, sinon (erreur, version installée)."""
        code, output = self.capture(
            self.docker(
                "exec",
                f"odoo-{project}",
                "sh",
                "-c",
                ODOO_PYTHON_PREFIX + 'exec "$py" -c "$0" "$@"',
                PYTHON_IMPORT_CHECK_SCRIPT,
                import_name,
                package,
            ),
            timeout=120,
        )
        if code == 0:
            return "", ""
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        version = next((line[len("VERSION=") :] for line in lines if line.startswith("VERSION=")), "")
        error = next((line for line in reversed(lines) if not line.startswith("VERSION=")), f"code {code}")
        return error, version

    def ensure_python_dependencies(self, project, db_name, graph, log=None):
        """Installe les paquets Python déclarés par les modules installés de la base et absents du conteneur.

        Sans eux, Odoo n'ouvre pas la base : chaque page répond en erreur 500.
        Retourne les paquets installés.
        """
        installed = [line for line in self._postgres_lines(project, db_name, database_restore.INSTALLED_MODULES_SQL)]
        wanted = sorted(
            {
                dependency
                for module in installed
                for dependency in (graph.get(module) or {}).get("python_dependencies", ())
            }
        )
        missing = self.missing_python_modules(project, wanted)
        packages = []
        for name in missing:
            package = python_package_for_import(name)
            self.log(log, f"Paquet Python demandé par les modules de {db_name} et absent : {package}")
            self.install_python_package(project, package, log=log, import_name=name)
            packages.append(package)
        return packages

    def _psql(self, project, db_name, query, timeout):
        """(code, résultat) d'une requête dans une base du projet ; arrêt à la première erreur."""
        return self.capture(self.docker(*psql_arguments(project, db_name, query)), timeout=timeout, stdout_only=True)

    def _postgres_lines(self, project, db_name, query, timeout=30):
        code, output = self._psql(project, db_name, query, timeout)
        if code != 0:
            raise RuntimeError(output.strip()[-500:] or f"Requête PostgreSQL refusée sur {db_name}.")
        return [line.strip() for line in output.splitlines() if line.strip()]

    def run_postgres_sql(self, project, db_name, sql, timeout=120):
        """Exécute `sql` en superutilisateur, d'un seul bloc ; échoue à la première erreur."""
        return self._postgres_lines(project, db_name, sql, timeout=timeout)

    def odoo_database_user(self, project):
        """Rôle PostgreSQL d'Odoo (db_user de odoo.conf) : les tables du dump doivent lui appartenir."""
        try:
            content = (self.project_path(project) / "odoo.conf").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return "odoo"
        match = re.search(r"(?m)^\s*db_user\s*=\s*([^\s#;]+)", content)
        return match.group(1) if match else "odoo"

    def container_free_bytes(self, container, path):
        """Espace libre vu depuis le conteneur (dossier monté ou volume Docker), None s'il est illisible."""
        code, output = self.capture(self.docker("exec", container, "sh", "-c", f'df -Pk "{path}"'), timeout=15)
        return database_restore.parse_df_available(output) if code == 0 else None

    def docker_resources(self, refresh=False):
        """(mémoire en octets, processeurs) dont dispose Docker ; (0, 0) s'il ne répond pas."""
        key = tuple(self.docker())
        with DOCKER_RESOURCES_LOCK:
            cached = DOCKER_RESOURCES_CACHE.get(key)
        if cached and not refresh and time.monotonic() - cached[0] < DOCKER_RESOURCES_TTL_SECONDS:
            return cached[1]
        code, output = self.capture(self.docker("info", "--format", "{{.MemTotal}} {{.NCPU}}"), timeout=20)
        parts = output.split() if code == 0 else []
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            resources = int(parts[0]), int(parts[1])
            with DOCKER_RESOURCES_LOCK:
                DOCKER_RESOURCES_CACHE[key] = (time.monotonic(), resources)
            return resources
        return 0, 0

    def tune_postgres(self, project, log=None):
        """Règle le PostgreSQL du projet d'après la mémoire et les processeurs de Docker.

        Les réglages sont écrits par ALTER SYSTEM et rechargés à chaud ; la mémoire partagée exige
        un redémarrage de PostgreSQL, fait seulement quand le serveur Odoo est arrêté. Réglage
        désactivé dans les paramètres : les valeurs posées par le gestionnaire sont retirées.
        Retourne True si quelque chose a changé.
        """
        rows = self._postgres_lines(project, "postgres", POSTGRES_AUTO_SETTINGS_SQL)
        current = dict(row.split("|", 1) for row in rows if "|" in row)
        wanted = {}
        if getattr(self.settings, "tune_postgres", True):
            memory, cpus = self.docker_resources()
            wanted = performance.postgres_settings(memory, cpus, self.postgres_server_version(project))
        changes = [(name, value) for name, value in wanted.items() if current.get(name) != value]
        resets = [name for name in performance.POSTGRES_TUNED_SETTINGS if name in current and name not in wanted]
        if changes or resets:
            statements = [
                *(f"ALTER SYSTEM SET {name} = {database_restore.sql_literal(value)};" for name, value in changes),
                *(f"ALTER SYSTEM RESET {name};" for name in resets),
                "SELECT pg_reload_conf();",
            ]
            arguments = []
            for statement in statements:
                # ALTER SYSTEM refuse de s'exécuter dans une transaction : une commande -c chacun.
                arguments.extend(["-c", statement])
            code, output = self.capture(
                self.docker(
                    "exec",
                    f"postgresql-{project}",
                    "psql",
                    "-X",
                    "-q",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-U",
                    "postgres",
                    *arguments,
                ),
                timeout=30,
            )
            if code != 0:
                raise RuntimeError(output.strip()[-400:] or "Réglages PostgreSQL refusés.")
            if wanted:
                self.log(
                    log, "PostgreSQL réglé pour cet ordinateur : " + performance.describe_postgres_settings(wanted)
                )
            else:
                self.log(log, "Réglages PostgreSQL du gestionnaire retirés : valeurs par défaut rétablies.")
        pending = self._postgres_lines(project, "postgres", "SELECT count(*) FROM pg_settings WHERE pending_restart;")
        if pending and pending[0] != "0":
            if self.odoo_server_state(f"odoo-{project}") in {"running", "unknown"}:
                self.log(log, "Le nouveau cache de PostgreSQL s'appliquera au prochain démarrage du projet.")
            else:
                self.log(log, "Redémarrage de PostgreSQL pour appliquer son nouveau cache...")
                if self.stream(self.docker("restart", f"postgresql-{project}"), log=log) != 0:
                    raise RuntimeError("Redémarrage de PostgreSQL impossible.")
                self.wait_for_postgres(project, log=log)
        return bool(changes or resets)

    def postgres_server_version(self, project):
        lines = self._postgres_lines(project, "postgres", "SHOW server_version_num;")
        return int(lines[0]) if lines and lines[0].isdigit() else 0

    def create_restore_database(self, project, db_name, extensions=None, log=None):
        """Crée la base vide qui reçoit le dump, comme Odoo, avec les extensions qu'il demande.

        Les extensions sont créées par le superutilisateur : le rôle d'Odoo n'en a pas le droit
        (pgvector notamment), et sans elles psql perd les tables qui en dépendent. Chacune va dans
        le schéma que le dump lui donne ({nom: schéma}, vide pour celui par défaut).
        """
        extensions = extensions or {}
        owner = self.odoo_database_user(project)
        self.log(log, f"Création de la base vide {db_name} (propriétaire {owner})...")
        self.run_postgres_sql(project, "postgres", database_restore.create_database_sql(db_name, owner))
        for extension in database_restore.ODOO_BASE_EXTENSIONS:
            self.create_postgres_extension(project, db_name, extension, log=log, schema=extensions.get(extension))
        for extension, schema in extensions.items():
            if extension in database_restore.ODOO_BASE_EXTENSIONS:
                continue
            try:
                self.create_postgres_extension(project, db_name, extension, log=log, schema=schema)
            except RuntimeError as exc:
                # Odoo poursuivrait sans elle : seules les tables qui en dépendent manqueront.
                self.log(log, f"Attention : {exc} Les tables qui en dépendent ne seront pas restaurées.")
        try:
            # Odoo rend unaccent immuable pour l'utiliser dans ses index ; seul le superutilisateur le peut.
            self.run_postgres_sql(project, db_name, "ALTER FUNCTION unaccent(text) IMMUTABLE;")
        except RuntimeError:
            pass

    def load_database_dump(
        self,
        project,
        db_name,
        archive,
        entry,
        options="",
        log=None,
        on_post_data=None,
        post_data_sessions=1,
        post_data_options="",
        freeze=False,
    ):
        """Envoie dump.sql du ZIP à psql dans le conteneur PostgreSQL, sans rien décompresser sur disque.

        Avec `freeze` ou plusieurs sessions, clés, index et contraintes (le post-data) sont gardés de
        côté puis construits table par table une fois les données chargées, en parallèle s'il y a
        plusieurs sessions (voir database_restore.post_data_steps). `freeze` charge chaque table déjà
        figée (voir database_restore.DumpSplitter).
        Retourne le nombre d'erreurs signalées par psql (Odoo les ignore aussi).
        """
        errors = database_restore.PsqlErrors(log=log)
        total = entry.file_size
        splitter = database_restore.DumpSplitter(freeze=freeze) if post_data_sessions > 1 or freeze else None

        def progress(sent, size, step):
            if tracker.post_data:
                # Les index se construisent sur quelques Mo de texte : la barre avance alors avec le temps.
                return
            job_progress.measure(sent, size)
            if step is not None:
                self.log(
                    log,
                    f"Chargement des données... {step} % ({database_restore.format_bytes(sent)} "
                    f"sur {database_restore.format_bytes(size)})",
                )

        # Sans séparation, psql traite données et index dans la même session : leur durée
        # ne peut pas être isolée à partir du simple marqueur lu dans le dump.
        tracker = database_restore.DumpProgress(total, on_progress=progress)
        command = self.docker(
            "exec",
            "-i",
            "-e",
            f"PGOPTIONS={options}",
            f"postgresql-{project}",
            "psql",
            "-X",
            "-q",
            "-U",
            self.odoo_database_user(project),
            "-d",
            db_name,
        )

        def produce(stdin):
            database_restore.stream_dump(archive, entry, stdin.write, tracker, splitter=splitter)

        code = self.feed_process(command, produce, log=log, on_error_line=errors.add)
        if code != 0:
            raise RuntimeError(self._dump_load_failure(code, errors))
        if splitter and splitter.post_data:
            if on_post_data:
                on_post_data()
            self.run_post_data(
                project,
                db_name,
                bytes(splitter.post_data).decode("utf-8", errors="replace"),
                b"\n".join(splitter.session_settings).decode("utf-8", errors="replace"),
                sessions=post_data_sessions,
                options=post_data_options or options,
                errors=errors,
                log=log,
            )
        if errors.count > errors.LIMIT:
            self.log(log, f"... {errors.count - errors.LIMIT} autre(s) erreur(s) psql non affichée(s).")
        return errors.count

    @staticmethod
    def _dump_load_failure(code, errors):
        reason = f"code {code}" if isinstance(code, int) else code
        detail = f" Dernière erreur : {errors.lines[-1]}" if errors.lines else ""
        if code == 2:
            # psql sort en 2 quand il perd la connexion : le serveur s'est arrêté, pas le disque ni psql.
            return (
                f"Le serveur de bases de données s'est arrêté net pendant le chargement de la base (psql, {reason}).{detail} "
                "Il redémarre tout seul : attends une minute, puis relance la restauration. "
                "Si ça recommence, augmente la mémoire allouée à Docker."
            )
        return (
            f"Le chargement de la base s'est arrêté avant la fin (psql, {reason}).{detail} "
            "Vérifie l'espace disque et la mémoire allouée à Docker, puis relance la restauration."
        )

    def run_post_data(self, project, db_name, text, session_settings, sessions, options="", errors=None, log=None):
        """Construit clés, index et contraintes du dump avec `sessions` sessions psql à la fois.

        Chaque étape attend la fin de la précédente ; ses tâches partent vers la première session
        libre, les plus lourdes d'abord. Une session seule suit l'ordre du dump, table par table :
        la progression se mesure. Une erreur psql n'arrête rien, comme pendant le chargement.
        """
        started = time.monotonic()
        errors = errors or database_restore.PsqlErrors(log=log)
        statements = database_restore.split_sql_statements(text)
        if sessions > 1 and self._postgres_lines(project, db_name, database_restore.PARTITIONED_TABLES_SQL) == ["t"]:
            # Avant PostgreSQL 18, une table partitionnée refuse les clés étrangères NOT VALID.
            # L'héritage d'Odoo (ir_act_window hérite d'ir_actions) n'est pas concerné.
            sessions = 1
        if sessions > 1:
            steps = database_restore.post_data_steps(statements)
        else:
            # Seule, une session va aussi vite dans l'ordre de pg_dump : les clés étrangères y sont
            # contrôlées dès leur création, sans seconde passe.
            steps = [database_restore.PostDataStep(database_restore.ordered_post_data_tasks(statements))]
        sizes = dict(
            row.split("|", 1)
            for row in self._postgres_lines(project, db_name, database_restore.TABLE_SIZES_SQL)
            if "|" in row
        )
        for step in steps:
            for task in step.tasks:
                pages = int(sizes.get(task.table, "0") or 0) // 8192 + 1
                task.weight = pages * len(task.statements)
        total_weight = sum(task.weight for step in steps for task in step.tasks)
        self.log(
            log,
            f"Index et contraintes : {len(statements)} instruction(s), "
            + (f"{sessions} sessions PostgreSQL en parallèle." if sessions > 1 else "une session PostgreSQL."),
        )

        command = self.docker(
            "exec",
            "-i",
            "-e",
            f"PGOPTIONS={options}",
            f"postgresql-{project}",
            "psql",
            "-X",
            "-q",
            "-U",
            self.odoo_database_user(project),
            "-d",
            db_name,
        )
        control = jobs.current_control()
        pending = queue.Queue()
        condition = threading.Condition()
        state = {"finished": 0, "weight": 0, "failure": None}
        errors_lock = threading.Lock()

        def add_error(line):
            with errors_lock:
                errors.add(line)

        def work(index):
            replies = queue.Queue()
            marker = f"__odoo_manager_post_data_{index}__"
            statement_marker = f"__odoo_manager_post_data_{index}_statement__"
            # Part de la tâche en cours déjà comptée : la barre avance à chaque instruction, et la
            # fin de la tâche ajoute le reste, si bien que 100 % n'arrive qu'une fois tout construit.
            current = {"share": 0, "counted": 0}

            def on_output(line):
                if line == statement_marker:
                    with condition:
                        current["counted"] += current["share"]
                        state["weight"] += current["share"]
                        condition.notify_all()
                elif line is None or line == marker:
                    replies.put(line)

            interrupted = []

            def produce(stdin):
                stdin.write(session_settings.encode("utf-8") + b"\n")
                while True:
                    task = pending.get()
                    if task is None:
                        return
                    with condition:
                        current["share"] = task.weight // max(len(task.statements), 1)
                        current["counted"] = 0
                    script = "".join(f"{statement};\n\\echo {statement_marker}\n" for statement in task.statements)
                    stdin.write(f"{script}\\echo {marker}\n".encode())
                    stdin.flush()
                    if replies.get() is None:
                        # psql s'est arrêté au milieu de la tâche : son code de sortie dira pourquoi.
                        interrupted.append(task)
                        return
                    with condition:
                        state["finished"] += 1
                        state["weight"] += task.weight - current["counted"]
                        condition.notify_all()

            try:
                with jobs.bind_control(control):
                    code = self.feed_process(command, produce, on_error_line=add_error, on_output_line=on_output)
                failure = code if code != 0 or interrupted else None
            except BaseException as exc:
                failure = str(exc) or type(exc).__name__
            if failure is not None:
                with condition:
                    state["failure"] = state["failure"] if state["failure"] is not None else failure
                    condition.notify_all()

        workers = [
            threading.Thread(target=work, args=(index,), name="post-data", daemon=True) for index in range(sessions)
        ]
        for worker in workers:
            worker.start()
        try:
            for step in steps:
                tasks = sorted(step.tasks, key=lambda task: task.weight, reverse=True) if step.parallel else step.tasks
                target = state["finished"] + len(tasks)
                for task in tasks:
                    pending.put(task)
                while True:
                    jobs.checkpoint()
                    with condition:
                        if state["failure"] is None and state["finished"] < target:
                            condition.wait(timeout=1)
                        failure, finished, weight = state["failure"], state["finished"], state["weight"]
                    job_progress.measure(weight, total_weight)
                    if failure is not None:
                        # Un arrêt demandé l'emporte sur l'erreur de la session qu'il a interrompue.
                        jobs.checkpoint()
                        raise RuntimeError(self._dump_load_failure(failure, errors))
                    if finished >= target:
                        break
        finally:
            while not pending.empty():
                try:
                    pending.get_nowait()
                except queue.Empty:
                    break
            for _worker in workers:
                pending.put(None)
            for worker in workers:
                worker.join(timeout=30)
        elapsed = int(time.monotonic() - started)
        self.log(log, f"Index et contraintes construits en {elapsed // 60} min {elapsed % 60:02d} s.")
        return errors.count

    def restore_filestore(self, project, db_name, archive, entries, log=None):
        """Copie le filestore de l'archive dans le conteneur Odoo, en flux tar."""
        target = f"{ODOO_DATA_DIR}/filestore/{db_name}"
        total = len(entries)
        step = max(total // 10, 1)

        def on_file(index, count):
            job_progress.measure(index, count)
            if index % step == 0 or index == count:
                self.log(log, f"Copie du filestore... {index}/{count} fichier(s)")

        command = self.docker(
            "exec",
            "-i",
            "-e",
            f"TARGET={target}",
            f"odoo-{project}",
            "sh",
            "-c",
            'mkdir -p "$TARGET" && exec tar -x -m -C "$TARGET"',
        )
        lines = []
        code = self.feed_process(
            command,
            lambda stdin: database_restore.write_filestore_tar(archive, entries, stdin, on_file=on_file),
            log=log,
            on_error_line=lines.append,
        )
        if code != 0:
            raise RuntimeError(
                f"Copie du filestore ({total} fichier(s)) interrompue : {' '.join(lines)[-300:] or f'code {code}'}"
            )

    def free_space_from_restore_leftovers(self, project, log=None):
        """Après un démarrage manqué : démarre seul le conteneur Odoo pour supprimer ces restes.

        Retourne True si de la place a été libérée, donc si un nouvel essai a une chance d'aboutir.
        """
        container = f"odoo-{project}"
        status = self.container_status(container)
        if status in {"exited", "created"}:
            # `docker start` ignore la dépendance à PostgreSQL : le nettoyage n'a besoin que de ce conteneur.
            if self.capture(self.docker("start", container), timeout=60)[0] != 0:
                return False
        elif status != "running":
            return False
        return self.remove_odoo_restore_leftovers(project, log=log) > 0

    def remove_odoo_restore_leftovers(self, project, log=None):
        """Supprime du conteneur Odoo les restes d'une restauration interrompue. Retourne les octets libérés."""
        container = f"odoo-{project}"
        code, output = self.capture(
            self.docker("exec", container, "sh", "-c", ODOO_RESTORE_LEFTOVERS_SCRIPT), timeout=300
        )
        if code != 0:
            return 0
        freed = 0
        for line in output.splitlines():
            parts = line.split(" ", 2)
            if len(parts) == 3 and parts[0] == "removed" and parts[1].isdigit():
                freed += int(parts[1]) * 1024
        if freed:
            self.log(
                log,
                "Fichiers temporaires d'une ancienne restauration interrompue supprimés du conteneur Odoo "
                f"({database_restore.format_bytes(freed)} libérés).",
            )
        return freed

    def create_postgres_extension(self, project, db_name, extension, log=None, schema=None):
        """Installe une extension PostgreSQL manquante via le rôle `postgres`, superuser du conteneur.

        Certains modules (ex. pgvector pour l'IA) exigent CREATE EXTENSION, que le rôle applicatif
        `odoo` n'a délibérément pas (privilège minimal, cf. retry_docker_desktop_macos_postgres_bootstrap).
        Une fois créée, l'extension reste acquise pour cette base : plus jamais besoin d'y revenir.
        """
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", extension):
            raise ValueError(f"Nom d'extension PostgreSQL invalide : {extension}")
        if schema and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
            raise ValueError(f"Nom de schéma PostgreSQL invalide : {schema}")
        self.log(log, f"Installation de l'extension PostgreSQL {extension} (rôle postgres)...")
        code, output = self.run_create_postgres_extension(project, db_name, extension, schema=schema)
        if code != 0 and extension == "vector" and POSTGRES_EXTENSION_UNAVAILABLE_RE.search(output):
            # Projet créé avant que son modèle ne passe à l'image pgvector : l'image officielle
            # n'a pas l'extension, aucun droit ne la fera apparaître.
            self.log(log, output.strip())
            if not self.switch_postgres_to_pgvector_image(project, log=log):
                raise RuntimeError(PGVECTOR_IMAGE_REQUIRED_MESSAGE)
            code, output = self.run_create_postgres_extension(project, db_name, extension, schema=schema)
        if code != 0:
            raise RuntimeError(f"Installation de l'extension PostgreSQL {extension} impossible : {output.strip()}")
        self.log(log, f"Extension PostgreSQL {extension} installée.")

    def trust_pgvector_extension(self, project, log=None):
        """Autorise le rôle d'Odoo à créer l'extension vector dans ses bases (installation du module ai).

        Sans cela, installer l'IA depuis Odoo échoue : seul un superutilisateur peut créer une extension
        non « trusted ». Ne donne aucun autre droit au rôle d'Odoo. Sans effet si PostgreSQL n'a pas
        pgvector ou est trop ancien ; ne fait jamais échouer l'action en cours. Retourne True si modifié.
        """
        code, output = self.capture(
            self.docker("exec", "-u", "root", f"postgresql-{project}", "sh", "-c", PGVECTOR_TRUST_SCRIPT),
            timeout=20,
        )
        if code == 0 and "changed" in output:
            self.log(log, "IA d'Odoo : Odoo peut maintenant activer lui-même la recherche par similarité (pgvector).")
            return True
        if code not in {0, 3, 4}:
            self.log(
                log, f"Autorisation de pgvector pour Odoo non appliquée : {output.strip()[-300:] or f'code {code}'}"
            )
        return False

    def refresh_collation_versions(self, project, log=None):
        """Remet les bases en accord avec le tri du texte de l'image PostgreSQL actuelle.

        Une image bâtie sur un autre Debian (postgres:16 sur Debian 13 remplacée par pgvector:pg16
        sur Debian 12, ou une image mise à jour) trie le texte avec une autre version de glibc.
        PostgreSQL l'écrit alors en avertissement à chaque connexion à la base concernée, et refuse
        de créer une base depuis template1. Comme le demande PostgreSQL, les index sont reconstruits
        avec le tri actuel avant d'en enregistrer la version. Ne fait jamais échouer l'action en cours.
        Retourne les bases remises en accord.
        """
        try:
            names = self._postgres_lines(project, "postgres", COLLATION_MISMATCH_SQL)
        except RuntimeError as exc:
            if "does not exist" not in str(exc):
                self.log(log, f"Tri du texte des bases non vérifié : {exc}")
            return []
        if not names:
            return []
        self.log(
            log,
            "Le tri du texte de PostgreSQL a changé avec son image : reconstruction des index de "
            + ", ".join(names)
            + "...",
        )
        arguments = []
        for name in names:
            identifier = database_restore.sql_identifier(name)
            # REINDEX DATABASE ne vise que la base où psql est connecté, hors transaction : un -c chacun.
            arguments += [
                "-c",
                f"\\connect {identifier}",
                "-c",
                f"REINDEX DATABASE {identifier}",
                "-c",
                f"ALTER DATABASE {identifier} REFRESH COLLATION VERSION",
            ]
        code, output = self.capture(
            self.docker(
                "exec",
                f"postgresql-{project}",
                "psql",
                "-X",
                "-q",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                "postgres",
                *arguments,
            ),
            timeout=COLLATION_REFRESH_TIMEOUT,
        )
        if code != 0:
            self.log(log, f"Index des bases non reconstruits : {output.strip()[-300:] or f'code {code}'}")
            return []
        self.log(log, "Bases remises en accord avec le tri du texte de PostgreSQL : " + ", ".join(names))
        return names

    def run_create_postgres_extension(self, project, db_name, extension, schema=None):
        sql = f'CREATE EXTENSION IF NOT EXISTS "{extension}";'
        if schema:
            owner = self.odoo_database_user(project)
            sql = (
                f'CREATE SCHEMA IF NOT EXISTS "{schema}" AUTHORIZATION "{owner}"; '
                f'CREATE EXTENSION IF NOT EXISTS "{extension}" WITH SCHEMA "{schema}";'
            )
        return self.capture(
            self.docker(
                "exec",
                f"postgresql-{project}",
                "psql",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                db_name,
                "-c",
                sql,
            ),
            timeout=20,
        )

    def switch_postgres_to_pgvector_image(self, project, log=None):
        """Passe le PostgreSQL du projet sur l'image pgvector de même version et recrée son conteneur.

        Les données vivent dans un dossier monté : le nouveau conteneur les reprend telles quelles.
        Un simple redémarrage ne suffirait pas, le démarrage réutilise les conteneurs existants.
        Retourne False si le compose n'utilise pas l'image officielle sous une forme reconnue.
        """
        compose = self.compose_file(project)
        if not compose:
            return False
        try:
            content = compose.read_text(encoding="utf-8")
        except OSError:
            return False
        updated, image, service = use_pgvector_postgres_image(content)
        if not image:
            return False
        backup = compose.with_name(f"{compose.name}.pgvector.bak.{time.strftime('%Y%m%d_%H%M%S')}")
        shutil.copy2(compose, backup)
        compose.write_text(updated, encoding="utf-8")
        self.log(log, f"Image PostgreSQL remplacée par {image} dans {compose.name} (les bases sont conservées).")
        self.log(log, f"Sauvegarde: {backup}")
        code = self.stream(
            self.docker("compose", "up", "-d", "--no-deps", service), cwd=self.project_path(project), log=log
        )
        if code != 0:
            # Image introuvable ou réseau coupé : le conteneur d'origine tourne toujours, le compose
            # doit continuer de le décrire.
            compose.write_text(content, encoding="utf-8")
            raise RuntimeError(f"Impossible de recréer le conteneur PostgreSQL sur l'image {image}.")
        self.wait_for_postgres(project, log=log)
        self.trust_pgvector_extension(project, log=log)
        # L'image pgvector peut reposer sur un autre Debian que l'image officielle qu'elle remplace.
        self.refresh_collation_versions(project, log=log)
        return True

    def odoo_addons_paths(self, project):
        """Chemins des addons dans le conteneur, lus dans odoo.conf (le module base y est toujours)."""
        try:
            content = (self.project_path(project) / "odoo.conf").read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        match = re.search(r"(?m)^\s*addons_path\s*=\s*(.+)$", content)
        return [path.strip() for path in match.group(1).split(",") if path.strip()] if match else []

    def read_module_data_file(self, project, module, path, addons_paths):
        """Contenu d'un fichier de données d'un module, cherché dans les chemins des addons du conteneur."""
        if not re.fullmatch(r"\w+", module) or not re.fullmatch(r"[\w./-]+", path) or ".." in path.split("/"):
            return None
        script = 'for d in "$@"; do if [ -f "$d/$0" ]; then cat "$d/$0"; exit 0; fi; done; exit 1'
        code, output = self.capture(
            self.docker("exec", f"odoo-{project}", "sh", "-c", script, f"{module}/{path}", *addons_paths),
            timeout=30,
        )
        return output if code == 0 else None

    def adopt_conflicting_records(self, project, db_name, conflict, addons_paths=(), log=None):
        """Rattache au module les enregistrements existants qui bloquent le chargement de ses données.

        Voir odoo_manager_core/data_conflicts.py. Retourne le nombre d'identifiants XML créés.
        """
        paths = list(dict.fromkeys([*addons_paths, *self.odoo_addons_paths(project)]))
        content = self.read_module_data_file(project, conflict.module, conflict.path, paths)
        if content is None:
            self.log(log, f"Fichier {conflict.key} introuvable dans le conteneur : rapprochement impossible.")
            return 0
        model, records = data_conflicts.data_records(conflict, content)
        if not model or not records:
            return 0
        names = ", ".join(data_conflicts.sql_literal(column) for column in conflict.columns)
        types = {}
        for line in self._postgres_lines(
            project,
            db_name,
            "SELECT column_name || '|' || data_type FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name = {data_conflicts.sql_literal(conflict.table)} "
            f"AND column_name IN ({names});",
        ):
            column, _separator, data_type = line.partition("|")
            types[column] = data_type
        if set(types) != set(conflict.columns):
            return 0
        sql = data_conflicts.adoption_sql(conflict, model, records, types)
        if not sql:
            return 0
        adopted = [line for line in self.run_postgres_sql(project, db_name, sql) if "." in line]
        if adopted:
            shown = ", ".join(adopted[:6]) + (f" et {len(adopted) - 6} autre(s)" if len(adopted) > 6 else "")
            self.log(
                log, f"{len(adopted)} enregistrement(s) existant(s) rattaché(s) au module {conflict.module} : {shown}"
            )
        return len(adopted)

    def remove_orphan_report_expressions(self, project, db_name, module, log=None):
        """Supprime les expressions de rapport `balance` d'un module que sa version actuelle recrée.

        Une base créée avec une ancienne version du module porte des expressions d'agrégation sans
        identifiant XML sur les lignes du module. La version actuelle les déclare explicitement :
        Odoo ne les reconnaît pas et échoue sur l'unicité (ligne, libellé). Les supprimer laisse
        Odoo les recréer à l'identique au réessai. Seules les lignes de ce module sont touchées, et
        pas les expressions qui portent des valeurs saisies (ajustements, reports).
        """
        if not re.fullmatch(r"[a-z][a-z0-9_]*", module):
            raise ValueError(f"Nom de module invalide : {module}")
        sql = (
            "DELETE FROM account_report_expression e "
            "USING ir_model_data line_data "
            "WHERE line_data.model = 'account.report.line' AND line_data.res_id = e.report_line_id "
            f"AND line_data.module = '{module}' "
            "AND e.engine = 'aggregation' AND e.label = 'balance' "
            "AND NOT EXISTS (SELECT 1 FROM ir_model_data d "
            "WHERE d.model = 'account.report.expression' AND d.res_id = e.id) "
            "AND NOT EXISTS (SELECT 1 FROM account_report_external_value v "
            "WHERE v.target_report_expression_id = e.id) "
            "RETURNING e.id;"
        )
        code, output = self.capture(
            self.docker(
                "exec",
                f"postgresql-{project}",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                db_name,
                "-Atc",
                sql,
            ),
            timeout=30,
            stdout_only=True,
        )
        if code != 0:
            raise RuntimeError(f"Nettoyage des expressions de rapport de {module} impossible : {output.strip()}")
        removed = [line for line in output.splitlines() if line.strip().isdigit()]
        self.log(log, f"{len(removed)} expression(s) de rapport de {module} supprimée(s) : Odoo les recrée au réessai.")
        return len(removed)

    def ensure_odoo_containers_ready(self, project, log=None):
        container = f"odoo-{project}"
        postgres = f"postgresql-{project}"
        if not self.is_running(container) or not self.is_running(postgres):
            self.start_project(project, log=log)
        else:
            self.wait_for_odoo_container_initialization(container, log=log)

    def run_odoo_module_command(
        self, project, db_name, modules, option="-u", log=None, overwrite_translations=False, restart=True
    ):
        """`restart=False` laisse Odoo arrêté, même en cas d'échec : l'appelant enchaîne d'autres bases
        et le redémarre une seule fois à la fin."""
        if option not in {"-i", "-u"}:
            raise ValueError("Option module Odoo invalide.")
        container = f"odoo-{project}"
        job_progress.span("Préparation d'Odoo", share=0.12, expected=20)
        self.ensure_odoo_containers_ready(project, log=log)
        self.install_project_pip_requirements(project, log=log)
        modules = self.repair_invalid_module_links(project, modules, log=log)

        action = "installation" if option == "-i" else "mise à jour"
        extra_args = ["--i18n-overwrite"] if overwrite_translations else []
        if overwrite_translations:
            action += " avec réinitialisation des traductions"
        self.log(log, "")
        self.log(log, f"Commande Odoo ({action})")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.log(log, f"Module(s): {modules}")
        self.log(
            log, f"Équivalent: odoo -d {db_name} {option} {modules} {' '.join([*extra_args, '--stop-after-init'])}"
        )
        was_neutralized = self.database_is_neutralized(project, db_name)
        self.register_module_operations_revert(project, db_name, log=log)

        self.stop_odoo_server(project, log=log)
        odoo_arguments = [
            "odoo_cli",
            "-c",
            "/home/odoo/srv/conf/odoo.conf",
            "-d",
            db_name,
            option,
            modules,
            *extra_args,
            "--stop-after-init",
        ]
        module_log = f"/home/odoo/srv/data/odoo-manager-module-{uuid.uuid4().hex}.log"
        shell_command = (
            "set -o pipefail; "
            + ODOO_CLI_FUNCTION
            + " ".join(shlex.quote(argument) for argument in odoo_arguments)
            + f" 2>&1 | tee {shlex.quote(module_log)}; "
            + 'exit "${PIPESTATUS[0]}"'
        )
        command = self.docker(
            "exec",
            "-e",
            "LOG_ATTACHMENTS=False",
            container,
            "bash",
            "-lc",
            shell_command,
        )
        command_error = None
        command_severity_error = None
        command_error_detail = []
        traceback_chain = TracebackChain()

        def log_module_output(line):
            nonlocal command_error, command_severity_error, command_error_detail
            for part in str(line).replace("\r", "\n").splitlines():
                part = part.strip()
                if not part:
                    continue
                traceback_chain.feed(part)
                if re.search(r"\b(?:ERROR|CRITICAL)\b", part):
                    command_severity_error = part
                elif re.match(r"\d{4}-\d\d-\d\d .*\b(?:INFO|WARNING|DEBUG)\b", part):
                    command_severity_error = None
                elif command_severity_error and PYTHON_EXCEPTION_LINE_RE.search(part):
                    command_error = part
                    command_error_detail = []
                elif command_error:
                    command_error_detail.append(part)
            self.log(log, line)

        if overwrite_translations:
            label = "Réinitialisation des traductions"
        else:
            label = "Installation des modules" if option == "-i" else "Mise à jour des modules"
        job_progress.span(label, share=0.9, expected=module_command_expected_seconds(modules))
        code = None
        try:
            code = self.stream(command, log=log_module_output)
            if code != 0:
                log_code, module_output = self.capture(
                    self.docker(
                        "exec", container, "sh", "-lc", f"tail -n 400 {shlex.quote(module_log)} 2>/dev/null || true"
                    ),
                    timeout=12,
                )
                if command_error:
                    reason = (
                        f"Dernière erreur Odoo : {command_error[:350]}{self.odoo_error_detail(command_error_detail)}"
                        f"{traceback_chain.origin_of(command_error)}"
                    )
                elif command_severity_error:
                    reason = f"Dernière erreur Odoo : {command_severity_error[:350]}"
                else:
                    reason = self.odoo_command_failure_reason(module_output.splitlines() if log_code == 0 else [])
                self.log(log, f"Échec de la commande Odoo (code {code}). {reason}")
                self.log(log, f"Journal complet de cette commande dans le conteneur : {module_log}")
                if module_output:
                    self.log(log, "Dernières lignes de la commande de mise à jour Odoo:")
                    self.log(log, module_output)
                missing_file = self.missing_imported_file_reason(container, reason)
                if missing_file:
                    self.log(log, f"Odoo parle d'un import circulaire, mais un fichier manque. {missing_file}")
                    reason = missing_file
                stale_code = self.stale_module_code_reason(project, db_name, modules, reason)
                if stale_code:
                    self.log(log, f"Le champ manquant vient d'un autre module de la base. {stale_code}")
                    reason = stale_code
                raise OdooError(f"La commande Odoo a échoué avec le code {code}. {reason}")
            if option == "-i":
                requested = [name.strip() for name in modules.split(",") if name.strip()]
                names = ", ".join(data_conflicts.sql_literal(name) for name in requested)
                states = dict(
                    line.split("|", 1)
                    for line in self._postgres_lines(
                        project,
                        db_name,
                        f"SELECT name || '|' || state FROM ir_module_module WHERE name IN ({names});",
                    )
                    if "|" in line
                )
                missing = [name for name in requested if states.get(name) != "installed"]
                if missing:
                    details = ", ".join(f"{name} ({states.get(name, 'absent')})" for name in missing)
                    raise OdooError(
                        f"Odoo a terminé sans installer le ou les modules suivants : {details}. "
                        "Vérifie que leur lien dans odoo/addons pointe vers un dossier contenant __manifest__.py."
                    )
            if was_neutralized:
                self.log(log, "La base était neutralisée: nouvelle passe après l'opération module...")
                self._execute_database_neutralization(project, db_name, log=log)
        except BaseException:
            if restart:
                self.restart_odoo_server_after_failure(project, log=log)
            raise
        if not restart:
            self.log(log, "Opération module terminée.")
            return
        job_progress.span("Redémarrage d'Odoo", share=0.8, expected=20)
        self.log(log, "Redémarrage du serveur Odoo...")
        self.start_odoo_server(project, log=log)
        self.wait_project_http(project, log=log)
        self.log(log, "Opération module terminée.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def repair_invalid_module_links(self, project, modules, log=None):
        """Corrige les liens d'addons invalides et renvoie les noms techniques des modules demandés.

        Depuis Odoo 19, un seul module au nom refusé fait échouer toute installation ou mise à jour.
        Si le même dossier est déjà lié sous un nom valide, le lien invalide est un alias : il est retiré
        et la demande utilise le nom existant. Sinon, le lien est renommé sous un nom accepté par Odoo.
        Un vrai dossier ou une collision avec un autre module arrête l'opération.
        """
        addons = self.project_path(project) / "odoo" / "addons"
        try:
            all_entries = list(addons.iterdir())
        except OSError:
            all_entries = []
        entries = sorted(entry for entry in all_entries if not ODOO_MODULE_NAME_RE.match(entry.name))
        valid_links_by_source = {
            entry.resolve(): entry.name
            for entry in sorted(all_entries)
            if ODOO_MODULE_NAME_RE.match(entry.name) and any((entry / name).is_file() for name in MODULE_MANIFEST_NAMES)
        }
        blocked = []
        aliases = {}
        for entry in entries:
            # Odoo ne lit que les dossiers qui ont un manifeste : un fichier ou un dossier caché ne le gêne pas.
            if entry.name.startswith(".") or not any((entry / name).is_file() for name in MODULE_MANIFEST_NAMES):
                continue
            target = addons / odoo_module_link_name(entry.name, entry)
            try:
                canonical_name = valid_links_by_source.get(entry.resolve()) if entry.is_symlink() else None
                if canonical_name:
                    entry.unlink()
                    aliases[entry.name] = canonical_name
                    self.log(
                        log,
                        f"Lien invalide « {entry.name} » retiré : ce module est déjà relié sous « {canonical_name} ».",
                    )
                    continue
                if entry.is_symlink() and not (target.exists() or target.is_symlink()):
                    entry.rename(target)
                    aliases[entry.name] = target.name
                elif entry.is_symlink() and target.resolve() == entry.resolve():
                    entry.unlink()
                    aliases[entry.name] = target.name
                else:
                    blocked.append(entry.name)
                    continue
            except OSError:
                blocked.append(entry.name)
                continue
            self.log(log, f"Odoo refuse le nom de module « {entry.name} » : lien renommé en « {target.name} ».")
        if blocked:
            names = ", ".join(f"« {name} »" for name in blocked)
            fixes = ", ".join(f"« {odoo_module_link_name(name, addons / name)} »" for name in blocked)
            raise OdooError(
                f"Odoo refuse le nom du module {names} (dans odoo/addons) : seuls les lettres, les chiffres et « _ » "
                "sont permis, et Odoo s'arrête dessus à chaque installation ou mise à jour. Renomme ce dossier en "
                f"{fixes}, puis relance."
            )
        requested = [name.strip() for name in str(modules).split(",") if name.strip()]
        corrected = [aliases.get(name, odoo_module_link_name(name)) for name in requested]
        for before, after in zip(requested, corrected, strict=True):
            if before != after:
                self.log(log, f"Module « {before} » demandé sous le nom accepté par Odoo : « {after} ».")
        return ",".join(corrected)

    @staticmethod
    def odoo_error_detail(lines):
        """Explication qu'Odoo écrit sous une exception, par exemple sous un ParseError de vue.

        « ParseError: while parsing ….xml:3 » seul ne dit pas quoi corriger : la cause
        (« Le champ `x` n'existe pas ») est quelques lignes plus bas.
        """
        explanation = re.compile(
            r"n'existe pas|does not exist|non-existing|introuvable|not found|cannot be located|"
            r"ne peut pas être localisé|invalide|invalid|inconnu|unknown",
            re.IGNORECASE,
        )
        for line in lines[:40]:
            line = line.strip()
            if line.startswith(("View error context", "Contexte d'erreur")) or re.match(r"\d{4}-\d\d-\d\d ", line):
                break
            if explanation.search(line) and not line.startswith("<"):
                return f" - {line[:250]}"
        return ""

    def missing_imported_file_reason(self, container, reason):
        """Explication à la place de « circular import » quand le fichier importé manque au module ; "" sinon."""
        imported = partially_initialized_import(reason)
        if not imported:
            return ""
        target = shlex.quote(f"{imported['directory']}/{imported['name']}")
        code, output = self.capture(
            self.docker(
                "exec",
                container,
                "sh",
                "-c",
                f"if [ -e {target}.py ] || [ -d {target} ]; then echo present; else echo absent; fi",
            ),
            timeout=8,
        )
        # Fichier présent ou conteneur muet : un vrai import circulaire reste possible, le message d'Odoo est gardé.
        if code != 0 or (output or "").strip() != "absent":
            return ""
        return (
            f"Le module {imported['module']} demande le fichier {imported['file']}, qui manque dans son code "
            "(souvent un fichier oublié lors d'un commit ou d'une fusion de branches). Remets ce fichier dans le "
            f"module, ou retire « {imported['name']} » de {imported['init']}, puis relance."
        )

    def stale_module_code_reason(self, project, db_name, modules, reason):
        """Explication quand une vue cite un champ qu'un autre module installé a créé dans la base ; "" sinon.

        Cas typique : base copiée de la production, code local (Enterprise…) plus ancien. La vue de
        ce module enregistrée dans la base vient de la version de production et cite un champ que le
        code local ne connaît pas ; Odoo accuse pourtant le module en cours d'installation, dont la
        vue hérite du même formulaire.
        """
        field = missing_view_field(reason)
        if not field:
            return ""
        try:
            owners = self._postgres_lines(
                project,
                db_name,
                "SELECT DISTINCT d.module FROM ir_model_fields f "
                "JOIN ir_model_data d ON d.model = 'ir.model.fields' AND d.res_id = f.id "
                f"WHERE f.name = {database_restore.sql_literal(field)} ORDER BY 1;",
                timeout=15,
            )
        except (RuntimeError, OSError):
            return ""
        requested = {name.strip() for name in str(modules).split(",") if name.strip()}
        # Champ inconnu de la base (faute de frappe dans la vue) ou module relancé ici : le message d'Odoo suffit.
        if not owners or "all" in requested or requested & set(owners):
            return ""
        names = ", ".join(owners)
        label = "le module" if len(owners) == 1 else "les modules"
        return (
            f"Le champ « {field} » a été créé dans cette base par {label} {names}, mais le code de {names} "
            "présent dans ce projet ne le contient pas : ce code est plus ancien que celui qui a servi à créer "
            "la base (cas courant avec une base copiée de la production). Mets à jour le code de "
            f"{names} à la même version que la production, ou relance en mettant aussi à jour {names}."
        )

    @classmethod
    def odoo_command_failure_reason(cls, lines):
        exception = PYTHON_EXCEPTION_LINE_RE
        severity = re.compile(r"\b(?:ERROR|CRITICAL)\b")
        last_severity = None
        last_exception = None
        exception_index = None
        in_error_block = False
        traceback_chain = TracebackChain()
        for index, line in enumerate(lines):
            if not line:
                continue
            traceback_chain.feed(line.strip())
            if severity.search(line):
                last_severity = line
                in_error_block = True
            elif re.match(r"\d{4}-\d\d-\d\d .*\b(?:INFO|WARNING|DEBUG)\b", line):
                in_error_block = False
            elif in_error_block and exception.search(line):
                last_exception = line
                exception_index = index
        if last_exception:
            detail = cls.odoo_error_detail(list(lines[exception_index + 1 :]))
            return f"Dernière erreur Odoo : {last_exception[:350]}{detail}{traceback_chain.origin_of(last_exception)}"
        if last_severity:
            return f"Dernière erreur Odoo : {last_severity[:350]}"
        return "Cause non présente dans la sortie reçue. Consultez les Logs de cette tâche."

    def run_odoo_shell_script(self, project, db_name, script, failure_message, env=None, secrets=(), log=None):
        """Exécute un script `odoo shell` serveur arrêté, puis redémarre Odoo.

        Les valeurs de `secrets` sont masquées dans tout ce qui part vers le log,
        y compris la ligne de commande docker qui transporte les variables.
        """
        container = f"odoo-{project}"
        secrets = [value for value in secrets if value]

        def safe_log(line):
            text = str(line)
            for value in secrets:
                text = text.replace(value, "********")
            self.log(log, text)

        environment = ["-e", "LOG_ATTACHMENTS=False", "-e", f"ODOO_DB_NAME={db_name}"]
        for key, value in (env or {}).items():
            environment.extend(["-e", f"{key}={value}"])
        shell_command = (
            ODOO_CLI_FUNCTION + "odoo_cli shell -c /home/odoo/srv/conf/odoo.conf "
            "-d \"$ODOO_DB_NAME\" --no-http <<'ODOO_MANAGER_PY'\n"
            f"{script}ODOO_MANAGER_PY"
        )

        self.stop_odoo_server(project, log=log)
        command = self.docker("exec", *environment, container, "sh", "-lc", shell_command)
        try:
            code = self.stream(command, log=safe_log)
            if code != 0:
                self.odoo_startup_diagnostics(container, log=log)
                raise RuntimeError(f"{failure_message} (code {code}).")
        except BaseException:
            self.restart_odoo_server_after_failure(project, log=log)
            raise
        self.log(log, "Redémarrage du serveur Odoo...")
        self.start_odoo_server(project, log=log)
        self.wait_project_http(project, log=log)

    def run_odoo_regenerate_assets(self, project, db_name, log=None):
        self.ensure_odoo_containers_ready(project, log=log)
        self.log(log, "")
        self.log(log, "Régénération des assets Odoo")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        script = """attachments = env["ir.attachment"].sudo().search([("url", "=like", "/web/assets/%")])
count = len(attachments)
attachments.unlink()
env.cr.commit()
print(f"{count} bundle(s) d'assets supprimé(s), régénérés au prochain chargement d'une page.")
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            script,
            "La régénération des assets a échoué",
            log=log,
        )
        self.log(log, "Assets purgés. Recharge la page Odoo (Ctrl+Maj+R) pour les reconstruire.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def run_odoo_reset_all_translations(self, project, db_name, languages=(), log=None):
        languages = [code for code in languages if code]
        self.ensure_odoo_containers_ready(project, log=log)
        self.log(log, "")
        self.log(log, "Réinitialisation des traductions de tous les modules installés")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.log(log, "Langue(s): " + (", ".join(languages) if languages else "toutes les langues installées"))
        # Même traitement que le wizard Odoo « Langues › Mettre à jour » avec
        # « Écraser les termes existants » : termes .po seulement, sans -u all.
        script = """import os

installed = [code for code, _name in env["res.lang"].get_installed()]
languages = [code for code in os.environ.get("ODOO_LANGUAGES", "").split(",") if code] or installed
unknown = sorted(set(languages) - set(installed))
if unknown:
    raise SystemExit("Langue(s) non installée(s) dans la base : " + ", ".join(unknown))
modules = env["ir.module.module"].search([("state", "=", "installed")])
print(f"Rechargement des termes ({', '.join(languages)}) pour {len(modules)} module(s) installé(s)...")
modules._update_translations(languages, overwrite=True)
env.cr.commit()
print("Traductions réinitialisées depuis les fichiers .po.")
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            script,
            "La réinitialisation des traductions a échoué",
            env={"ODOO_LANGUAGES": ",".join(languages)},
            log=log,
        )
        self.log(log, "Traductions de tous les modules réinitialisées.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def run_odoo_reset_admin_password(self, project, db_name, password, log=None):
        if not password:
            raise ValueError("Le nouveau mot de passe administrateur est vide.")
        self.ensure_odoo_containers_ready(project, log=log)
        self.log(log, "")
        self.log(log, "Réinitialisation du mot de passe administrateur Odoo")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        script = """import os

user = env.ref("base.user_admin", raise_if_not_found=False)
if not user:
    raise SystemExit("Utilisateur administrateur base.user_admin introuvable.")
user = user.sudo()
values = {"password": os.environ["ODOO_ADMIN_PASSWORD"]}
if not user.active:
    values["active"] = True
user.write(values)
env.cr.commit()
print("Mot de passe réinitialisé pour l'identifiant : " + user.login)
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            script,
            "La réinitialisation du mot de passe administrateur a échoué",
            env={"ODOO_ADMIN_PASSWORD": password},
            secrets=(password,),
            log=log,
        )
        self.log(log, "Mot de passe administrateur réinitialisé.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def run_odoo_create_test_user(self, project, db_name, login, with_settings=False, log=None):
        """Crée ou remet à jour un utilisateur de recette, mot de passe identique à l'identifiant.

        Il reçoit le niveau le plus élevé de chaque application, sauf les Ressources humaines
        (paie, congés, recrutement, notes de frais...) et, par défaut, l'administration.
        """
        if not login:
            raise ValueError("L'identifiant de l'utilisateur de recette est vide.")
        self.ensure_odoo_containers_ready(project, log=log)
        self.log(log, "")
        self.log(log, "Création de l'utilisateur de recette")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.log(log, f"Identifiant et mot de passe: {login}")
        self.log(log, "Accès aux Paramètres: " + ("oui" if with_settings else "non"))
        # Odoo 19 regroupe les niveaux d'une application dans res.groups.privilege et
        # renomme groups_id en group_ids ; les versions précédentes passent par category_id.
        script = """import os

login = os.environ["ODOO_TEST_USER_LOGIN"]
with_settings = os.environ.get("ODOO_TEST_USER_SETTINGS") == "1"
Users = env["res.users"].sudo().with_context(active_test=False, no_reset_password=True)
Groups = env["res.groups"].sudo()
Category = env["ir.module.category"].sudo()
users_field = "group_ids" if "group_ids" in Users._fields else "groups_id"
uses_privileges = "privilege_id" in Groups._fields


def ref(xmlid):
    return env.ref(xmlid, raise_if_not_found=False)


def closure(groups):
    result = Groups.browse()
    pending = groups
    while pending:
        result |= pending
        pending = pending.mapped("implied_ids") - result
    return result


def category_of(group):
    if uses_privileges:
        return group.privilege_id.category_id
    return group.category_id


def selection_of(group):
    return group.privilege_id if uses_privileges else group.category_id


hr_root = ref("base.module_category_human_resources")
hr_categories = Category.search([("id", "child_of", hr_root.id)]) if hr_root else Category.browse()
# Les administrateurs de Documents voient tous les fichiers, bulletins de paie compris :
# le compte de recette reste au niveau utilisateur, qui respecte les droits par dossier.
sensitive_xmlids = {"documents.group_documents_manager", "documents.group_documents_system"}
xmlids = {}
for data in env["ir.model.data"].sudo().search([("model", "=", "res.groups")]):
    xmlids.setdefault(data.res_id, (data.module, data.name))


def is_sensitive(group):
    module, name = xmlids.get(group.id, ("", ""))
    if module + "." + name in sensitive_xmlids:
        return True
    if module == "hr" or "payroll" in module:
        return True
    if module.startswith("hr_") and not module.startswith("hr_timesheet"):
        return True
    return bool(category_of(group) & hr_categories)


def is_hidden(group):
    category = category_of(group)
    while category:
        if "visible" in category._fields and not category.visible:
            return True
        category = category.parent_id
    return False


admin_groups = Groups.browse([g.id for g in (ref("base.group_erp_manager"), ref("base.group_system")) if g])
# Options activées dans les Paramètres (ex. « Afficher le PDF de la fiche de paie ») : tout
# utilisateur interne les reçoit déjà, elles ne donnent accès à aucune donnée.
baseline = closure(ref("base.group_user"))
user_type = ref("base.module_category_user_type")
candidates = Groups.search([("share", "=", False)])
allowed = Groups.browse()
excluded = Groups.browse()
for group in candidates:
    if not selection_of(group) or (user_type and category_of(group) == user_type) or is_hidden(group):
        continue
    implied = closure(group) - baseline
    if implied.filtered(is_sensitive):
        excluded |= group
    elif implied & admin_groups:
        continue
    else:
        allowed |= group

# Dans chaque application, seul le niveau le plus élevé est donné : il inclut les autres.
granted = Groups.browse()
for selection in allowed.mapped(lambda group: selection_of(group)):
    levels = allowed.filtered(lambda group: selection_of(group) == selection)
    for group in levels:
        others = levels - group
        if not any(group in closure(other) - other for other in others):
            granted |= group
granted |= ref("base.group_user")
if with_settings and ref("base.group_system"):
    granted |= ref("base.group_system")

leaked = (closure(granted) - baseline).filtered(is_sensitive)
if leaked:
    raise SystemExit("Droits sensibles accordés par erreur, rien n'est enregistré : " + ", ".join(leaked.mapped("full_name")))

protected = Users.browse([user.id for user in (ref("base.user_root"), ref("base.user_admin")) if user])
user = Users.search([("login", "=", login)], limit=1)
if user & protected:
    raise SystemExit("L'identifiant " + login + " est celui de l'administrateur : choisis-en un autre.")

admin = ref("base.user_admin") or env.user
companies = env["res.company"].sudo().search([])
values = {
    "password": login,
    "active": True,
    users_field: [(6, 0, granted.ids)],
    "company_ids": [(6, 0, companies.ids)],
    "company_id": (admin.company_id or companies[:1]).id,
}
if user:
    user.write(values)
    print("Utilisateur existant mis à jour : " + login)
else:
    values.update({"name": "Utilisateur de recette (" + login + ")", "login": login, "lang": admin.lang, "tz": admin.tz})
    user = Users.create(values)
    print("Utilisateur créé : " + login)
# Sans adresse, Odoo refuse d'écrire dans l'historique (créer une facture, poster une note).
if not user.email:
    user.email = login if "@" in login else login + "@example.com"
env.cr.commit()

print("Droits accordés :")
for name in sorted(granted.mapped("full_name")):
    print("  + " + name)
if excluded:
    print("Droits non accordés (ressources humaines, paie, données personnelles) :")
    for name in sorted(excluded.mapped("full_name")):
        print("  - " + name)
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            script,
            "La création de l'utilisateur de recette a échoué",
            env={"ODOO_TEST_USER_LOGIN": login, "ODOO_TEST_USER_SETTINGS": "1" if with_settings else "0"},
            log=log,
        )
        self.log(log, f"Utilisateur de recette prêt : identifiant {login}, mot de passe {login}.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def block_odoo_pings(self, project, log=None):
        """Ajoute à odoo.conf une adresse morte pour le contrat Odoo : aucune base ne contacte plus odoo.com.

        Lu au démarrage d'Odoo ; une valeur déjà présente est gardée.
        """
        config = self.project_path(project) / "odoo.conf"
        try:
            content = config.read_text(encoding="utf-8")
        except OSError:
            return
        if re.search(r"(?m)^\s*publisher_warranty_url\s*=", content):
            return
        updated, count = re.subn(
            r"(?m)^\[options\][^\n]*\n", lambda m: m.group(0) + PUBLISHER_WARRANTY_OFF + "\n", content, count=1
        )
        if not count:
            return
        try:
            config.write_text(updated, encoding="utf-8")
        except OSError as exc:
            self.log(log, f"Contact avec odoo.com non coupé ({exc}).")
            return
        self.log(log, "Contact avec odoo.com coupé dans odoo.conf (aucune base n'envoie plus d'informations).")

    def run_odoo_fix_expired_database(self, project, db_name, log=None):
        """Repousse la date d'expiration et coupe la tâche qui la redemande aux serveurs d'Odoo.

        Les autres bases du projet sont corrigées au passage : Odoo redémarre après.
        """
        self.ensure_odoo_containers_ready(project, log=log)
        self.log(log, "")
        self.log(log, "Correction d'une base expirée")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.align_database_urls(project, log=log)
        # La tâche planifiée « Publisher: Update Notification » interroge odoo.com chaque
        # semaine et réécrit database.expiration_date : la date seule ne tiendrait pas.
        script = f"""import datetime

from odoo import fields

ICP = env["ir.config_parameter"].sudo()
# Odoo 20 remplace get_param/set_param par des accesseurs typés.
get_param = getattr(ICP, "get_str", None) or ICP.get_param
set_param = getattr(ICP, "set_str", None) or ICP.set_param
previous = get_param("database.expiration_date") or ""
expiration = fields.Datetime.now() + datetime.timedelta(days={DATABASE_EXPIRATION_DAYS})
try:
    current = fields.Datetime.to_datetime(previous)
except ValueError:
    current = None
if current and current > expiration:
    print("Date d'expiration conservée, déjà plus lointaine : " + previous)
else:
    expiration = fields.Datetime.to_string(expiration)
    set_param("database.expiration_date", expiration)
    print("Date d'expiration : " + (previous or "aucune") + " -> " + expiration)

Cron = env["ir.cron"].sudo().with_context(active_test=False)
crons = Cron.search([("model_id.model", "=", "publisher_warranty.contract")])
legacy = env.ref("mail.ir_cron_module_update_notification", raise_if_not_found=False)
if legacy:
    crons |= legacy.sudo()
active = crons.filtered("active")
if active:
    active.write({{"active": False}})
if crons:
    print(f"Contact avec les serveurs d'Odoo désactivé ({{len(active)}} tâche(s) arrêtée(s) sur {{len(crons)}}).")
else:
    print("Aucune tâche de contact avec les serveurs d'Odoo dans cette base.")
env.cr.commit()
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            script,
            "La correction de la base expirée a échoué",
            log=log,
        )
        self.log(log, "Base corrigée. Recharge la page Odoo pour faire disparaître le message d'expiration.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def pending_module_operations(self, project, db_name):
        """Modules en attente d'installation, de mise à jour ou de suppression ; None si illisible."""
        code, output = self.capture(
            self.docker(
                "exec",
                f"postgresql-{project}",
                "psql",
                "-X",
                "-U",
                "postgres",
                "-d",
                db_name,
                "-Atc",
                f"select name from ir_module_module where state in {PENDING_MODULE_STATES_SQL} order by name;",
            ),
            timeout=20,
            stdout_only=True,
        )
        if code != 0:
            return None
        return {line.strip() for line in output.splitlines() if line.strip()}

    def register_module_operations_revert(self, project, db_name, log=None):
        """À l'arrêt de l'action, remet dans leur état précédent les modules qu'elle a laissés en attente.

        Odoo valide chaque module traité : ceux-là restent modifiés. Les opérations qui
        attendaient déjà avant l'action ne sont pas touchées.
        """
        if jobs.current_control() is None:
            return
        before = self.pending_module_operations(project, db_name)
        if before is None:
            self.log(log, f"États des modules de {db_name} illisibles : pas de remise en état possible en cas d'arrêt.")
            return
        jobs.on_cancel(
            f"remise en état des modules laissés en attente dans {db_name}",
            lambda: self.reset_pending_module_operations(project, db_name, before, log=log),
        )

    def reset_pending_module_operations(self, project, db_name, keep=(), log=None):
        excluded = ",".join(database_restore.sql_literal(name) for name in sorted(keep))
        condition = f"state in {PENDING_MODULE_STATES_SQL}" + (f" and name not in ({excluded})" if excluded else "")
        query = (
            "update ir_module_module "
            "set state = case when state = 'to install' then 'uninstalled' else 'installed' end "
            f"where {condition} returning name || ' -> ' || state;"
        )
        code, output = self.capture(
            self.docker(
                "exec",
                f"postgresql-{project}",
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-U",
                "postgres",
                "-d",
                db_name,
                "-Atc",
                query,
            ),
            timeout=60,
            stdout_only=True,
        )
        if code != 0:
            raise RuntimeError(output or f"Remise en état des modules de {db_name} impossible.")
        changed = [line.strip() for line in output.splitlines() if "->" in line]
        if changed:
            self.log(log, "Modules remis dans leur état précédent : " + ", ".join(changed))
        else:
            self.log(log, "Aucun module laissé en attente par l'action.")

    def register_start_revert(self, project, path, log=None):
        """À l'arrêt de l'action, remet le projet dans l'état où elle l'a trouvé."""
        if jobs.current_control() is None:
            return
        container = f"odoo-{project}"
        statuses = (self.container_status(container), self.container_status(f"postgresql-{project}"))
        if any(status != "running" for status in statuses):
            jobs.on_cancel(
                f"arrêt des conteneurs de {project} démarrés par cette action",
                lambda: self.stream(self.docker("compose", "stop"), cwd=path, log=log),
            )
        elif self.odoo_server_state(container) != "running":
            jobs.on_cancel(
                f"arrêt du serveur Odoo de {project} lancé par cette action",
                lambda: self.stop_odoo_server(project, log=log),
            )

    def run_odoo_uninstall_command(self, project, db_name, modules, log=None):
        self.ensure_odoo_containers_ready(project, log=log)
        self.register_module_operations_revert(project, db_name, log=log)

        self.log(log, "")
        self.log(log, "Commande Odoo (désinstallation)")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.log(log, f"Module(s): {modules}")

        uninstall_script = """import os

module_names = [name.strip() for name in os.environ.get("MODULE_NAMES", "").split(",") if name.strip()]
if not module_names:
    raise SystemExit("Aucun module fourni.")

modules = env["ir.module.module"].search([("name", "in", module_names)])
found = set(modules.mapped("name"))
missing = sorted(set(module_names) - found)
if missing:
    print("Module(s) introuvable(s): " + ", ".join(missing))

installed = modules.filtered(lambda module: module.state == "installed")
skipped = modules - installed
if skipped:
    print("Module(s) ignoré(s) car non installé(s): " + ", ".join(skipped.mapped("name")))

if not installed:
    raise SystemExit("Aucun module installé à désinstaller.")

print("Désinstallation: " + ", ".join(installed.mapped("name")))
installed.button_immediate_uninstall()
env.cr.commit()
print("Désinstallation terminée.")
"""
        self.run_odoo_shell_script(
            project,
            db_name,
            uninstall_script,
            "La désinstallation Odoo a échoué",
            env={"MODULE_NAMES": modules},
            log=log,
        )
        self.log(log, "Désinstallation terminée.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def _database_scalar(self, project, db_name, query, timeout=20):
        return "\n".join(self._postgres_lines(project, db_name, query, timeout=timeout))

    def database_is_neutralized(self, project, db_name):
        value = self._database_scalar(
            project,
            db_name,
            "SELECT COALESCE((SELECT value FROM ir_config_parameter WHERE key = 'database.is_neutralized' LIMIT 1), '');",
        )
        return value.lower() in {"1", "true", "t", "yes"}

    def verify_database_neutralization(self, project, db_name, log=None):
        core_status = self._database_scalar(
            project,
            db_name,
            """
SELECT COALESCE((SELECT value FROM ir_config_parameter WHERE key = 'database.is_neutralized' LIMIT 1), ''),
       (SELECT count(*) FROM ir_cron
         WHERE active
           AND id NOT IN (
               SELECT res_id FROM ir_model_data
                WHERE model = 'ir.cron' AND module = 'base' AND name = 'autovacuum_job'
           )),
       (SELECT count(*) FROM ir_mail_server
         WHERE active AND COALESCE(smtp_host, '') NOT IN ('invalid', 'mailpit'));
""".strip(),
        )
        parts = core_status.split("|")
        if len(parts) != 3:
            raise RuntimeError("Réponse PostgreSQL illisible pendant le contrôle de neutralisation.")
        flag, active_crons, usable_outgoing_servers = parts
        if flag.lower() not in {"1", "true", "t", "yes"}:
            raise RuntimeError("Odoo n'a pas marqué la base comme neutralisée.")
        if active_crons != "0":
            raise RuntimeError(f"{active_crons} cron(s) métier sont encore actifs.")
        if usable_outgoing_servers != "0":
            raise RuntimeError(f"{usable_outgoing_servers} serveur(s) sortant(s) exploitable(s) sont encore actifs.")

        fetchmail_table = self._database_scalar(
            project,
            db_name,
            "SELECT CASE WHEN to_regclass('public.fetchmail_server') IS NULL THEN 'absent' ELSE 'present' END;",
        )
        active_incoming_servers = "0"
        if fetchmail_table == "present":
            active_incoming_servers = self._database_scalar(
                project,
                db_name,
                "SELECT count(*) FROM fetchmail_server WHERE active;",
            )
            if active_incoming_servers != "0":
                raise RuntimeError(f"{active_incoming_servers} serveur(s) entrant(s) sont encore actifs.")

        # Odoo saute sans rien dire le script d'un module dont le code manque au projet : la
        # synchronisation bancaire est donc contrôlée ici, quelle que soit la version.
        bank_tables = self._database_scalar(
            project,
            db_name,
            "SELECT (to_regclass('public.account_online_link') IS NOT NULL)::int || '|' "
            "|| (to_regclass('public.online_bank_statement_provider') IS NOT NULL)::int;",
        ).split("|")
        bank_checks = (
            ("account_online_link WHERE client_id IS DISTINCT FROM 'duplicate'", "lien(s) Odoo"),
            ("online_bank_statement_provider WHERE active", "fournisseur(s) OCA"),
        )
        for present, (source, label) in zip(bank_tables, bank_checks, strict=False):
            if present != "1":
                continue
            active_bank_syncs = self._database_scalar(project, db_name, f"SELECT count(*) FROM {source};")
            if active_bank_syncs != "0":
                raise RuntimeError(
                    f"Synchronisation bancaire encore active : {active_bank_syncs} {label} relié(s) à la banque."
                )

        self.log(log, "Contrôles de neutralisation validés:")
        self.log(log, "- base marquée comme neutralisée")
        self.log(log, "- 0 cron métier actif (seul l'autovacuum Odoo peut rester actif)")
        self.log(log, "- 0 serveur de messagerie sortant exploitable (e-mails capturés par Mailpit s'il est démarré)")
        self.log(log, f"- {active_incoming_servers} serveur de messagerie entrant actif")
        self.log(log, "- 0 synchronisation bancaire active")

    @staticmethod
    def _neutralization_shell_command():
        neutralize_script = """try:
    from odoo.modules.neutralize import neutralize_database
except ImportError:
    print("ODOO_MANAGER_NEUTRALIZATION_MODE=partial")
    # Odoo 15 ne fournit pas encore le moteur modulaire de neutralisation.
    autovacuum = env.ref("base.autovacuum_job", raise_if_not_found=False)
    crons = env["ir.cron"].search([])
    if autovacuum:
        crons -= autovacuum
    # Odoo 15 : ir.cron.write() sur un jeu vide exécute `WHERE id IN ()` et échoue en SQL.
    if crons:
        crons.write({"active": False})

    outgoing = env["ir.mail_server"].search([])
    if outgoing:
        outgoing.write({"active": False})
    dummy = env["ir.mail_server"].search([
        ("name", "=", "neutralization - disable emails"),
    ], limit=1)
    values = {
        "name": "neutralization - disable emails",
        "smtp_host": "invalid",
        "smtp_port": 1025,
        "smtp_encryption": "none",
        "smtp_authentication": "login",
        "active": True,
    }
    if dummy:
        dummy.write(values)
    else:
        env["ir.mail_server"].create(values)

    if "fetchmail.server" in env.registry:
        fetchmail_servers = env["fetchmail.server"].search([])
        if fetchmail_servers:
            fetchmail_servers.write({"active": False})
    env["ir.config_parameter"].sudo().set_param("database.is_neutralized", "true")
else:
    print("ODOO_MANAGER_NEUTRALIZATION_MODE=native")
    neutralize_database(env.cr)
    # Odoo saute sans rien dire le script d'un module installé dont il ne trouve pas le code.
    try:
        from odoo.modules.module import get_module_path
        from odoo.modules.neutralize import get_installed_modules
        skipped = [name for name in get_installed_modules(env.cr) if not get_module_path(name, display_warning=False)]
    except Exception:
        skipped = []
    print("ODOO_MANAGER_NEUTRALIZATION_SKIPPED=" + ",".join(sorted(skipped)))

# Le SQL natif insère un SMTP factice à chaque passe, et les passes précédentes en ont
# parfois archivé : les archivés comptent aussi. N'en conserver qu'un rend l'action réellement
# idempotente sans supprimer de serveur métier ; le plus récent actif est gardé.
dummies = env["ir.mail_server"].with_context(active_test=False).search([
    ("name", "=", "neutralization - disable emails"),
    ("smtp_host", "in", ("invalid", "mailpit")),
], order="active desc, id desc")
if len(dummies) > 1:
    dummies[1:].unlink()
# Le SMTP factice écoute déjà sur 1025, le port de Mailpit : les e-mails y sont capturés
# quand le conteneur mailpit tourne sur le réseau traefik-local, et échouent sinon.
if dummies:
    dummies[:1].write({"smtp_host": "mailpit", "active": True})

env.cr.commit()
print("ODOO_MANAGER_NEUTRALIZATION_DONE")
"""
        return (
            ODOO_CLI_FUNCTION + "odoo_cli shell -c /home/odoo/srv/conf/odoo.conf "
            "-d \"$ODOO_DB_NAME\" --no-http <<'ODOO_MANAGER_PY'\n"
            f"{neutralize_script}ODOO_MANAGER_PY"
        )

    def _execute_database_neutralization(self, project, db_name, log=None):
        container = f"odoo-{project}"
        command = self.docker(
            "exec",
            "-e",
            "LOG_ATTACHMENTS=False",
            "-e",
            f"ODOO_DB_NAME={db_name}",
            container,
            "sh",
            "-lc",
            self._neutralization_shell_command(),
        )
        mode = None
        skipped = []

        def capture(line):
            nonlocal mode
            value = str(line).strip()
            if value in {"ODOO_MANAGER_NEUTRALIZATION_MODE=partial", "ODOO_MANAGER_NEUTRALIZATION_MODE=native"}:
                mode = value.rsplit("=", 1)[1]
            if value.startswith("ODOO_MANAGER_NEUTRALIZATION_SKIPPED="):
                skipped.extend(name for name in value.split("=", 1)[1].split(",") if name)
                return
            self.log(log, line)

        code = self.stream(command, log=capture)
        if code != 0:
            self.odoo_startup_diagnostics(container, log=log)
            raise RuntimeError(
                "La neutralisation Odoo a échoué. La base ne doit pas être considérée comme neutralisée."
            )
        # Odoo 12 à 15 n'ont pas de script pour la banque, les modules OCA non plus à aucune version.
        self.run_postgres_sql(project, db_name, database_restore.BANK_SYNC_NEUTRALIZATION_SQL)
        self.verify_database_neutralization(project, db_name, log=log)
        self.report_remaining_external_access(project, db_name, skipped, log=log)
        return mode

    def report_remaining_external_access(self, project, db_name, skipped_modules=(), log=None):
        """Signale, sans les effacer, les accès à des services extérieurs que la neutralisation n'a pas
        coupés : vider un champ qu'on ne connaît pas peut casser le module qui s'en sert."""
        skipped_modules = list(skipped_modules)
        if skipped_modules:
            shown = ", ".join(skipped_modules[:10]) + (
                f" et {len(skipped_modules) - 10} autre(s)" if len(skipped_modules) > 10 else ""
            )
            self.log(
                log,
                f"- À vérifier : {len(skipped_modules)} module(s) installé(s) dans la base sans leur code dans le "
                f"projet ({shown}). Odoo n'a pas pu couper leurs connexions éventuelles.",
            )
        try:
            columns = self._postgres_lines(project, db_name, database_restore.REMAINING_EXTERNAL_ACCESS_SQL, timeout=120)
            parameters = self._postgres_lines(project, db_name, database_restore.REMAINING_EXTERNAL_PARAMETERS_SQL)
        except RuntimeError as exc:
            self.log(log, f"- Recherche des accès à des services extérieurs impossible : {exc}")
            return
        found = [line.split("|") for line in columns]
        if not found and not parameters:
            self.log(log, "- Aucun jeton, clé ou mot de passe d'un service extérieur repéré dans la base")
            return
        self.log(
            log,
            "- À vérifier avant les essais : jetons, clés ou mots de passe de services extérieurs encore remplis "
            "(laissés tels quels, ils peuvent faire appeler les vrais services) :",
        )
        for table, column, count in found:
            self.log(log, f"    {table}.{column} : {count} fiche(s)")
        for key in parameters:
            self.log(log, f"    paramètre système {key}")

    def run_odoo_neutralize_command(self, project, db_name, log=None):
        container = f"odoo-{project}"
        postgres = f"postgresql-{project}"
        if not self.is_running(container) or not self.is_running(postgres):
            raise RuntimeError("Les conteneurs Odoo et PostgreSQL doivent être démarrés pour neutraliser la base.")
        self.wait_for_odoo_container_initialization(container, log=log)

        self.log(log, "")
        self.log(log, "Neutralisation de la base Odoo")
        self.log(log, f"Projet: {project}")
        self.log(log, f"Base: {db_name}")
        self.log(log, "Arrêt préalable du serveur pour empêcher l'exécution concurrente d'un cron.")

        self.stop_odoo_server(project, log=log)
        try:
            mode = self._execute_database_neutralization(project, db_name, log=log)
        except BaseException:
            self.restart_odoo_server_after_failure(project, log=log)
            raise
        self.log(log, "Redémarrage du serveur Odoo...")
        try:
            self.start_odoo_server(project, log=log)
            self.wait_project_http(project, log=log)
        except Exception as exc:
            raise NeutralizationRestartError(mode, str(exc)) from exc
        self.log(log, "Neutralisation terminée et contrôlée.")
        self.log(log, f"URL Odoo: {self.project_url(project)}")
        return mode

    def start_project_containers(self, project, log=None):
        """Démarre les conteneurs du projet, prêts à recevoir le serveur Odoo, sans lancer ce dernier."""
        path = self.project_path(project)
        compose = self.compose_file(project)
        if not compose:
            raise RuntimeError(f"Projet introuvable ou sans fichier compose: {project}")
        container = f"odoo-{project}"
        self.recover_odoo_container_name(project, container, log=log)
        self.register_start_revert(project, path, log=log)
        # Le conteneur installe init/requirements_pip.txt à son démarrage : nettoyé avant.
        self.drop_useless_pip_requirements(project, log=log)
        self.fix_macos_localtime_mount(compose, log=log)
        self.fix_postgres_healthcheck_start_period(compose, log=log)
        self.align_websocket_route(project, log=log, recreate=False)
        self.start_traefik(log=log)
        self.log(log, f"Démarrage du projet {project}...")
        try:
            self.compose_up_project(project, path, log=log)
        except RuntimeError:
            # Disque saturé par les restes d'une restauration interrompue : PostgreSQL ne démarre
            # plus, et le nettoyage prévu après le démarrage n'aurait jamais lieu.
            if not self.free_space_from_restore_leftovers(project, log=log):
                raise
            self.log(log, "Nouvel essai de démarrage après le nettoyage...")
            self.compose_up_project(project, path, log=log)
        self.recover_odoo_container_name(project, container, log=log)
        self.detach_odoo_from_container_command(project, log=log)
        self.align_websocket_route(project, log=log)
        self.wait_for_container(container, log=log)
        self.wait_for_odoo_container_initialization(container, log=log)
        self.remove_odoo_restore_leftovers(project, log=log)
        try:
            self.tune_postgres(project, log=log)
        except RuntimeError as exc:
            # Un projet doit démarrer même avec les réglages d'origine de PostgreSQL.
            self.log(log, f"Réglages PostgreSQL non appliqués : {exc}")
        self.trust_pgvector_extension(project, log=log)
        self.refresh_collation_versions(project, log=log)
        self.align_database_urls(project, log=log)

    def align_database_urls(self, project, log=None):
        """Fait pointer les liens des bases (e-mails, portail, PDF) vers l'adresse locale du projet.

        Les bases restaurées par les versions précédentes gardent http://localhost:8069, injoignable :
        l'invitation au portail menait nulle part. Toutes les bases sont vues en une seule commande,
        avant le démarrage d'Odoo qui garde ces paramètres en mémoire. Ne fait jamais échouer le démarrage.
        """
        base_url = self.project_url(project).rstrip("/")
        try:
            names = self._postgres_lines(
                project,
                "postgres",
                "select datname from pg_database where not datistemplate and datname <> 'postgres' order by datname;",
            )
            if not names:
                return
            sql = database_restore.local_urls_sql(base_url)
            arguments = []
            for name in names:
                arguments += ["-c", f"\\connect {database_restore.sql_identifier(name)}", "-c", sql]
            code, output = self.capture(
                self.docker(
                    "exec",
                    f"postgresql-{project}",
                    "psql",
                    "-X",
                    "-q",
                    "-At",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    *arguments,
                ),
                timeout=60,
                stdout_only=True,
            )
        except (OSError, RuntimeError) as exc:
            self.log(log, f"Liens des bases non vérifiés : {exc}")
            return
        if code != 0:
            self.log(log, f"Liens des bases non vérifiés : {output.strip()[-300:]}")
            return
        rows = [line.split("|", 1) for line in output.splitlines() if "|" in line and line.split("|", 1)[0] in names]
        for name in sorted({name for name, key in rows if key != "database.expiration_date"}):
            self.log(log, f"Liens de la base {name} (e-mails, portail, PDF) dirigés vers {base_url}")
        for name in sorted({name for name, key in rows if key == "database.expiration_date"}):
            self.log(log, f"Base {name} : avertissement d'abonnement Odoo retiré (date repoussée d'un an)")

    def start_project(self, project, log=None):
        self.start_project_containers(project, log=log)
        self.start_odoo_server(project, log=log)
        self.wait_project_http(project, log=log)
        self.log(log, "")
        self.log(log, f"Projet démarré: {project}")
        self.log(log, f"URL Odoo: {self.project_url(project)}")

    def stop_project(self, project, log=None):
        path = self.project_path(project)
        if not self.compose_file(project):
            raise RuntimeError(f"Projet introuvable ou sans fichier compose: {project}")
        self.log(log, f"Arrêt du projet {project}")
        code = self.stream(self.docker("compose", "stop"), cwd=path, log=log)
        if code != 0:
            raise RuntimeError("Impossible d'arrêter Docker Compose proprement.")
        self.log(log, f"Projet arrêté: {project}")

    def update_project(self, project, log=None):
        path = self.project_path(project)
        compose = self.compose_file(project)
        if not compose:
            raise RuntimeError(f"Projet introuvable ou sans fichier compose: {project}")
        self.fix_macos_localtime_mount(compose, log=log)
        self.log(log, "")
        self.log(log, f"Mise à jour du projet {project}")
        if (path / ".git").exists():
            self.log(log, "Git pull...")
            # Un git pull interrompu laisse des verrous et un index à moitié écrit : il va à son terme.
            with jobs.protected("git pull du projet"):
                code = self.stream(self.git("pull", "--ff-only"), cwd=path, log=log)
            if code != 0:
                raise RuntimeError(f"Git pull impossible pour {project}.")
        else:
            self.log(log, "Pas de dépôt Git dans ce projet.")

        container = f"odoo-{project}"
        odoo_was_serving = self.odoo_server_state(container) == "running"

        self.log(log, "Docker pull...")
        code = self.stream(self.docker("compose", "pull"), cwd=path, log=log)
        if code != 0:
            raise RuntimeError(f"Docker pull impossible pour {project}.")
        python_version = self.project_python_version(project)
        if python_version:
            # Compose ignore l'image locale : la base est récupérée puis l'image reconstruite dessus.
            base_image = self.odoo_base_image(project)
            if self.stream(self.docker("pull", base_image), cwd=path, log=log) != 0:
                raise RuntimeError(f"Docker pull impossible pour {project}.")
            self.build_python_image(project, base_image, python_version, log=log)

        self.log(log, "Redémarrage compose...")
        self.compose_up_project(project, path, log=log, recreate_changed=True)
        # Un conteneur PostgreSQL recréé sur une nouvelle image a perdu cette autorisation, et la
        # nouvelle image peut trier le texte autrement.
        self.trust_pgvector_extension(project, log=log)
        self.refresh_collation_versions(project, log=log)
        self.restart_odoo_if_it_was_serving(project, odoo_was_serving, log=log)
        self.log(log, f"Mise à jour terminée: {project}")

    def restart_odoo_if_it_was_serving(self, project, odoo_was_serving, log=None):
        # Un conteneur recréé sur une nouvelle image repart sans serveur Odoo : il est relancé
        # s'il tournait avant.
        container = f"odoo-{project}"
        if odoo_was_serving and self.odoo_server_state(container) != "running":
            self.log(log, "Nouvelle image appliquée : relance du serveur Odoo...")
            self.wait_for_container(container, log=log)
            self.wait_for_odoo_container_initialization(container, log=log)
            self.start_odoo_server(project, log=log)
            self.wait_project_http(project, log=log)

    def python_override_path(self, project):
        compose = self.compose_file(project)
        if not compose:
            return None
        # Fichier lu d'office par Docker Compose à côté du fichier principal : aucun appel à changer.
        return compose.with_name(f"{compose.stem}.override{compose.suffix}")

    def project_python_version(self, project):
        """Version de Python choisie dans les réglages du projet ; vide : celle de l'image."""
        override = self.python_override_path(project)
        try:
            match = PYTHON_OVERRIDE_IMAGE_RE.search(override.read_text(encoding="utf-8")) if override else None
        except OSError:
            return ""
        return match.group(2) if match else ""

    def odoo_base_image(self, project):
        compose = self.compose_file(project)
        match = PYTHON_IMAGE_RE.search(compose.read_text(encoding="utf-8")) if compose else None
        if not match:
            raise RuntimeError(
                "Ce projet n'utilise pas l'image Odoo de Sudokeys : impossible de changer sa version de Python."
            )
        return match.group(1)

    def build_python_image(self, project, base_image, version, log=None):
        context = self.workspace / ".odoo_manager_runtime" / "python-image"
        context.mkdir(parents=True, exist_ok=True)
        (context / "Dockerfile").write_text(PYTHON_DOCKERFILE, encoding="utf-8")
        (context / "install.py").write_text(PYTHON_INSTALL_SCRIPT, encoding="utf-8")
        (context / "build-constraints.txt").write_text(PYTHON_BUILD_CONSTRAINTS, encoding="utf-8")
        requirements = self.project_path(project) / "odoo" / "odoo" / "requirements.txt"
        try:
            text = requirements.read_text(encoding="utf-8")
        except OSError:
            text = ""
        (context / "odoo-requirements.txt").write_text(text, encoding="utf-8")
        tag = python_image_tag(base_image, version)
        self.log(log, f"Préparation d'Odoo avec Python {version} (quelques minutes la première fois)...")
        code = self.stream(
            self.docker(
                "build",
                "--build-arg",
                f"BASE_IMAGE={base_image}",
                "--build-arg",
                f"PYTHON_VERSION={version}",
                "-t",
                tag,
                ".",
            ),
            cwd=context,
            log=log,
        )
        if code != 0:
            raise RuntimeError(
                f"Impossible de préparer Odoo avec Python {version} : certains outils du projet ne "
                "s'installent pas avec cette version. Le projet garde sa version actuelle."
            )
        return tag

    def ensure_python_image(self, project, log=None):
        version = self.project_python_version(project)
        if not version:
            return
        base_image = self.odoo_base_image(project)
        code, _output = self.capture(self.docker("image", "inspect", python_image_tag(base_image, version)), timeout=15)
        if code != 0:
            self.build_python_image(project, base_image, version, log=log)

    def set_python_version(self, project, version, log=None):
        """Change la version de Python d'Odoo pour ce projet ; vide revient à celle de l'image."""
        version = str(version or "").strip()
        if version and version not in PYTHON_VERSIONS:
            raise ValueError(f"Version de Python non proposée : {version}.")
        override = self.python_override_path(project)
        if not override:
            raise RuntimeError(f"Projet introuvable ou sans fichier compose: {project}")
        if override.exists() and PYTHON_OVERRIDE_MARKER not in override.read_text(encoding="utf-8"):
            raise RuntimeError(
                f"Le projet a déjà un fichier {override.name} écrit à la main : le gestionnaire ne le remplace pas."
            )
        container = f"odoo-{project}"
        odoo_was_serving = self.odoo_server_state(container) == "running"
        if version:
            base_image = self.odoo_base_image(project)
            # Construite avant d'écrire le réglage : un échec laisse le projet tel quel.
            tag = self.build_python_image(project, base_image, version, log=log)
            override.write_text(
                f"{PYTHON_OVERRIDE_MARKER}\nservices:\n  {container}:\n    image: {tag}\n    pull_policy: never\n",
                encoding="utf-8",
            )
            self.log(log, f"Odoo utilisera Python {version}.")
        else:
            override.unlink(missing_ok=True)
            self.log(log, "Odoo utilisera la version de Python d'origine.")
        self.compose_up_project(project, self.project_path(project), log=log, recreate_changed=True)
        self.restart_odoo_if_it_was_serving(project, odoo_was_serving, log=log)

    def update_all_projects(self, log=None):
        for project in self.list_projects():
            self.update_project(project, log=log)
