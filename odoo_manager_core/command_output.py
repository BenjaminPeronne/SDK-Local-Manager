"""Lecture des sorties de commandes : avancement chiffré, erreurs d'Odoo et dépendances Python manquantes.

Le backend y trouve de quoi remplir la barre de progression et expliquer un échec dans
la langue de l'utilisateur plutôt que dans celle de la commande.
"""

import html
import re

# Étapes de `git clone --progress`, dans l'ordre où Git les parcourt, avec la part de la
# récupération que chacune représente. Chaque étape repart de 0 % dans la sortie de Git :
# les mettre bout à bout donne une seule progression qui ne recule pas.
GIT_PROGRESS_PHASES = {
    "Counting objects": (0.0, 0.05),
    "Enumerating objects": (0.0, 0.05),
    "Compressing objects": (0.05, 0.05),
    "Receiving objects": (0.10, 0.65),
    "Resolving deltas": (0.75, 0.15),
    "Updating files": (0.90, 0.10),
    "Filtering content": (0.90, 0.10),
}


GIT_PROGRESS_RE = re.compile(
    r"^(?P<phase>[A-Za-z][A-Za-z ]+):\s+(?P<percent>\d{1,3})%\s*(?:\((?P<current>\d+)/(?P<total>\d+)\))?"
)


COUNTED_PROGRESS_RE = re.compile(r"^(?P<label>[^:]{3,60}):\s+(?P<current>\d+)/(?P<total>\d+)\s*$")


# Odoo annonce en INFO chaque module qu'il installe ou met à jour, avec sa place dans la liste
# des modules de la base.
ODOO_MODULE_LOADING_RE = re.compile(r"odoo\.modules\.loading: Loading module \S+ \((?P<index>\d+)/(?P<total>\d+)\)")


def parse_output_progress(text):
    """Avancement lu dans une ligne de sortie, ou None.

    Les étapes les plus longues sont des commandes externes : leur seule mesure d'avancement
    est ce qu'elles écrivent. Le résultat porte soit une `fraction` (0 à 1) de la commande,
    soit la place (`index`, `total`) d'un module Odoo dans la liste qu'il parcourt.
    `transient` marque une ligne que la commande réécrit en place, des centaines de fois :
    elle nourrit la barre, pas l'historique.

    Cette lecture ne fait que compléter l'avancement que les actions déclarent elles-mêmes
    quand elles le connaissent.
    """
    line = text.strip()
    # Le serveur Git préfixe ses propres étapes, réécrites elles aussi en place.
    if line.startswith("remote: "):
        line = line[len("remote: ") :]
    match = GIT_PROGRESS_RE.match(line)
    if match:
        phase = GIT_PROGRESS_PHASES.get(match.group("phase"))
        if phase is None:
            return None
        if match.group("total") and int(match.group("total")):
            done = min(int(match.group("current")) / int(match.group("total")), 1.0)
        else:
            done = min(int(match.group("percent")), 100) / 100
        offset, weight = phase
        return {"fraction": offset + weight * done, "transient": not line.endswith("done.")}
    match = COUNTED_PROGRESS_RE.match(line)
    if match and int(match.group("total")):
        return {
            "fraction": min(int(match.group("current")) / int(match.group("total")), 1.0),
            # Une ligne écrite par le gestionnaire lui-même : elle reste dans l'historique.
            "transient": False,
        }
    match = ODOO_MODULE_LOADING_RE.search(line)
    if match and int(match.group("total")):
        return {"index": int(match.group("index")), "total": int(match.group("total")), "transient": False}
    return None


def extract_odoo_page_error(content):
    if not content:
        return ""
    pattern = r'<div\b[^>]*class=["\'][^"\']*\balert-danger\b[^"\']*["\'][^>]*>(.*?)</div>'
    for match in re.finditer(pattern, content, flags=re.IGNORECASE | re.DOTALL):
        message = re.sub(r"<[^>]+>", " ", match.group(1))
        message = re.sub(r"\s+", " ", html.unescape(message)).strip()
        if message:
            return message
    return ""


# Erreurs Odoo typiques d'une base qui référence le code d'un module absent du projet.
MISSING_CODE_ERROR_RE = re.compile(
    r"n'existe pas|does not exist|non-existing model|External ID not found|No module named|KeyError",
    re.IGNORECASE,
)


# Un module Python manquant se voit de deux façons : Odoo le détecte lui-même via
# external_dependencies (quand le manifeste le déclare) et le dit en clair, ou il n'est
# déclaré nulle part et casse au premier import réel, en français ou en anglais selon
# le point d'échec : les deux formes portent le nom d'import, pas forcément le nom pip.
MISSING_PYTHON_IMPORT_RE = re.compile(
    # Odoo 17+ : « dépendance externe non trouvée : External dependency fsspec>=2024.5.0 not installed ».
    # Odoo 19 : « External dependency version mismatch: authlib>=1.6.12,<1.7.0 (installed: 1.9.11) ».
    r"d[ée]pendance externe non trouv[ée]e\s*:\s*(?:External dependency\s+(?:version mismatch:\s*)?)?(?P<name1>[\w.\-]+)"
    r"|external dependenc\w* (?:is |are )?not (?:met|found)\s*:\s*"
    r"(?:External dependency\s+(?:version mismatch:\s*)?)?(?P<name2>[\w.\-]+)"
    r"|(?:ModuleNotFoundError|ImportError)\s*:\s*No module named ['\"]?(?P<name3>[\w.]+)",
    re.IGNORECASE,
)
# Paquet présent mais dans une version que le manifeste du module refuse.
PYTHON_VERSION_MISMATCH_RE = re.compile(
    r"External dependency version mismatch:\s*(?P<requirement>[A-Za-z0-9][\w.\-]*[<>=!~][^\s(]+)"
    r"(?:\s*\(installed:\s*(?P<installed>[^\s)]+)\))?",
    re.IGNORECASE,
)
# Paquet installé mais qui ne se charge pas : la dernière ligne du traceback avant l'ImportError
# est dans son code (pyairtable 3.5.0 sous Python 3.8 importe typing.TypeAlias).
BROKEN_PYTHON_PACKAGE_RE = re.compile(
    r'File "[^"\n]*/site-packages/(?P<name>\w+)[/.][^\n]*\n[^\n]*\nImportError: cannot import name'
)


# Cas connus où le nom importé diverge du nom du paquet PyPI qui le fournit.
PIP_PACKAGE_ALIASES = {
    "pil": "Pillow",
    "cv2": "opencv-python",
    "yaml": "PyYAML",
    "crypto": "pycryptodome",
    "usb": "pyusb",
    "serial": "pyserial",
    "bs4": "beautifulsoup4",
    "dateutil": "python-dateutil",
    "openssl": "pyOpenSSL",
    "jwt": "PyJWT",
    "ldap": "python-ldap",
    "magic": "python-magic",
    "docx": "python-docx",
    "barcode": "python-barcode",
    "slugify": "python-slugify",
    "stdnum": "python-stdnum",
    "sklearn": "scikit-learn",
    "levenshtein": "python-Levenshtein",
    "googleapiclient": "google-api-python-client",
    "google_auth_oauthlib": "google-auth-oauthlib",
    "google.auth": "google-auth",
    "google.oauth2": "google-auth",
    "google.protobuf": "protobuf",
    "google.api_core": "google-api-core",
    "google.genai": "google-genai",
    "google.generativeai": "google-generativeai",
}

# « google » est un espace de noms partagé par plusieurs paquets PyPI : le paquet « google » ne fournit
# aucun d'eux. Le nom complet se lit dans la ligne d'import du traceback.
NAMESPACE_IMPORT_ROOTS = {"google"}
NAMESPACE_IMPORT_LINE_RE = re.compile(
    r"^\s*(?:from\s+(?P<package>google(?:\.\w+)*)\s+import\s+(?P<member>\w+)|import\s+(?P<module>google(?:\.\w+)+))",
    re.MULTILINE,
)


# Extension PostgreSQL (ex. pgvector pour l'IA) que le rôle applicatif odoo n'a pas le droit de
# créer lui-même : message brut de psycopg2/PostgreSQL, jamais localisé.
MISSING_POSTGRES_EXTENSION_RE = re.compile(r'permission denied to create extension "(?P<extension>[\w-]+)"')


# Une base restaurée par Odoo arrive sans l'extension que ses modules utilisent (ex. pgvector pour
# le module ai) : psql poursuit la restauration sans elle ni les tables qui en dépendent, et Odoo
# bute sur le type en les recréant à la mise à jour. Seuls les types connus désignent leur extension.
UNDEFINED_POSTGRES_TYPE_RE = re.compile(r'type "(?:\w+\.)?(?P<type>\w+)" does not exist')
POSTGRES_TYPE_EXTENSIONS = {"vector": "vector", "halfvec": "vector", "sparsevec": "vector"}


def missing_postgres_extension(message):
    """Extension PostgreSQL dont l'absence explique l'échec Odoo ; "" sinon."""
    match = MISSING_POSTGRES_EXTENSION_RE.search(message)
    if match:
        return match.group("extension")
    match = UNDEFINED_POSTGRES_TYPE_RE.search(message)
    return POSTGRES_TYPE_EXTENSIONS.get(match.group("type"), "") if match else ""


# Doublon d'expression de rapport comptable : une base créée avec une version plus ancienne d'un
# module de localisation porte des expressions « balance » sans identifiant XML, que la version
# actuelle déclare explicitement. Odoo ne les reconnaît pas et tente d'en créer une seconde.
REPORT_EXPRESSION_DUPLICATE_RE = re.compile(r"account_report_expression_line_label_uniq")
PARSED_DATA_FILE_RE = re.compile(r"while parsing (?P<path>\S+?\.xml):\d+")


def report_expression_duplicate_module(message):
    """Module dont le fichier de données a déclenché un doublon d'expression de rapport ; "" sinon."""
    if not REPORT_EXPRESSION_DUPLICATE_RE.search(message):
        return ""
    match = PARSED_DATA_FILE_RE.search(message)
    if not match:
        return ""
    # …/addons/l10n_fr/data/tax_report_data.xml : le module est le dossier qui précède le sous-dossier.
    parts = [part for part in match.group("path").split("/") if part]
    return parts[-3] if len(parts) >= 3 and re.fullmatch(r"[a-z][a-z0-9_]*", parts[-3]) else ""


def missing_python_import(message):
    """Nom d'import Python manquant, déduit d'une erreur Odoo ou d'un traceback brut."""
    match = MISSING_PYTHON_IMPORT_RE.search(message)
    if not match:
        broken = [m.group("name") for m in BROKEN_PYTHON_PACKAGE_RE.finditer(message)]
        return broken[-1] if broken and broken[-1].lower() not in {"odoo", "openerp"} else ""
    name = match.group("name1") or match.group("name2") or match.group("name3")
    root = name.split(".")[0]
    # « No module named 'odoo.addons.x' » : le code d'un module Odoo manque, pas un paquet Python.
    if root.lower() in {"odoo", "openerp"}:
        return ""
    if root in NAMESPACE_IMPORT_ROOTS:
        if "." in name:
            return name
        imports = list(NAMESPACE_IMPORT_LINE_RE.finditer(message))
        if not imports:
            return root
        # « from google import genai » vise google.genai ; « import google.cloud.storage » est déjà complet.
        last = imports[-1]
        return last.group("module") or f"{last.group('package')}.{last.group('member')}"
    return root


# `from . import x` dans le __init__.py d'un module, sans fichier x.py à côté : le paquet est encore
# en cours de chargement quand l'import échoue, Python accuse donc un import circulaire. Seule la
# présence du fichier départage les deux causes.
PARTIAL_MODULE_IMPORT_RE = re.compile(
    r"cannot import name '(?P<name>\w+)' from partially initialized module "
    r"'odoo\.addons\.(?P<module>\w+)(?P<subpackage>(?:\.\w+)*)'[^\n]*?\((?P<init>/[^()\n]+)/__init__\.py\)"
)


def partially_initialized_import(message):
    """Import refusé dans le __init__.py d'un module Odoo, lu dans l'erreur Python ; None sinon.

    `directory` est le dossier du __init__.py dans le conteneur, où chercher le fichier importé.
    """
    match = PARTIAL_MODULE_IMPORT_RE.search(message)
    if not match:
        return None
    folder = "/".join(part for part in match.group("subpackage").split(".") if part)
    prefix = f"{folder}/" if folder else ""
    return {
        "module": match.group("module"),
        "name": match.group("name"),
        "file": f"{prefix}{match.group('name')}.py",
        "init": f"{prefix}__init__.py",
        "directory": match.group("init"),
    }


# Vue refusée parce qu'elle cite un champ que le code chargé ne définit pas. Odoo 17+ écrit
# « Le champ `x` n'existe pas » (ou « Field `x` does not exist »), les versions plus anciennes
# mettent le nom entre guillemets droits.
MISSING_VIEW_FIELD_RE = re.compile(
    r"(?:Le champ|Field)\s+[`\"'«]\s*(?P<field>\w+)\s*[`\"'»]\s+(?:n'existe pas|does not exist)", re.IGNORECASE
)


def missing_view_field(message):
    """Nom du champ qu'une vue cite sans que le code d'Odoo le définisse ; "" sinon."""
    match = MISSING_VIEW_FIELD_RE.search(message)
    return match.group("field") if match else ""


def python_package_for_import(import_name):
    """Nom du paquet PyPI à installer pour satisfaire cet import (identique la plupart du temps)."""
    parts = import_name.split(".")
    if parts[0] in NAMESPACE_IMPORT_ROOTS:
        if len(parts) >= 3 and parts[1] == "cloud":
            # google.cloud.storage → google-cloud-storage : convention des bibliothèques Google Cloud.
            return f"google-cloud-{parts[2].replace('_', '-')}"
        return PIP_PACKAGE_ALIASES.get(".".join(parts[:2]), import_name)
    return PIP_PACKAGE_ALIASES.get(import_name.lower(), import_name)


def python_version_requirement(message):
    """« authlib>=1.6.12,<1.7.0 » quand Odoo refuse la version installée d'un paquet ; "" sinon."""
    match = PYTHON_VERSION_MISMATCH_RE.search(message)
    return match.group("requirement") if match else ""


def external_dependency_failure_hint(message):
    """Affiché quand l'installation automatique du paquet manquant a elle-même échoué."""
    mismatch = PYTHON_VERSION_MISMATCH_RE.search(message)
    if mismatch:
        installed = f" ({mismatch.group('installed')})" if mismatch.group("installed") else ""
        return (
            f"Cause probable : le module demande « {mismatch.group('requirement')} », mais la version installée"
            f"{installed} dans le conteneur Odoo de ce projet ne convient pas et n'a pas pu être remplacée "
            "automatiquement. Mets cette ligne dans init/requirements_pip.txt à la racine du projet, puis relance."
        )
    import_name = missing_python_import(message)
    if not import_name:
        return ""
    package = python_package_for_import(import_name)
    return (
        f"Cause probable : le paquet Python « {package} » (dépendance externe du module) n'a pas pu être "
        "installé automatiquement dans le conteneur Odoo de ce projet (réseau, nom de paquet PyPI différent…). "
        "Ajoute-le manuellement à init/requirements_pip.txt à la racine du projet, puis relance."
    )
